"""The plugin's per-test hook when something inside it fails."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pytest_test_categories import plugin
from pytest_test_categories.types import TimerState

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


@pytest.mark.small
class DescribeRuntestProtocol:
    def it_restores_leftovers_when_stopping_the_timer_raises(self, mocker: MockerFixture) -> None:
        item = mocker.Mock(nodeid='test_case.py::test_case')
        timer = mocker.Mock(state=TimerState.RUNNING)
        timer.stop.side_effect = RuntimeError('broken timer')
        adapter = mocker.patch.object(plugin, 'PytestConfigAdapter')
        state = adapter.return_value.get_plugin_state.return_value
        state.test_size_report = None
        state.timers = {item.nodeid: timer}
        mocker.patch.object(plugin, '_ensure_discovery_service')
        restore = mocker.patch.object(plugin, 'restore_leftovers')
        hook = plugin.pytest_runtest_protocol(item, None)
        next(hook)

        with pytest.raises(RuntimeError, match='broken timer'):
            next(hook)
        # The plugin running this test uses what was patched, so put it back now
        mocker.stopall()

        restore.assert_called_once_with()
