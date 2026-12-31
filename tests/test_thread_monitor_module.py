"""Test the thread monitor adapters.

This module tests both the FakeThreadMonitor (test adapter) and
ThreadPatchingMonitor (production adapter) implementations.

The thread monitors follow hexagonal architecture:
- ThreadMonitorPort is the Port (interface)
- FakeThreadMonitor is a Test Adapter (test double)
- ThreadPatchingMonitor is a Production Adapter (real implementation)

This follows the same pattern as the network blocker module, but with
WARNINGS instead of ERRORS since threading is harder to completely block.
"""

from __future__ import annotations

import concurrent.futures
import threading
import warnings
from typing import TYPE_CHECKING

import pytest
from icontract import ViolationError
from pydantic import ValidationError

from pytest_test_categories.adapters.fake_threading import FakeThreadMonitor
from pytest_test_categories.adapters.threading import ThreadPatchingMonitor
from pytest_test_categories.ports.network import (
    BlockerState,
    EnforcementMode,
)
from pytest_test_categories.ports.threading import (
    ThreadCreationAttempt,
)
from pytest_test_categories.types import TestSize

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

    from pytest_mock import MockerFixture


@pytest.mark.small
class DescribeFakeThreadMonitor:
    """Tests for the FakeThreadMonitor test double."""

    def it_starts_in_inactive_state(self) -> None:
        """Verify the monitor initializes in INACTIVE state."""
        monitor = FakeThreadMonitor()

        assert monitor.state == BlockerState.INACTIVE

    def it_transitions_to_active_on_activate(self) -> None:
        """Verify activate() transitions from INACTIVE to ACTIVE."""
        monitor = FakeThreadMonitor()

        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        assert monitor.state == BlockerState.ACTIVE

    def it_transitions_to_inactive_on_deactivate(self) -> None:
        """Verify deactivate() transitions from ACTIVE to INACTIVE."""
        monitor = FakeThreadMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        monitor.deactivate()

        assert monitor.state == BlockerState.INACTIVE

    def it_fails_to_activate_when_already_active(self) -> None:
        """Verify activate() raises when already ACTIVE."""
        monitor = FakeThreadMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        with pytest.raises(ViolationError, match='INACTIVE'):
            monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

    def it_fails_to_deactivate_when_inactive(self) -> None:
        """Verify deactivate() raises when already INACTIVE."""
        monitor = FakeThreadMonitor()

        with pytest.raises(ViolationError, match='ACTIVE'):
            monitor.deactivate()

    def it_records_activation_parameters(self) -> None:
        """Verify the monitor records test size and enforcement mode."""
        monitor = FakeThreadMonitor()

        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        assert monitor.current_test_size == TestSize.SMALL
        assert monitor.current_enforcement_mode == EnforcementMode.WARN

    def it_monitors_small_tests(self) -> None:
        """Verify small tests are monitored for threading."""
        monitor = FakeThreadMonitor()

        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        assert monitor.is_monitoring is True

    def it_does_not_monitor_medium_tests(self) -> None:
        """Verify medium tests are not monitored for threading."""
        monitor = FakeThreadMonitor()

        monitor.activate(TestSize.MEDIUM, EnforcementMode.WARN)

        assert monitor.is_monitoring is False

    def it_does_not_monitor_large_tests(self) -> None:
        """Verify large tests are not monitored for threading."""
        monitor = FakeThreadMonitor()

        monitor.activate(TestSize.LARGE, EnforcementMode.WARN)

        assert monitor.is_monitoring is False

    def it_does_not_monitor_xlarge_tests(self) -> None:
        """Verify xlarge tests are not monitored for threading."""
        monitor = FakeThreadMonitor()

        monitor.activate(TestSize.XLARGE, EnforcementMode.WARN)

        assert monitor.is_monitoring is False

    def it_records_thread_creation_attempts(self) -> None:
        """Verify the monitor tracks thread creation attempts."""
        monitor = FakeThreadMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        monitor.on_thread_creation('threading.Thread', 'test::fn')
        monitor.on_thread_creation('concurrent.futures.ThreadPoolExecutor', 'test::fn')

        assert len(monitor.thread_creation_attempts) == 2
        assert monitor.thread_creation_attempts[0] == ThreadCreationAttempt(
            thread_type='threading.Thread',
            test_nodeid='test::fn',
        )
        assert monitor.thread_creation_attempts[1] == ThreadCreationAttempt(
            thread_type='concurrent.futures.ThreadPoolExecutor',
            test_nodeid='test::fn',
        )

    def it_generates_warning_on_thread_creation_for_small_tests(self) -> None:
        """Verify warnings are generated for small tests using threading."""
        monitor = FakeThreadMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        monitor.on_thread_creation('threading.Thread', 'test_module.py::test_fn')

        assert len(monitor.warnings) == 1
        assert 'threading.Thread' in monitor.warnings[0]
        assert 'test_module.py::test_fn' in monitor.warnings[0]
        assert 'Small' in monitor.warnings[0]

    def it_does_not_generate_warning_for_medium_tests(self) -> None:
        """Verify no warnings for medium tests using threading."""
        monitor = FakeThreadMonitor()
        monitor.activate(TestSize.MEDIUM, EnforcementMode.WARN)

        monitor.on_thread_creation('threading.Thread', 'test_module.py::test_fn')

        assert len(monitor.warnings) == 0

    def it_does_not_generate_warning_for_large_tests(self) -> None:
        """Verify no warnings for large tests using threading."""
        monitor = FakeThreadMonitor()
        monitor.activate(TestSize.LARGE, EnforcementMode.WARN)

        monitor.on_thread_creation('threading.Thread', 'test_module.py::test_fn')

        assert len(monitor.warnings) == 0

    def it_does_not_generate_warning_for_xlarge_tests(self) -> None:
        """Verify no warnings for xlarge tests using threading."""
        monitor = FakeThreadMonitor()
        monitor.activate(TestSize.XLARGE, EnforcementMode.WARN)

        monitor.on_thread_creation('threading.Thread', 'test_module.py::test_fn')

        assert len(monitor.warnings) == 0

    def it_does_nothing_in_off_mode(self) -> None:
        """Verify no warnings in OFF mode even for small tests."""
        monitor = FakeThreadMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.OFF)

        monitor.on_thread_creation('threading.Thread', 'test_module.py::test_fn')

        assert len(monitor.warnings) == 0

    def it_fails_on_thread_creation_when_inactive(self) -> None:
        """Verify on_thread_creation raises when INACTIVE."""
        monitor = FakeThreadMonitor()

        with pytest.raises(ViolationError, match='ACTIVE'):
            monitor.on_thread_creation('threading.Thread', 'test::fn')

    def it_resets_to_initial_state(self) -> None:
        """Verify reset() returns monitor to initial state."""
        monitor = FakeThreadMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)
        monitor.on_thread_creation('threading.Thread', 'test::fn')

        monitor.reset()

        assert monitor.state == BlockerState.INACTIVE
        assert monitor.current_test_size is None
        assert monitor.current_enforcement_mode is None
        assert len(monitor.thread_creation_attempts) == 0
        assert len(monitor.warnings) == 0

    def it_resets_even_when_active(self) -> None:
        """Verify reset() works regardless of current state."""
        monitor = FakeThreadMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        monitor.reset()

        assert monitor.state == BlockerState.INACTIVE

    def it_tracks_call_counts(self) -> None:
        """Verify the monitor tracks method invocation counts."""
        monitor = FakeThreadMonitor()

        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)
        monitor.on_thread_creation('threading.Thread', 'test::fn')
        monitor.on_thread_creation('threading.Timer', 'test::fn')
        monitor.deactivate()

        assert monitor.activate_count == 1
        assert monitor.deactivate_count == 1
        assert monitor.thread_creation_count == 2


