"""The plugin's per-test hook when something inside it fails."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pytest_test_categories import plugin
from pytest_test_categories.timers import FakeTimer
from pytest_test_categories.types import (
    PluginState,
    TimerState,
)

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


@pytest.mark.small
class DescribeRuntestProtocol:
    def it_restores_leftovers_when_stopping_the_timer_raises(self, mocker: MockerFixture) -> None:
        item = mocker.Mock(spec=pytest.Item, config=mocker.Mock(spec=pytest.Config), nodeid='test_case.py::test_case')
        timer = mocker.Mock(spec=FakeTimer, state=TimerState.RUNNING)
        timer.stop.side_effect = RuntimeError('broken timer')
        state = PluginState(timer_factory=FakeTimer)
        state.timers[item.nodeid] = timer
        item.config._test_categories_state = state
        restore = mocker.patch.object(plugin, 'restore_leftovers')
        hook = plugin.pytest_runtest_protocol(item, None)
        next(hook)

        with pytest.raises(RuntimeError, match='broken timer'):
            next(hook)

        restore.assert_called_once_with()
