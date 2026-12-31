"""Test that SubprocessPatchingBlocker intercepts every multiprocessing worker start."""

from __future__ import annotations

import multiprocessing
import os
from multiprocessing.process import BaseProcess
from typing import TYPE_CHECKING

import pytest

from pytest_test_categories.adapters import process as process_adapter
from pytest_test_categories.adapters.process import SubprocessPatchingBlocker
from pytest_test_categories.exceptions import SubprocessViolationError
from pytest_test_categories.ports.network import EnforcementMode
from pytest_test_categories.types import TestSize
from tests._utils.forked_child import run_in_forked_child

if TYPE_CHECKING:
    from collections.abc import (
        Callable,
        Iterator,
    )

    from pytest_mock import (
        MockerFixture,
        MockType,
    )

START_METHODS = multiprocessing.get_all_start_methods()

WORKERS = """
import multiprocessing
from concurrent.futures import ProcessPoolExecutor

import pytest


def work():
    return 1


def put_work(results):
    results.put(work())


def via_process(context):
    results = context.SimpleQueue()
    process = context.Process(target=put_work, args=(results,))
    process.start()
    process.join()
    assert process.exitcode == 0
    return results.get()


def via_pool(context):
    with context.Pool(2) as pool:
        return pool.apply(work)


def via_executor(context):
    with ProcessPoolExecutor(max_workers=2, mp_context=context) as pool:
        return pool.submit(work).result()


def via_manager(context):
    with context.Manager() as manager:
        return len(manager.list([1]))


ENTRY_POINTS = {
    'process': via_process,
    'pool': via_pool,
    'executor': via_executor,
    'manager': via_manager,
}


@pytest.mark.SIZE
@pytest.mark.parametrize('method', multiprocessing.get_all_start_methods())
@pytest.mark.parametrize('entry_point', ENTRY_POINTS)
def it_runs_a_worker(entry_point, method):
    assert ENTRY_POINTS[entry_point](multiprocessing.get_context(method)) == 1


@pytest.mark.large
def it_has_no_leftover_workers():
    assert multiprocessing.active_children() == []


@pytest.mark.large
def it_finds_start_restored():
    assert multiprocessing.process.BaseProcess.start.__module__ == 'multiprocessing.process'
"""

DEFAULT_CONTEXT_FILE = """
import multiprocessing

import pytest


@pytest.mark.small
def it_starts_a_default_process():
    multiprocessing.Process(target=print).start()


class Subclass(multiprocessing.Process):
    pass


@pytest.mark.small
def it_starts_a_subclass_defined_before_the_test():
    Subclass().start()


@pytest.mark.small
def it_creates_a_process_without_starting_it():
    multiprocessing.Process(target=print)
"""

FORKED_CHILD_TEST_FILE = """
import multiprocessing
import os

import pytest

from pytest_test_categories.adapters.process import SubprocessPatchingBlocker
from pytest_test_categories.ports.network import EnforcementMode
from pytest_test_categories.types import TestSize


def start_in_forked_child():
    pid = os.fork()
    if not pid:
        try:
            process = multiprocessing.get_context('fork').Process(target=int)
            process.start()
            process.join()
            os._exit(process.exitcode)
        finally:
            os._exit(1)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status)


@pytest.mark.medium
def it_lets_a_forked_worker_start_processes():
    blocker = SubprocessPatchingBlocker()
    blocker.activate(TestSize.SMALL, EnforcementMode.STRICT)
    exit_code = start_in_forked_child()
    blocker.deactivate()

    assert exit_code == 0
"""

ENTRY_POINT_COUNT = 4 * len(START_METHODS)

WORKER_REPLACING_POOL_FILE = """
import multiprocessing

import pytest


@pytest.fixture
def pool():
    pool = multiprocessing.get_context('METHOD').Pool(1, maxtasksperchild=1)
    yield pool
    pool.terminate()


@pytest.mark.small
def it_gets_results_from_replaced_workers(pool):
    assert [pool.apply_async(abs, (number,)).get(timeout=20) for number in (-1, -2)] == [1, 2]
"""