@pytest.mark.small
class DescribeThreadPatchingMonitor:
    """Tests for the ThreadPatchingMonitor production adapter."""

    def it_starts_in_inactive_state(self) -> None:
        """Verify the monitor initializes in INACTIVE state."""
        monitor = ThreadPatchingMonitor()

        assert monitor.state == BlockerState.INACTIVE

    def it_transitions_to_active_on_activate(self) -> None:
        """Verify activate() transitions from INACTIVE to ACTIVE."""
        monitor = ThreadPatchingMonitor()

        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        assert monitor.state == BlockerState.ACTIVE

        monitor.deactivate()

    def it_transitions_to_inactive_on_deactivate(self) -> None:
        """Verify deactivate() transitions from ACTIVE to INACTIVE."""
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        monitor.deactivate()

        assert monitor.state == BlockerState.INACTIVE

    def it_fails_to_activate_when_already_active(self) -> None:
        """Verify activate() raises when already ACTIVE."""
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        try:
            with pytest.raises(ViolationError, match='INACTIVE'):
                monitor.activate(TestSize.SMALL, EnforcementMode.WARN)
        finally:
            monitor.reset()

    def it_fails_to_deactivate_when_inactive(self) -> None:
        """Verify deactivate() raises when already INACTIVE."""
        monitor = ThreadPatchingMonitor()

        with pytest.raises(ViolationError, match='ACTIVE'):
            monitor.deactivate()

    def it_stores_activation_parameters(self) -> None:
        """Verify the monitor stores test size and enforcement mode."""
        monitor = ThreadPatchingMonitor()

        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        assert monitor.current_test_size == TestSize.SMALL
        assert monitor.current_enforcement_mode == EnforcementMode.WARN

        monitor.deactivate()

    def it_monitors_small_tests(self) -> None:
        """Verify small tests are monitored for threading."""
        monitor = ThreadPatchingMonitor()

        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        assert monitor.is_monitoring is True

        monitor.deactivate()

    def it_does_not_monitor_medium_tests(self) -> None:
        """Verify medium tests are not monitored for threading."""
        monitor = ThreadPatchingMonitor()

        monitor.activate(TestSize.MEDIUM, EnforcementMode.WARN)

        assert monitor.is_monitoring is False

        monitor.deactivate()

    def it_resets_to_initial_state(self) -> None:
        """Verify reset() returns monitor to initial state."""
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        monitor.reset()

        assert monitor.state == BlockerState.INACTIVE
        assert monitor.current_test_size is None
        assert monitor.current_enforcement_mode is None

    def it_patches_threading_module_on_activate(self) -> None:
        """Verify threading.Thread is patched when activated."""
        original_thread = threading.Thread
        monitor = ThreadPatchingMonitor()

        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        assert threading.Thread is not original_thread

        monitor.deactivate()

        assert threading.Thread is original_thread

    def it_restores_threading_module_on_deactivate(self) -> None:
        """Verify threading.Thread is restored when deactivated."""
        original_thread = threading.Thread
        monitor = ThreadPatchingMonitor()

        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)
        monitor.deactivate()

        assert threading.Thread is original_thread

    def it_restores_threading_module_on_reset(self) -> None:
        """Verify threading.Thread is restored on reset."""
        original_thread = threading.Thread
        monitor = ThreadPatchingMonitor()

        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)
        monitor.reset()

        assert threading.Thread is original_thread

    def it_patches_concurrent_futures_thread_pool_executor(self) -> None:
        """Verify ThreadPoolExecutor is patched when activated."""
        original_init = concurrent.futures.ThreadPoolExecutor.__init__
        monitor = ThreadPatchingMonitor()

        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        assert concurrent.futures.ThreadPoolExecutor.__init__ is not original_init

        monitor.deactivate()

    @pytest.mark.parametrize('restore', ['deactivate', 'reset'])
    def it_restores_the_thread_pool_executor_initializer(self, restore: str) -> None:
        original_init = concurrent.futures.ThreadPoolExecutor.__init__
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        getattr(monitor, restore)()

        assert concurrent.futures.ThreadPoolExecutor.__init__ is original_init


