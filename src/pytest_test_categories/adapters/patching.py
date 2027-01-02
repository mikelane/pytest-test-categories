"""Bookkeeping shared by the adapters that install patching wrappers.

Each wrapper records what it wraps and which blocker or monitor installed it, so
that a wrapper left behind after deactivation is not mistaken for the original.

A test's own patch can put a wrapper back after its owner has deactivated:
monkeypatch and mocker save the wrapper as the original during the call phase and
restore it during teardown. Every attribute replaced through Patches is
remembered, so that restore_leftovers can repair it. That runs after teardown,
and again before each test body, because setup may have torn down a fixture of
wider scope.

Wrappers can still be reached once their owner has deactivated, during teardown
or through a reference a test kept, and then call the real function silently.
Owners are shared and reused, so a wrapper kept from an earlier test finds its
owner active again during the next one and enforces that test's rules.

The holder of an attribute can be a stand-in for a library: anything that is
neither a plain module nor a plain class, such as a fake object or a MagicMock put
in sys.modules. Looking into one would run its own code, which may do anything, so
the original is put back without looking first, and it is not swept. A test's own
mock of one of its attributes is therefore overwritten when blocking ends, and a
wrapper put back on it later stays there, passing calls through.

"""

from __future__ import annotations

import contextlib
import weakref
from types import ModuleType
from typing import (
    TYPE_CHECKING,
    Any,
    NamedTuple,
    Protocol,
)

from pytest_test_categories.ports.network import BlockerState

if TYPE_CHECKING:
    from collections.abc import Callable

_WRAPPED_BY = '__test_categories_wrapped_by__'

# Every attribute any blocker or monitor has replaced on a module or class. The holder
# itself is referred to, not its name, because pyfakefs rebinds the module globals a
# later lookup would go through. The reference is weak so that a test's fake modules
# can be freed. A new holder that reuses the id of a freed one replaces its entry.
_EVER_PATCHED: dict[tuple[int, str], weakref.ref[Any]] = {}

# The wrappers installed so far, by id. A record is read only from an object that is
# one of these: asking anything else for an attribute would run its own lookup code,
# which in a stand-in may do anything, or raise. The references are weak, and drop
# their entry when the wrapper is freed.
_WRAPPERS: dict[int, weakref.ref[Any]] = {}


class _WrapperOwner(Protocol):
    """A blocker or monitor that installs patching wrappers."""

    @property
    def state(self) -> BlockerState:
        """Whether the owner is active."""


class _WrapperRecord(NamedTuple):
    original: Callable[..., Any]
    owner: _WrapperOwner


def mark_wrapper(
    wrapper: Callable[..., Any],
    original: Callable[..., Any],
    owner: _WrapperOwner,
) -> Callable[..., Any]:
    """Record what a patching wrapper wraps, and which blocker or monitor installed it.

    A wrapper made from a stand-in class or instance may refuse the record or weak
    references. It is left unmarked, so it is treated as any other function.

    """
    key = id(wrapper)
    # Storing the record runs the stand-in's code, which can raise anything
    with contextlib.suppress(Exception):
        reference = weakref.ref(wrapper, lambda _: _WRAPPERS.pop(key, None))
        setattr(wrapper, _WRAPPED_BY, _WrapperRecord(original, owner))
        _WRAPPERS[key] = reference
    return wrapper


def leave_unguarded(original: Any) -> Any:  # noqa: ANN401
    """Pass to Patches.install to put the original back without a wrapper.

    Used where only small tests are guarded. Other sizes get the original, which
    also clears any wrapper left over from an earlier test.

    """
    return original


