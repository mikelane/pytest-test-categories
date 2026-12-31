"""Bookkeeping shared by the adapters that install patching wrappers.

Each wrapper records what it wraps and which blocker or monitor installed it, so
that a wrapper left behind after deactivation is not mistaken for the original.

"""

from __future__ import annotations

from typing import (
    TYPE_CHECKING,
    Any,
    Protocol,
)

from pytest_test_categories.ports.network import BlockerState

if TYPE_CHECKING:
    from collections.abc import Callable

_WRAPPED_BY = '__test_categories_wrapped_by__'


class _WrapperOwner(Protocol):
    """A blocker or monitor that installs patching wrappers."""

    @property
    def state(self) -> BlockerState:
        """Whether the owner is active."""


def mark_wrapper(
    wrapper: Callable[..., Any],
    original: Callable[..., Any],
    owner: _WrapperOwner,
) -> Callable[..., Any]:
    """Record what a patching wrapper wraps, and which blocker or monitor installed it."""
    setattr(wrapper, _WRAPPED_BY, (wrapper, original, owner))
    return wrapper


def unwrap_leftover(function: Callable[..., Any]) -> Callable[..., Any]:
    """Return what a wrapper left behind by an inactive owner wraps.

    A test that mocks a patched function saves the wrapper and puts it back after
    the owner has deactivated. Treating it as the original would nest one more
    wrapper for every such test.

    The wrapper of an owner that is still active is kept.

    """
    record = _wrapper_record(function)
    if record is None or record[1].state == BlockerState.ACTIVE:
        return function
    return unwrap_leftover(record[0])


def patchable_original(function: Callable[..., Any], real: Callable[..., Any]) -> Callable[..., Any] | None:
    """Return what a new wrapper around function should wrap, if anything.

    A function that is no longer the real one, looking beneath our own wrappers,
    has been replaced, usually by a test's mock. Wrapping it would report the
    mock as the real thing, so it is left alone and None is returned.

    """
    original = unwrap_leftover(function)
    return original if _beneath_wrappers(original) is real else None


def _beneath_wrappers(function: Callable[..., Any]) -> Callable[..., Any]:
    record = _wrapper_record(function)
    return function if record is None else _beneath_wrappers(record[0])


def _wrapper_record(function: Callable[..., Any]) -> tuple[Callable[..., Any], _WrapperOwner] | None:
    """Return the original and owner of a patching wrapper.

    The wrapper is matched by identity, so a decorator that copied its attributes
    is not mistaken for it.

    """
    record: tuple[Any, Any, Any] = getattr(function, _WRAPPED_BY, (None, None, None))
    wrapper, original, owner = record
    return (original, owner) if wrapper is function else None