THREADS_TEST_FILE = """
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest


def run_thread(**kwargs):
    results = []
    thread = threading.Thread(target=results.append, args=(1,), **kwargs)
    thread.start()
    thread.join()
    return results


def run_pool():
    with ThreadPoolExecutor(max_workers=1) as pool:
        return [pool.submit(int, '1').result()]


KINDS = {{'thread': run_thread, 'daemon': lambda: run_thread(daemon=True), 'pool': run_pool}}


@pytest.mark.{size}
def it_uses_{kind}():
    assert KINDS['{kind}']() == [1]
"""


@pytest.mark.small
class DescribeThreadWarningModes:
    @pytest.mark.parametrize('mode', [EnforcementMode.STRICT, EnforcementMode.WARN])
    def it_warns_when_a_small_test_creates_a_thread(self, mode: EnforcementMode) -> None:
        monitor = ThreadPatchingMonitor()
        monitor.current_test_nodeid = 'test_x.py::it_x'
        monitor.activate(TestSize.SMALL, mode)

        with pytest.warns(UserWarning, match=r"Small test 'test_x.py::it_x' uses threading\.Thread"):
            threading.Thread(target=print)

        monitor.deactivate()

    def it_stays_silent_in_off_mode(self) -> None:
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.OFF)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            monitor.on_thread_creation('threading.Thread', 'test_x.py::it_x')

        monitor.deactivate()
        assert caught == []