class Patches:
    """The attributes one blocker or monitor has replaced."""

    def __init__(self, owner: _WrapperOwner) -> None:
        """Remember who installs the wrappers."""
        self._owner = owner
        self._installed: list[tuple[Any, str, Any, Any]] = []

    def install(
        self,
        holder: object,
        name: str,
        create: Callable[[Any], Any],
        original: Callable[..., Any] | None = None,
    ) -> None:
        """Replace an attribute with what create makes of the original.

        The original defaults to the current value, looking beneath wrappers
        left behind. A create that returns the original installs no wrapper. An
        attribute that is not there, because a test deleted it, is left that way.

        """
        if not hasattr(holder, name):
            return
        if original is None:
            original = unwrap_leftover(getattr(holder, name))
        wrapper = create(original)
        if wrapper is not original:
            mark_wrapper(wrapper, original, self._owner)
        setattr(holder, name, wrapper)
        if _is_module_or_class(holder):
            _EVER_PATCHED[id(holder), name] = weakref.ref(holder)
        self._installed.append((holder, name, wrapper, original))

    def install_unless_mocked(
        self,
        holder: object,
        name: str,
        real: Callable[..., Any],
        create: Callable[[Any], Any],
        *,
        guarded: bool,
    ) -> None:
        """Install what create makes of the real function, leaving a replacement of it alone.

        Unguarded, which is any size but small where only small tests are
        restricted, the original is put back without a wrapper.

        """
        original = patchable_original(getattr(holder, name, None), real)
        if original is not None:
            self.install(holder, name, create if guarded else leave_unguarded, original)

    def restore(self) -> None:
        """Put the originals back where the installed wrappers are still in place.

        Anything else found on a module or class was put there by someone else, such
        as a session-scoped mock, and is left alone. A stand-in gets its original
        back whatever is there.

        """
        installed, self._installed = self._installed, []
        for holder, name, wrapper, original in reversed(installed):
            # An attribute a class only inherits is not its own, hence vars
            if not _is_module_or_class(holder) or vars(holder).get(name) is wrapper:
                setattr(holder, name, original)


def _is_module_or_class(holder: object) -> bool:
    """Tell whether looking into the holder runs no code but Python's own.

    The type has to be exact, as a subclass can define its own lookup.

    """
    return type(holder) in (ModuleType, type)


def restore_leftovers() -> None:
    """Remove the wrappers of inactive owners from every attribute ever patched.

    The wrapper of an owner that is still active is left in place.

    """
    for key, reference in list(_EVER_PATCHED.items()):
        holder, name = reference(), key[1]
        if holder is None:
            del _EVER_PATCHED[key]
            continue
        current = vars(holder).get(name)
        if current is None:
            continue
        original = unwrap_leftover(current)
        if original is not current:
            setattr(holder, name, original)


def unwrap_leftover(function: Callable[..., Any]) -> Callable[..., Any]:
    """Return what a wrapper left behind by an inactive owner wraps.

    A test that mocks a patched function saves the wrapper and puts it back after
    the owner has deactivated. Treating it as the original would nest one more
    wrapper for every such test.

    The wrapper of an owner that is still active is kept.

    """
    record = _wrapper_record(function)
    if record is None or record.owner.state == BlockerState.ACTIVE:
        return function
    return unwrap_leftover(record.original)


def patchable_original(function: Callable[..., Any] | None, real: Callable[..., Any]) -> Callable[..., Any] | None:
    """Return what a new wrapper around function should wrap, if anything.

    A function that is no longer the real one, looking beneath our own wrappers,
    has been replaced, usually by a test's mock. Wrapping it would report the
    mock as the real thing, so it is left alone and None is returned. A deleted
    function, passed as None, is left deleted.

    """
    if function is None:
        return None
    original = unwrap_leftover(function)
    return original if _beneath_wrappers(original) is real else None


def _beneath_wrappers(function: Callable[..., Any]) -> Callable[..., Any]:
    record = _wrapper_record(function)
    return function if record is None else _beneath_wrappers(record.original)


def _wrapper_record(function: Callable[..., Any]) -> _WrapperRecord | None:
    """Return what was recorded about a patching wrapper.

    The wrapper is matched by identity, so a decorator that copied its attributes
    is not mistaken for it.

    """
    marked = _WRAPPERS.get(id(function))
    # Another object can have the id of a wrapper, so it has to be the very one
    if marked is None or marked() is not function:
        return None
    record: _WrapperRecord = getattr(function, _WRAPPED_BY)
    return record
