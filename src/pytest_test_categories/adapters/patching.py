"""Bookkeeping shared by the adapters that install patching wrappers.

Each wrapper records what it wraps and which blocker or monitor installed it, so
that a wrapper left behind after deactivation is not mistaken for the original.

"""

from __future__ import annotations

from typing import (
    TYPE_CHECKING,
    Any,
)

from pytest_test_categories.ports.network import BlockerState

if TYPE_CHECKING:
    from collections.abc import Callable

_WRAPPED_BY = '__test_categories_wrapped_by__'


def mark_wrapper(wrapper: Callable[..., Any], original: Callable[..., Any], owner: Any) -> Callable[..., Any]:  # noqa: ANN401
    """Record what a patching wrapper wraps, and which blocker or monitor installed it."""
    setattr(wrapper, _WRAPPED_BY, (wrapper, original, owner))
    return wrapper


def unwrap_leftover(function: Callable[..., Any]) -> Callable[..., Any]:
    """Return what a wrapper left behind by an inactive owner wraps.

    A test that mocks a patched function saves the wrapper and puts it back after
    the owner has deactivated. Treating it as the original would nest one more
    wrapper for every such test.

    The wrapper is matched by identity, so a decorator that copied its attributes
    is kept, as is the wrapper of an owner that is still active.

    """
    record: tuple[Any, Any, Any] = getattr(function, _WRAPPED_BY, (None, None, None))
    wrapper, original, owner = record
    if wrapper is not function or owner.state == BlockerState.ACTIVE:
        return function
    return unwrap_leftover(original)