WORKER_REPLACING_EXECUTOR_FILE = """
import multiprocessing
from concurrent.futures import ProcessPoolExecutor

import pytest


@pytest.fixture
def futures():
    context = multiprocessing.get_context('METHOD')
    executor = ProcessPoolExecutor(1, mp_context=context, max_tasks_per_child=1)
    yield [executor.submit(abs, number) for number in (-1, -2)]
    executor.shutdown(wait=False, cancel_futures=True)


@pytest.mark.small
def it_gets_results_from_replaced_workers(futures):
    assert [future.result(timeout=20) for future in futures] == [1, 2]
"""

PROCESS_STARTED_FROM_A_TEST_THREAD_FILE = """
import multiprocessing
import threading

import pytest


@pytest.fixture
def pool():
    with multiprocessing.get_context('METHOD').Pool(1) as pool:
        yield pool


@pytest.mark.small
def it_starts_a_process_from_a_thread(pool):
    process = multiprocessing.get_context('METHOD').Process(target=abs, args=(1,))
    thread = threading.Thread(target=process.start)
    thread.start()
    thread.join()
"""


SLOWER_THAN_A_SMALL_TEST_MAY_BE_FILE = """
import time

import pytest


@pytest.mark.small
def it_takes_its_time():
    time.sleep(1.1)
"""


# These inner tests check blocking, not speed, and on a busy machine a worker can take over a second
# to start. The plugin reads the duration from the report, so replacing its timer would change nothing
UNTIMED_CONFTEST = """
import pytest


@pytest.hookimpl(hookwrapper=True, trylast=True)
def pytest_runtest_makereport():
    report = (yield).get_result()
    report.duration = 0.0
"""


def _run(pytester: pytest.Pytester, source: str, mode: str, timeout: float = 120) -> pytest.RunResult:
    pytester.makeconftest(UNTIMED_CONFTEST)
    pytester.makepyfile(test_workers=source)
    pytester.makeini('[pytest]\npython_functions = it_*\n')
    return pytester.runpytest_subprocess(
        f'--test-categories-enforcement={mode}',
        '--test-categories-distribution-enforcement=off',
        timeout=timeout,
    )


