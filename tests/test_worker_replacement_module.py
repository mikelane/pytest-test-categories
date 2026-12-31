"""Tests for recognizing the standard library replacing a pool worker."""

from __future__ import annotations

import gc
import threading
import weakref
from concurrent.futures import process as executor_process
from multiprocessing.pool import Pool
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pytest_test_categories.adapters import worker_replacement
from pytest_test_categories.adapters.filesystem import FilesystemPatchingBlocker
from pytest_test_categories.adapters.worker_replacement import StdlibWorkerReplacement
from pytest_test_categories.ports.filesystem import FilesystemOperation
from pytest_test_categories.ports.network import EnforcementMode
from pytest_test_categories.types import TestSize

if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture


def spawn_worker(replacement: StdlibWorkerReplacement) -> bool:
    return replacement.is_happening_here()


def management_loop(replacement: StdlibWorkerReplacement) -> bool:
    return spawn_worker(replacement)


def done_callback(replacement: StdlibWorkerReplacement) -> bool:
    return spawn_worker(replacement)


def management_loop_running_a_callback(replacement: StdlibWorkerReplacement) -> bool:
    return done_callback(replacement)


class ParkedThread:
    """A thread that starts now and runs its task when asked to."""

    def __init__(self, task: Callable[[], bool]) -> None:
        """Start the thread, which waits until ``run`` is called."""
        self._go = threading.Event()
        self._results: list[bool] = []
        self._thread = threading.Thread(target=self._run_when_asked, args=(task,))
        self._thread.start()

    def _run_when_asked(self, task: Callable[[], bool]) -> None:
        self._go.wait(5)
        self._results.append(task())

    def run(self) -> bool:
        self._go.set()
        self._thread.join(5)
        return self._results[0]


@pytest.fixture
def replacement(mocker: MockerFixture) -> StdlibWorkerReplacement:
    mocker.patch.object(
        worker_replacement, 'REPLACEMENT_CALLS', frozenset({(spawn_worker.__code__, management_loop.__code__)})
    )
    return StdlibWorkerReplacement()


@pytest.mark.medium
class DescribeStdlibWorkerReplacement:
    def it_recognizes_a_management_thread_that_predates_the_snapshot(
        self, replacement: StdlibWorkerReplacement
    ) -> None:
        thread = ParkedThread(lambda: management_loop(replacement))

        replacement.remember_running_threads()

        assert thread.run() is True

    def it_ignores_a_management_thread_started_after_the_snapshot(self, replacement: StdlibWorkerReplacement) -> None:
        replacement.remember_running_threads()

        assert ParkedThread(lambda: management_loop(replacement)).run() is False

    def it_ignores_a_direct_call_from_a_thread_that_predates_the_snapshot(
        self, replacement: StdlibWorkerReplacement
    ) -> None:
        thread = ParkedThread(lambda: spawn_worker(replacement))

        replacement.remember_running_threads()

        assert thread.run() is False

    def it_ignores_a_callback_run_by_the_management_loop(self, replacement: StdlibWorkerReplacement) -> None:
        thread = ParkedThread(lambda: management_loop_running_a_callback(replacement))

        replacement.remember_running_threads()

        assert thread.run() is False

    def it_lets_a_remembered_thread_be_garbage_collected_once_it_finishes(
        self, replacement: StdlibWorkerReplacement
    ) -> None:
        finish = threading.Event()
        thread = threading.Thread(target=finish.wait, args=(5,))
        thread.start()
        replacement.remember_running_threads()
        reference = weakref.ref(thread)

        finish.set()
        thread.join(5)
        del thread
        gc.collect()

        assert reference() is None


@pytest.mark.small
class DescribeStdlibNames:
    @pytest.mark.parametrize(
        'management_loop',
        [
            pytest.param(Pool._handle_workers, id='pool'),  # type: ignore[attr-defined]
            pytest.param(executor_process._ExecutorManagerThread.run, id='executor'),
        ],
    )
    def it_finds_how_this_python_replaces_a_worker(self, management_loop: Callable[..., object]) -> None:
        loops = {loop for _, loop in worker_replacement.REPLACEMENT_CALLS}

        assert management_loop.__code__ in loops

    def it_skips_a_call_that_the_caller_does_not_make(self) -> None:
        calls = worker_replacement.code_pairs(((ParkedThread, 'run'), (ParkedThread, '_run_when_asked')))

        assert calls == frozenset()

    def it_skips_a_call_whose_function_is_missing_from_this_python(self) -> None:
        calls = worker_replacement.code_pairs(((ParkedThread, 'no_such_method'), (ParkedThread, 'run')))

        assert calls == frozenset()

    def it_skips_a_call_whose_class_is_missing_from_this_python(self) -> None:
        calls = worker_replacement.code_pairs(((ParkedThread, 'run'), (None, 'run')))

        assert calls == frozenset()


@pytest.mark.small
class DescribeFilesystemAccessDuringAReplacement:
    def it_allows_the_writes_that_start_the_new_worker(self, mocker: MockerFixture) -> None:
        mocker.patch.object(StdlibWorkerReplacement, 'is_happening_here', autospec=True, return_value=True)
        blocker = FilesystemPatchingBlocker()
        blocker.activate(TestSize.SMALL, EnforcementMode.STRICT, frozenset())

        allowed = blocker.check_access_allowed(Path('pipe'), FilesystemOperation.WRITE)

        blocker.deactivate()
        assert allowed is True


MOCKED_LOOKUPS_OF_THE_CHECK = {
    'enumerate': """
import threading
import types

import pytest


@pytest.fixture
def workers(mocker):
    mocker.patch('threading.enumerate', return_value=[types.SimpleNamespace(name='worker-1')])


@pytest.mark.small
def it_runs(workers):
    assert [thread.name for thread in threading.enumerate()] == ['worker-1']
""",
    'current_thread': """
import threading
import types

import pytest


@pytest.mark.small
def it_runs(mocker, tmp_path):
    mocker.patch('threading.current_thread', return_value=types.SimpleNamespace(name='worker-1'))
    (tmp_path / 'log.txt').write_text(threading.current_thread().name)
""",
    '_getframe': """
import pytest


@pytest.mark.small
def it_runs(mocker, tmp_path):
    mocker.patch('sys._getframe')
    (tmp_path / 'log.txt').write_text('x')
""",
}


@pytest.mark.medium
class DescribeChecksWithMockedStandardLibraryLookups:
    @pytest.mark.parametrize('mocked', MOCKED_LOOKUPS_OF_THE_CHECK)
    def it_keeps_working_when_a_test_mocks_a_function_it_relies_on(
        self, pytester: pytest.Pytester, mocked: str
    ) -> None:
        pytester.makepyfile(test_mocks=MOCKED_LOOKUPS_OF_THE_CHECK[mocked])
        pytester.makeini('[pytest]\npython_functions = it_*\n')

        result = pytester.runpytest_subprocess(
            '--test-categories-enforcement=warn', '--test-categories-distribution-enforcement=off', timeout=20
        )

        result.assert_outcomes(passed=1)