@pytest.mark.medium
class DescribeExecutorWarnings:
    @pytest.mark.parametrize('executor_name', ['ThreadPoolExecutor', 'ProcessPoolExecutor'])
    def it_warns_when_a_small_test_creates_an_executor(self, executor_name: str) -> None:
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.STRICT)

        with pytest.warns(UserWarning, match=rf'uses concurrent\.futures\.{executor_name}'):
            getattr(concurrent.futures, executor_name)(max_workers=1).shutdown()

        monitor.deactivate()


@pytest.mark.medium
class DescribeLeftoverExecutorWrapper:
    def it_restores_the_real_initializer_after_a_mock_saved_the_wrapper(
        self, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
    ) -> None:
        before = concurrent.futures.ThreadPoolExecutor.__init__
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)
        with monkeypatch.context() as patch:
            patch.setattr(concurrent.futures.ThreadPoolExecutor, '__init__', mocker.stub())
            monitor.deactivate()
        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        monitor.deactivate()

        assert concurrent.futures.ThreadPoolExecutor.__init__ is before


@pytest.mark.medium
class DescribeMockedThreadPoolExecutorClass:
    @pytest.mark.parametrize('restore', ['deactivate', 'reset'])
    def it_restores_the_real_initializer_when_the_class_is_mocked_during_a_test(
        self, mocker: MockerFixture, restore: str
    ) -> None:
        real_class = concurrent.futures.ThreadPoolExecutor
        before = real_class.__init__
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.STRICT)
        mocker.patch('concurrent.futures.ThreadPoolExecutor')

        getattr(monitor, restore)()

        assert (monitor.state, real_class.__init__) == (BlockerState.INACTIVE, before)

    def it_activates_when_the_class_is_already_mocked(self, mocker: MockerFixture) -> None:
        real_class = concurrent.futures.ThreadPoolExecutor
        before = real_class.__init__
        executor = mocker.patch('concurrent.futures.ThreadPoolExecutor')
        monitor = ThreadPatchingMonitor()

        monitor.activate(TestSize.SMALL, EnforcementMode.STRICT)
        concurrent.futures.ThreadPoolExecutor(max_workers=2)
        monitor.deactivate()

        executor.assert_called_once_with(max_workers=2)
        assert real_class.__init__ is before


@pytest.mark.medium
class DescribeInitializerReplacedBeforeActivation:
    @pytest.mark.parametrize('mode', [EnforcementMode.STRICT, EnforcementMode.WARN])
    def it_leaves_the_replacement_in_place(self, mocker: MockerFixture, mode: EnforcementMode) -> None:
        replacement = mocker.patch.object(concurrent.futures.ThreadPoolExecutor, '__init__', return_value=None)
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, mode)

        during = concurrent.futures.ThreadPoolExecutor.__init__
        monitor.deactivate()

        assert (during, concurrent.futures.ThreadPoolExecutor.__init__) == (replacement, replacement)


@pytest.mark.medium
class DescribeInitializerForLargerTests:
    @pytest.mark.parametrize('size', [TestSize.MEDIUM, TestSize.LARGE])
    def it_does_not_install_a_wrapper(self, size: TestSize) -> None:
        original = concurrent.futures.ThreadPoolExecutor.__init__
        monitor = ThreadPatchingMonitor()
        monitor.activate(size, EnforcementMode.STRICT)

        during = concurrent.futures.ThreadPoolExecutor.__init__
        monitor.deactivate()

        assert during is original

    def it_removes_a_wrapper_left_behind_by_a_small_test(
        self, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
    ) -> None:
        original = concurrent.futures.ThreadPoolExecutor.__init__
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.STRICT)
        with monkeypatch.context() as patch:
            patch.setattr(concurrent.futures.ThreadPoolExecutor, '__init__', mocker.stub())
            monitor.deactivate()
        monitor.activate(TestSize.LARGE, EnforcementMode.STRICT)

        during = concurrent.futures.ThreadPoolExecutor.__init__
        monitor.deactivate()

        assert during is original