@pytest.mark.medium
class DescribeMultiprocessingEnforcementEndToEnd:
    def it_does_not_time_the_inner_tests(self, pytester: pytest.Pytester) -> None:
        result = _run(pytester, SLOWER_THAN_A_SMALL_TEST_MAY_BE_FILE, 'off')

        result.assert_outcomes(passed=1)

    def it_blocks_every_worker_entry_point_without_leaving_workers(self, pytester: pytest.Pytester) -> None:
        result = _run(pytester, WORKERS.replace('SIZE', 'small'), 'strict')

        result.assert_outcomes(passed=2, failed=ENTRY_POINT_COUNT)
        result.stdout.fnmatch_lines(['*SubprocessViolationError*'])
        result.stdout.fnmatch_lines(['*Attempted multiprocessing.Process: *'] * ENTRY_POINT_COUNT)
        result.stdout.no_fnmatch_line('*FilesystemAccessViolationError*')

    def it_lets_workers_run_in_warn_mode_and_records_violations(self, pytester: pytest.Pytester) -> None:
        result = _run(pytester, WORKERS.replace('SIZE', 'small'), 'warn')

        assert (result.ret, result.parseoutcomes()['passed']) == (0, ENTRY_POINT_COUNT + 2)
        result.stdout.fnmatch_lines(['*Process:*tests*'])

    @pytest.mark.parametrize(('size', 'mode'), [('small', 'off'), ('medium', 'strict'), ('large', 'strict')])
    def it_does_not_affect_allowed_tests(self, pytester: pytest.Pytester, size: str, mode: str) -> None:
        result = _run(pytester, WORKERS.replace('SIZE', size), mode)

        assert (result.ret, result.parseoutcomes()['passed']) == (0, ENTRY_POINT_COUNT + 2)
        result.stdout.no_fnmatch_line('*Process:*tests*')

    @pytest.mark.parametrize('method', START_METHODS)
    def it_lets_a_pool_that_predates_the_test_replace_its_workers(self, pytester: pytest.Pytester, method: str) -> None:
        result = _run(pytester, WORKER_REPLACING_POOL_FILE.replace('METHOD', method), 'strict', timeout=30)

        result.assert_outcomes(passed=1)

    @pytest.mark.parametrize('method', [method for method in START_METHODS if method != 'fork'])
    def it_lets_an_executor_that_predates_the_test_replace_its_workers(
        self, pytester: pytest.Pytester, method: str
    ) -> None:
        result = _run(pytester, WORKER_REPLACING_EXECUTOR_FILE.replace('METHOD', method), 'strict', timeout=30)

        result.assert_outcomes(passed=1)

    @pytest.mark.parametrize('method', START_METHODS)
    def it_blocks_a_process_started_from_a_thread_of_the_test(self, pytester: pytest.Pytester, method: str) -> None:
        result = _run(pytester, PROCESS_STARTED_FROM_A_TEST_THREAD_FILE.replace('METHOD', method), 'strict')

        result.stdout.fnmatch_lines(['*Attempted multiprocessing.Process: abs*', '1 test failed due to violations'])

    def it_blocks_default_and_subclassed_processes_only_when_started(self, pytester: pytest.Pytester) -> None:
        result = _run(pytester, DEFAULT_CONTEXT_FILE, 'strict')

        result.assert_outcomes(passed=1, failed=2)
        result.stdout.fnmatch_lines(
            ['*Attempted multiprocessing.Process: print*', '*Attempted multiprocessing.Process: Subclass*']
        )
        result.stdout.no_fnmatch_line('*FilesystemAccessViolationError*')

    @pytest.mark.skipif(not hasattr(os, 'fork'), reason='os.fork is not available')
    def it_lets_a_forked_worker_start_processes(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(test_forked_child=FORKED_CHILD_TEST_FILE)
        pytester.makeini('[pytest]\npython_functions = it_*\n')

        result = pytester.runpytest_subprocess('--test-categories-distribution-enforcement=off', timeout=60)

        result.assert_outcomes(passed=1)


@pytest.fixture
def start(mocker: MockerFixture) -> MockType:
    stub = mocker.patch.object(BaseProcess, 'start', autospec=True)
    mocker.patch.object(process_adapter, 'REAL_PROCESS_START', stub)
    return stub


@pytest.fixture
def violations(mocker: MockerFixture) -> MockType:
    return mocker.stub()


@pytest.fixture
def activate_blocker(
    start: MockType,  # noqa: ARG001 - stubbed before the blocker wraps it
    violations: MockType,
) -> Iterator[Callable[[EnforcementMode], SubprocessPatchingBlocker]]:
    blocker = SubprocessPatchingBlocker()
    blocker.violation_callback = violations

    def activate(mode: EnforcementMode) -> SubprocessPatchingBlocker:
        blocker.current_test_nodeid = 'test_x.py::it_x'
        blocker.activate(TestSize.SMALL, mode)
        return blocker

    yield activate
    blocker.reset()


@pytest.mark.medium
class DescribeProcessStartInterception:
    def it_records_exactly_one_violation_per_start_in_warn_mode(
        self,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        start: MockType,
        violations: MockType,
    ) -> None:
        activate_blocker(EnforcementMode.WARN)
        process = multiprocessing.Process(target=print)

        process.start()

        violations.assert_called_once_with(
            'process',
            'test_x.py::it_x',
            'Attempted subprocess via multiprocessing.Process: print',
            failed=False,
        )
        start.assert_called_once_with(process)

    def it_names_a_process_without_a_target_by_its_class(
        self,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
    ) -> None:
        activate_blocker(EnforcementMode.STRICT)

        with pytest.raises(SubprocessViolationError) as exc_info:
            multiprocessing.Process().start()

        assert exc_info.value.command == 'Process'

    @pytest.mark.skipif(not hasattr(os, 'fork'), reason='Windows has no fork')
    def it_passes_through_in_a_forked_child(
        self,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        start: MockType,
        violations: MockType,
    ) -> None:
        activate_blocker(EnforcementMode.STRICT)

        def starts_without_a_violation() -> bool:
            multiprocessing.Process().start()
            return (start.call_count, violations.call_count) == (1, 0)

        assert run_in_forked_child(starts_without_a_violation) == 0

    def it_stays_in_force_when_a_test_mocks_getpid(
        self,
        mocker: MockerFixture,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        start: MockType,
    ) -> None:
        activate_blocker(EnforcementMode.STRICT)
        mocker.patch('os.getpid', return_value=os.getpid() + 1)

        with pytest.raises(SubprocessViolationError):
            multiprocessing.Process().start()

        start.assert_not_called()

    def it_passes_through_a_wrapper_kept_after_deactivation(
        self,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        start: MockType,
        violations: MockType,
    ) -> None:
        blocker = activate_blocker(EnforcementMode.STRICT)
        kept = BaseProcess.start
        blocker.deactivate()
        process = multiprocessing.Process()

        kept(process)

        start.assert_called_once_with(process)
        violations.assert_not_called()

    @pytest.mark.parametrize('restore', ['deactivate', 'reset'])
    def it_restores_the_original_start(
        self,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        start: MockType,
        restore: str,
    ) -> None:
        blocker = activate_blocker(EnforcementMode.STRICT)

        getattr(blocker, restore)()

        assert BaseProcess.start is start

    def it_restores_the_real_start_after_a_mock_saved_the_wrapper(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mocker: MockerFixture,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        start: MockType,
    ) -> None:
        blocker = activate_blocker(EnforcementMode.STRICT)
        with monkeypatch.context() as patch:
            patch.setattr(BaseProcess, 'start', mocker.stub())
            blocker.deactivate()
        activate_blocker(EnforcementMode.STRICT)

        blocker.deactivate()

        assert BaseProcess.start is start

    def it_leaves_the_process_class_alone(
        self,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
    ) -> None:
        original = multiprocessing.Process

        activate_blocker(EnforcementMode.STRICT)

        assert multiprocessing.Process is original


@pytest.mark.medium
class DescribeProcessStartReplacedBeforeActivation:
    @pytest.mark.parametrize('mode', [EnforcementMode.STRICT, EnforcementMode.WARN])
    def it_leaves_the_replacement_in_place(
        self, mocker: MockerFixture, violations: MockType, mode: EnforcementMode
    ) -> None:
        replacement = mocker.patch.object(BaseProcess, 'start')
        blocker = SubprocessPatchingBlocker()
        blocker.violation_callback = violations
        blocker.activate(TestSize.SMALL, mode)

        multiprocessing.Process().start()
        during = BaseProcess.start
        blocker.deactivate()

        assert (during, BaseProcess.start) == (replacement, replacement)
        violations.assert_not_called()


@pytest.mark.medium
class DescribeProcessStartForLargerTests:
    @pytest.mark.parametrize('size', [TestSize.MEDIUM, TestSize.LARGE])
    def it_does_not_install_a_wrapper(self, size: TestSize) -> None:
        original = BaseProcess.start
        blocker = SubprocessPatchingBlocker()
        blocker.activate(size, EnforcementMode.STRICT)

        during = BaseProcess.start
        blocker.deactivate()

        assert during is original

    def it_removes_a_wrapper_left_behind_by_a_small_test(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mocker: MockerFixture,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        start: MockType,
    ) -> None:
        blocker = activate_blocker(EnforcementMode.STRICT)
        with monkeypatch.context() as patch:
            patch.setattr(BaseProcess, 'start', mocker.stub())
            blocker.deactivate()

        blocker.activate(TestSize.LARGE, EnforcementMode.STRICT)

        assert BaseProcess.start is start
