"""Test the bookkeeping shared by the adapters that install patching wrappers."""

from __future__ import annotations

import functools
import gc
import time
import types
import weakref
from typing import (
    TYPE_CHECKING,
    Any,
    NamedTuple,
)

import pytest

from pytest_test_categories.adapters.patching import (
    Patches,
    mark_wrapper,
    patchable_original,
    restore_leftovers,
    unwrap_leftover,
)
from pytest_test_categories.adapters.sleep import SleepPatchingBlocker
from pytest_test_categories.ports.network import (
    BlockerState,
    EnforcementMode,
)
from pytest_test_categories.types import TestSize

if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture


class Owner(NamedTuple):
    state: BlockerState


INACTIVE = Owner(BlockerState.INACTIVE)
ACTIVE = Owner(BlockerState.ACTIVE)


class AnswersEverything:
    def __getattr__(self, name: str) -> object:
        """Answer any attribute with a function, as some stubs do."""
        return lambda: None

    def __call__(self) -> None:
        pass


class Unbound:
    def __getattr__(self, name: str) -> object:
        """Fail on any missing attribute, as a proxy bound to nothing does."""
        msg = 'unbound proxy'
        raise RuntimeError(msg)

    def __call__(self) -> None:
        pass


class Intercepting:
    def __getattribute__(self, name: str) -> object:
        """Fail on every attribute, including __class__ and __dict__."""
        msg = 'unbound proxy'
        raise RuntimeError(msg)

    def __call__(self) -> None:
        pass


class SlotsHolder:
    __slots__ = ('guarded',)

    def __init__(self) -> None:
        """Hold the function a test patches."""
        self.guarded = original


class StrictStandIn(SlotsHolder):
    def __getattr__(self, name: str) -> object:
        """Fail on any missing attribute, including __dict__."""
        msg = f'unexpected use of {name}'
        raise AssertionError(msg)


class StandIn:
    """Something in place of a module, which is neither a module nor a class."""

    def __init__(self) -> None:
        """Hold the function a test patches."""
        self.guarded = original


def make_module() -> Any:  # noqa: ANN401
    module = types.ModuleType('library')
    module.__dict__['guarded'] = original
    return module


class ReadOnlyClass(type):
    def __setattr__(cls, name: str, value: object) -> None:
        """Reject every new attribute."""
        msg = 'read-only class'
        raise AttributeError(msg)


class DictOnly:
    __slots__ = ('__dict__',)

    def __call__(self) -> None:
        pass


def original() -> None:
    pass


