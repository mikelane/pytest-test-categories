"""Test the bookkeeping shared by the adapters that install patching wrappers."""

from __future__ import annotations

import functools
from typing import NamedTuple

import pytest

from pytest_test_categories.adapters.patching import (
    mark_wrapper,
    patchable_original,
    unwrap_leftover,
)
from pytest_test_categories.ports.network import BlockerState


class Owner(NamedTuple):
    state: BlockerState


INACTIVE = Owner(BlockerState.INACTIVE)
ACTIVE = Owner(BlockerState.ACTIVE)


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

    def it_keeps_a_decorator_that_copied_the_attributes_of_a_wrapper(self) -> None:
        wrapper = mark_wrapper(lambda: None, original, INACTIVE)
        decorated = functools.wraps(wrapper)(lambda: None)

        assert unwrap_leftover(decorated) is decorated


def replacement() -> None:
    pass


@pytest.mark.small
class DescribePatchableOriginal:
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