@pytest.mark.medium
class DescribeWrappersKeptAfterASmallTest:
    def it_stays_silent_after_deactivation(self) -> None:
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.STRICT)
        kept_thread_class = threading.Thread
        monitor.deactivate()

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            kept_thread_class(target=print)

        assert (caught, monitor.is_monitoring) == ([], False)

    def it_stays_silent_in_a_later_large_test(self) -> None:
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.STRICT)
        kept_thread_class = threading.Thread
        monitor.deactivate()
        monitor.activate(TestSize.LARGE, EnforcementMode.STRICT)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            kept_thread_class(target=print)

        monitor.deactivate()
        assert caught == []

    def it_keeps_the_executor_initializer_silent_after_deactivation(self) -> None:
        executor = object.__new__(concurrent.futures.ThreadPoolExecutor)
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.STRICT)
        kept_init = concurrent.futures.ThreadPoolExecutor.__init__
        monitor.deactivate()

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            kept_init(executor, max_workers=1)

        assert caught == []


PATCHED_CLASSES = [
    pytest.param(threading, 'Thread', {'target': print}, id='Thread'),
    pytest.param(concurrent.futures, 'ProcessPoolExecutor', {'max_workers': 1}, id='ProcessPoolExecutor'),
]


@pytest.mark.medium
class DescribeThreadAndProcessPoolClassPatching:
    @pytest.mark.parametrize(('module', 'name', 'arguments'), PATCHED_CLASSES)
    def it_warns_once_after_a_test_that_mocked_the_class(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mocker: MockerFixture,
        module: ModuleType,
        name: str,
        arguments: dict[str, object],
    ) -> None:
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.STRICT)
        with monkeypatch.context() as patch:
            patch.setattr(module, name, mocker.MagicMock())
            monitor.deactivate()
        monitor.activate(TestSize.SMALL, EnforcementMode.STRICT)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            getattr(module, name)(**arguments)

        monitor.deactivate()
        assert len([warning for warning in caught if 'Small test' in str(warning.message)]) == 1

    @pytest.mark.parametrize(('module', 'name', 'arguments'), PATCHED_CLASSES)
    @pytest.mark.parametrize('mode', [EnforcementMode.STRICT, EnforcementMode.WARN])
    @pytest.mark.parametrize('restore', ['deactivate', 'reset'])
    def it_leaves_a_class_replaced_before_activation(  # noqa: PLR0913
        self,
        mocker: MockerFixture,
        module: ModuleType,
        name: str,
        arguments: dict[str, object],
        mode: EnforcementMode,
        restore: str,
    ) -> None:
        replacement = mocker.patch.object(module, name)
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, mode)

        getattr(module, name)(**arguments)
        during = getattr(module, name)
        getattr(monitor, restore)()

        assert (during, getattr(module, name)) == (replacement, replacement)

    @pytest.mark.parametrize(('module', 'name', 'arguments'), PATCHED_CLASSES)
    @pytest.mark.parametrize('size', [TestSize.MEDIUM, TestSize.LARGE])
    def it_does_not_install_a_wrapper_for_larger_tests(
        self,
        module: ModuleType,
        name: str,
        arguments: dict[str, object],
        size: TestSize,
    ) -> None:
        original = getattr(module, name)
        monitor = ThreadPatchingMonitor()
        monitor.activate(size, EnforcementMode.STRICT)

        during = getattr(module, name)
        monitor.deactivate()

        assert during is original

    def it_leaves_a_subclass_of_its_wrapper_that_a_test_installed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.STRICT)

        class Subclass(threading.Thread):
            pass

        monitor.deactivate()
        monkeypatch.setattr(threading, 'Thread', Subclass)
        monitor.activate(TestSize.SMALL, EnforcementMode.STRICT)

        during = threading.Thread
        monitor.deactivate()

        assert (during, threading.Thread) == (Subclass, Subclass)