@pytest.mark.small
class DescribeUnwrapLeftover:
    def it_keeps_a_function_that_is_not_a_wrapper(self) -> None:
        assert unwrap_leftover(original) is original

    def it_unwraps_every_wrapper_left_by_an_inactive_owner(self) -> None:
        inner = mark_wrapper(lambda: None, original, INACTIVE)
        outer = mark_wrapper(lambda: None, inner, INACTIVE)

        assert unwrap_leftover(outer) is original

    def it_keeps_the_wrapper_of_an_active_owner(self) -> None:
        wrapper = mark_wrapper(lambda: None, original, ACTIVE)

        assert unwrap_leftover(wrapper) is wrapper

    def it_keeps_an_object_that_answers_every_attribute(self) -> None:
        stub = AnswersEverything()

        assert unwrap_leftover(stub) is stub

    def it_keeps_a_stand_in_without_running_its_attribute_lookup(self) -> None:
        stand_in = Unbound()

        assert unwrap_leftover(stand_in) is stand_in

    def it_keeps_a_stand_in_that_intercepts_every_attribute(self) -> None:
        stand_in = Intercepting()

        assert unwrap_leftover(stand_in) is stand_in

    def it_recognises_a_wrapper_that_is_neither_a_function_nor_a_class(self, mocker: MockerFixture) -> None:
        wrapper = mark_wrapper(mocker.MagicMock(), original, INACTIVE)

        assert unwrap_leftover(wrapper) is original

    def it_leaves_a_wrapper_that_rejects_new_attributes_unmarked(self) -> None:
        wrapper = ReadOnlyClass('Wrapper', (), {})

        marked = mark_wrapper(wrapper, original, INACTIVE)

        assert (marked, unwrap_leftover(wrapper)) == (wrapper, wrapper)

    def it_leaves_a_wrapper_that_cannot_be_weakly_referenced_unmarked(self) -> None:
        wrapper = DictOnly()

        marked = mark_wrapper(wrapper, original, INACTIVE)

        assert (marked, unwrap_leftover(wrapper)) == (wrapper, wrapper)

    def it_recognises_a_class_wrapper(self) -> None:
        wrapper = mark_wrapper(type('Wrapper', (), {}), original, INACTIVE)

        assert unwrap_leftover(wrapper) is original

    def it_keeps_a_subclass_of_a_class_wrapper(self) -> None:
        wrapper = type('Wrapper', (), {})
        mark_wrapper(wrapper, original, INACTIVE)
        subclass = type('Subclass', (wrapper,), {})

        assert unwrap_leftover(subclass) is subclass

    def it_keeps_a_decorator_that_copied_the_attributes_of_a_wrapper(self) -> None:
        wrapper = mark_wrapper(lambda: None, original, INACTIVE)
        decorated = functools.wraps(wrapper)(lambda: None)

        assert unwrap_leftover(decorated) is decorated


def replacement() -> None:
    pass


@pytest.mark.small
class DescribeAWrapperAfterUse:
    def it_is_freed_with_the_blocker_that_installed_it(self) -> None:
        blocker = SleepPatchingBlocker()
        blocker.activate(TestSize.SMALL, EnforcementMode.STRICT)
        wrapper = weakref.ref(time.sleep)
        blocker.deactivate()
        owner = weakref.ref(blocker)

        del blocker
        gc.collect()

        assert (wrapper(), owner()) == (None, None)


@pytest.mark.small
class DescribePatchableOriginal:
    def it_offers_nothing_to_wrap_for_a_deleted_function(self) -> None:
        assert patchable_original(None, original) is None

    def it_offers_the_real_function(self) -> None:
        assert patchable_original(original, real=original) is original

    def it_leaves_a_replaced_function_alone(self) -> None:
        assert patchable_original(replacement, real=original) is None

    def it_offers_the_wrapper_of_an_active_owner_around_the_real_function(self) -> None:
        wrapper = mark_wrapper(lambda: None, original, ACTIVE)

        assert patchable_original(wrapper, real=original) is wrapper

    def it_leaves_the_wrapper_of_an_active_owner_around_a_replacement_alone(self) -> None:
        wrapper = mark_wrapper(lambda: None, replacement, ACTIVE)

        assert patchable_original(wrapper, real=original) is None

    def it_leaves_a_leftover_wrapper_around_a_replacement_alone(self) -> None:
        wrapper = mark_wrapper(lambda: None, replacement, INACTIVE)

        assert patchable_original(wrapper, real=original) is None

    def it_offers_the_real_function_beneath_a_leftover_wrapper(self) -> None:
        wrapper = mark_wrapper(lambda: None, original, INACTIVE)

        assert patchable_original(wrapper, real=original) is original


def make_wrapper(wrapped: object) -> Callable[[], object]:
    return lambda: wrapped


def make_holder() -> Any:  # noqa: ANN401
    return type('Holder', (), {'guarded': staticmethod(original)})


