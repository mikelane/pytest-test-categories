"""Test the bookkeeping shared by the adapters that install patching wrappers."""

from __future__ import annotations

import functools
from typing import NamedTuple

import pytest

from pytest_test_categories.adapters.patching import (
    mark_wrapper,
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