@pytest.mark.medium
class DescribeThreadWarningLocation:
    @pytest.mark.parametrize(
        'create',
        [
            pytest.param(lambda: threading.Thread(target=print), id='Thread'),
            pytest.param(lambda: threading.Timer(1, print), id='Timer'),
            pytest.param(lambda: concurrent.futures.ThreadPoolExecutor(max_workers=1), id='ThreadPoolExecutor'),
            pytest.param(lambda: concurrent.futures.ProcessPoolExecutor(max_workers=1), id='ProcessPoolExecutor'),
        ],
    )
    def it_points_at_the_line_creating_the_thread(self, create: Callable[[], object]) -> None:
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            create()

        monitor.deactivate()
        assert (caught[0].filename, caught[0].lineno) == (__file__, create.__code__.co_firstlineno)

    @pytest.mark.parametrize('mocked', ['inspect.currentframe', 'sys._getframe'])
    def it_points_at_the_creating_line_when_the_test_mocks_the_frame_lookup(
        self, mocker: MockerFixture, mocked: str
    ) -> None:
        monitor = ThreadPatchingMonitor()
        monitor.activate(TestSize.SMALL, EnforcementMode.WARN)
        mocker.patch(mocked, return_value=None)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            threading.Thread(target=print)

        monitor.deactivate()
        assert caught[0].filename == __file__


@pytest.mark.medium
class DescribeThreadWarningEndToEnd:
    @pytest.mark.parametrize('mode', ['strict', 'warn'])
    @pytest.mark.parametrize(
        ('kind', 'reported'),
        [
            ('thread', 'threading.Thread'),
            ('daemon', 'threading.Thread'),
            ('pool', 'concurrent.futures.ThreadPoolExecutor'),
        ],
    )
    def it_passes_and_names_the_test_and_the_thread_kind(
        self, pytester: pytest.Pytester, mode: str, kind: str, reported: str
    ) -> None:
        pytester.makepyfile(test_threads=THREADS_TEST_FILE.format(size='small', kind=kind))
        pytester.makeini('[pytest]\npython_functions = it_*\n')

        result = pytester.runpytest_subprocess(
            f'--test-categories-enforcement={mode}',
            '--test-categories-distribution-enforcement=off',
        )

        assert (result.ret, result.parseoutcomes()['passed']) == (0, 1)
        result.stdout.fnmatch_lines([f"*Small test 'test_threads.py::it_uses_{kind}*' uses {reported}.*"])

    @pytest.mark.parametrize(
        ('mode', 'size'),
        [('off', 'small'), ('strict', 'medium'), ('strict', 'large')],
    )
    def it_does_not_warn(self, pytester: pytest.Pytester, mode: str, size: str) -> None:
        pytester.makepyfile(test_threads=THREADS_TEST_FILE.format(size=size, kind='thread'))
        pytester.makeini('[pytest]\npython_functions = it_*\n')

        result = pytester.runpytest_subprocess(
            f'--test-categories-enforcement={mode}',
            '--test-categories-distribution-enforcement=off',
        )

        result.assert_outcomes(passed=1)
        result.stdout.no_fnmatch_line('*uses threading.Thread*')


@pytest.mark.small
class DescribeThreadCreationAttempt:
    """Tests for the ThreadCreationAttempt model."""

    def it_creates_immutable_record(self) -> None:
        """Verify ThreadCreationAttempt is immutable."""
        attempt = ThreadCreationAttempt(
            thread_type='threading.Thread',
            test_nodeid='test_module.py::test_fn',
        )

        with pytest.raises(ValidationError, match='frozen'):
            attempt.thread_type = 'modified'  # type: ignore[misc]

    def it_stores_thread_type_and_nodeid(self) -> None:
        """Verify ThreadCreationAttempt stores required fields."""
        attempt = ThreadCreationAttempt(
            thread_type='concurrent.futures.ThreadPoolExecutor',
            test_nodeid='tests/test_concurrent.py::test_parallel',
        )

        assert attempt.thread_type == 'concurrent.futures.ThreadPoolExecutor'
        assert attempt.test_nodeid == 'tests/test_concurrent.py::test_parallel'