@pytest.mark.small
class DescribePatches:
    def it_puts_the_original_back_where_its_wrapper_is_still_installed(self) -> None:
        holder = make_holder()
        patches = Patches(ACTIVE)
        patches.install(holder, 'guarded', make_wrapper)

        patches.restore()

        assert holder.guarded is original

    def it_leaves_a_replacement_made_after_installing(self) -> None:
        holder = make_holder()
        patches = Patches(ACTIVE)
        patches.install(holder, 'guarded', make_wrapper)
        holder.guarded = replacement

        patches.restore()

        assert holder.guarded is replacement

    def it_does_not_nest_over_a_leftover_wrapper(self) -> None:
        holder = make_holder()
        holder.guarded = mark_wrapper(lambda: None, original, INACTIVE)
        patches = Patches(ACTIVE)

        patches.install(holder, 'guarded', make_wrapper)

        assert holder.guarded() is original

    def it_leaves_a_missing_attribute_missing(self) -> None:
        holder = make_holder()
        del holder.guarded

        Patches(INACTIVE).install(holder, 'guarded', make_wrapper)

        assert not hasattr(holder, 'guarded')

    def it_restores_a_stand_in_without_asking_for_its_namespace(self) -> None:
        holder = StrictStandIn()
        patches = Patches(INACTIVE)
        patches.install(holder, 'guarded', make_wrapper)

        patches.restore()

        assert holder.guarded is original

    def it_overwrites_a_replacement_on_a_stand_in(self) -> None:
        holder = StandIn()
        patches = Patches(ACTIVE)
        patches.install(holder, 'guarded', make_wrapper)
        holder.guarded = replacement

        patches.restore()

        assert holder.guarded is original

    def it_leaves_a_replacement_on_a_module(self) -> None:
        holder = make_module()
        patches = Patches(ACTIVE)
        patches.install(holder, 'guarded', make_wrapper)
        holder.guarded = replacement

        patches.restore()

        assert holder.guarded is replacement


@pytest.mark.small
class DescribeRestoreLeftovers:
    def it_does_not_sweep_a_stand_in(self) -> None:
        holder = StandIn()
        patches = Patches(INACTIVE)
        patches.install(holder, 'guarded', make_wrapper)
        leftover = holder.guarded
        patches.restore()
        holder.guarded = leftover

        restore_leftovers()

        assert holder.guarded is leftover

    def it_repairs_a_module(self) -> None:
        holder = make_module()
        patches = Patches(INACTIVE)
        patches.install(holder, 'guarded', make_wrapper)
        leftover = holder.guarded
        patches.restore()
        holder.guarded = leftover

        restore_leftovers()

        assert holder.guarded is original

    def it_replaces_a_wrapper_put_back_after_its_owner_deactivated(self) -> None:
        holder = make_holder()
        patches = Patches(INACTIVE)
        patches.install(holder, 'guarded', make_wrapper)
        leftover = holder.guarded
        patches.restore()
        holder.guarded = leftover

        restore_leftovers()

        assert holder.guarded is original

    def it_leaves_the_wrapper_of_an_active_owner(self) -> None:
        holder = make_holder()
        Patches(ACTIVE).install(holder, 'guarded', make_wrapper)
        wrapper = holder.guarded

        restore_leftovers()

        assert holder.guarded is wrapper

    def it_leaves_an_attribute_that_has_been_removed(self) -> None:
        holder = make_holder()
        Patches(INACTIVE).install(holder, 'guarded', make_wrapper)
        del holder.guarded

        restore_leftovers()

        assert not hasattr(holder, 'guarded')

    def it_does_not_keep_a_holder_alive(self) -> None:
        holder = make_holder()
        released = weakref.ref(holder)
        patches = Patches(INACTIVE)
        patches.install(holder, 'guarded', make_wrapper)
        patches.restore()

        del holder
        gc.collect()
        restore_leftovers()

        assert released() is None

    def it_does_not_copy_an_inherited_leftover_onto_a_subclass(self) -> None:
        base = make_holder()
        child: Any = type('Child', (base,), {})
        Patches(INACTIVE).install(child, 'guarded', make_wrapper)
        base.guarded = child.guarded
        del child.guarded

        restore_leftovers()

        assert 'guarded' not in vars(child)
