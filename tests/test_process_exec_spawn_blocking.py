"""Test that SubprocessPatchingBlocker intercepts the os.exec* and os.spawn* families.

A successful os.exec* call replaces the running interpreter, so no test here may
reach a real one in-process: end-to-end tests run pytest in a disposable child,
and in-process tests stub the os primitives before activating the blocker.

S606 is suppressed because calling these functions is the behavior under test.
"""
# ruff: noqa: S606

from __future__ import annotations

import inspect
import os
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

EXEC_FAMILY = ('execl', 'execle', 'execlp', 'execlpe', 'execv', 'execve', 'execvp', 'execvpe')

SPAWN_FAMILY = ('spawnl', 'spawnle', 'spawnlp', 'spawnlpe', 'spawnv', 'spawnve', 'spawnvp', 'spawnvpe')

AVAILABLE_SPAWN_COUNT = sum(hasattr(os, name) for name in SPAWN_FAMILY)

EXEC_REPORTS = [f'*Attempted os.{name}: *' for name in EXEC_FAMILY]

SPAWN_REPORTS = [f'*Attempted os.{name}: *' for name in SPAWN_FAMILY if hasattr(os, name)]

SPAWN_TEST_FILE = """
import os
import sys

import pytest

PYTHON = sys.executable
ENV = dict(os.environ)
ARGV = [PYTHON, '-c', 'pass']

CALLS = {
    'spawnl': (PYTHON, *ARGV),
    'spawnle': (PYTHON, *ARGV, ENV),
    'spawnlp': (PYTHON, *ARGV),
    'spawnlpe': (PYTHON, *ARGV, ENV),
    'spawnv': (PYTHON, ARGV),
    'spawnve': (PYTHON, ARGV, ENV),
    'spawnvp': (PYTHON, ARGV),
    'spawnvpe': (PYTHON, ARGV, ENV),
}


@pytest.mark.small
@pytest.mark.parametrize('name', [name for name in CALLS if hasattr(os, name)])
def it_spawns_a_process(name):
    getattr(os, name)(os.P_WAIT, *CALLS[name])


@pytest.mark.small
def it_runs_afterwards():
    assert True
"""

FORKED_CHILD_TEST_FILE = """
import os
import sys

import pytest

from pytest_test_categories.adapters.process import SubprocessPatchingBlocker
from pytest_test_categories.ports.network import EnforcementMode
from pytest_test_categories.types import TestSize


def run_in_forked_child():
    pid = os.fork()
    if not pid:
        try:
            os.execv(sys.executable, [sys.executable, '-c', 'raise SystemExit(7)'])
        finally:
            os._exit(1)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status)


@pytest.mark.medium
def it_lets_a_forked_child_exec():
    blocker = SubprocessPatchingBlocker()
    blocker.activate(TestSize.SMALL, EnforcementMode.STRICT)
    exit_code = run_in_forked_child()
    blocker.deactivate()

    assert exit_code == 7
"""

EXEC_TEST_FILE = """
import os
import sys

import pytest

PYTHON = sys.executable
ENV = dict(os.environ)
ARGV = [PYTHON, '-c', 'pass']

CALLS = {
    'execl': (PYTHON, *ARGV),
    'execle': (PYTHON, *ARGV, ENV),
    'execlp': (PYTHON, *ARGV),
    'execlpe': (PYTHON, *ARGV, ENV),
    'execv': (PYTHON, ARGV),
    'execve': (PYTHON, ARGV, ENV),
    'execvp': (PYTHON, ARGV),
    'execvpe': (PYTHON, ARGV, ENV),
}


@pytest.mark.small
@pytest.mark.parametrize('name', CALLS)
def it_replaces_the_process(name):
    getattr(os, name)(*CALLS[name])


@pytest.mark.small
def it_runs_afterwards():
    assert True
"""


def _current_functions(names: tuple[str, ...]) -> list[object]:
    return [getattr(os, name, None) for name in names]


@pytest.mark.medium
class DescribeExecAndSpawnEnforcementEndToEnd:
    def it_fails_each_exec_call_and_keeps_running(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(test_exec_calls=EXEC_TEST_FILE)
        pytester.makeini('[pytest]\npython_functions = it_*\n')

        result = pytester.runpytest_subprocess(
            '--test-categories-enforcement=strict',
            '--test-categories-distribution-enforcement=off',
        )

        result.assert_outcomes(failed=len(EXEC_FAMILY), passed=1)
        result.stdout.fnmatch_lines(['*SubprocessViolationError*'])
        result.stdout.fnmatch_lines(EXEC_REPORTS)

    def it_fails_each_spawn_call_and_keeps_running(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(test_spawn_calls=SPAWN_TEST_FILE)
        pytester.makeini('[pytest]\npython_functions = it_*\n')

        result = pytester.runpytest_subprocess(
            '--test-categories-enforcement=strict',
            '--test-categories-distribution-enforcement=off',
        )

        result.assert_outcomes(failed=AVAILABLE_SPAWN_COUNT, passed=1)
        result.stdout.fnmatch_lines(['*SubprocessViolationError*'])
        result.stdout.fnmatch_lines(SPAWN_REPORTS)

    @pytest.mark.skipif(not hasattr(os, 'fork'), reason='os.fork is not available')
    def it_lets_a_forked_child_exec(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(test_forked_child=FORKED_CHILD_TEST_FILE)
        pytester.makeini('[pytest]\npython_functions = it_*\n')

        result = pytester.runpytest_subprocess('--test-categories-distribution-enforcement=off')

        result.assert_outcomes(passed=1)


def _spawnv_parameters(mode: int, file: str, args: list[str]) -> None:
    pass


def _spawnve_parameters(mode: int, file: str, args: list[str], env: dict[str, str]) -> None:
    pass


# Pinned because a platform may lack these, or name their parameters differently
SPAWNV_SIGNATURES = {
    'spawnv': inspect.signature(_spawnv_parameters),
    'spawnve': inspect.signature(_spawnve_parameters),
    'spawnvp': inspect.signature(_spawnv_parameters),
    'spawnvpe': inspect.signature(_spawnve_parameters),
}


def _register_as_real(mocker: MockerFixture, stubs: dict[str, MockType]) -> None:
    mocker.patch.dict(process_adapter.REAL_OS_FUNCTIONS, stubs)
    mocker.patch.dict(process_adapter.OS_SIGNATURES, SPAWNV_SIGNATURES)


@pytest.fixture
def exec_primitives(mocker: MockerFixture) -> None:
    stubs = {name: mocker.patch.object(os, name, side_effect=FileNotFoundError) for name in ('execv', 'execve')}
    mocker.patch.dict(process_adapter.REAL_OS_FUNCTIONS, stubs)


@pytest.fixture
def violations(mocker: MockerFixture) -> MockType:
    return mocker.stub()


@pytest.fixture
def activate_blocker(violations: MockType) -> Iterator[Callable[[EnforcementMode], SubprocessPatchingBlocker]]:
    blocker = SubprocessPatchingBlocker()
    blocker.violation_callback = violations

    def activate(mode: EnforcementMode) -> SubprocessPatchingBlocker:
        blocker.current_test_nodeid = 'test_x.py::it_x'
        blocker.activate(TestSize.SMALL, mode)
        return blocker

    yield activate
    blocker.reset()


@pytest.mark.medium
class DescribeExecInterception:
    @pytest.mark.parametrize(
        ('name', 'call_args'),
        [
            ('execl', ('/bin/tool', 'tool', '-x')),
            ('execle', ('/bin/tool', 'tool', '-x', {})),
            ('execlp', ('/bin/tool', 'tool', '-x')),
            ('execlpe', ('/bin/tool', 'tool', '-x', {})),
            ('execv', ('/bin/tool', ['tool', '-x'])),
            ('execve', ('/bin/tool', ['tool', '-x'], {})),
            ('execvp', ('/bin/tool', ['tool', '-x'])),
            ('execvpe', (b'/bin/tool', [b'tool', b'-x'], {})),
        ],
    )
    def it_reports_the_executable_and_its_arguments(
        self,
        exec_primitives: None,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        name: str,
        call_args: tuple[object, ...],
    ) -> None:
        activate_blocker(EnforcementMode.STRICT)

        with pytest.raises(SubprocessViolationError) as exc_info:
            getattr(os, name)(*call_args)

        assert (exc_info.value.method, exc_info.value.command, exc_info.value.command_args) == (
            f'os.{name}',
            '/bin/tool',
            ('-x',),
        )

    @pytest.mark.parametrize(
        ('name', 'call_args'),
        [
            ('execl', ('/bin/tool', 'tool')),
            ('execlp', ('tool', 'tool')),
            ('execvpe', ('tool', ['tool'], {'PATH': '/first:/second'})),
        ],
    )
    def it_records_one_violation_for_a_delegating_call_in_warn_mode(
        self,
        exec_primitives: None,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        violations: MockType,
        name: str,
        call_args: tuple[object, ...],
    ) -> None:
        activate_blocker(EnforcementMode.WARN)

        with pytest.raises(FileNotFoundError):
            getattr(os, name)(*call_args)

        violations.assert_called_once_with(
            'process', 'test_x.py::it_x', f'Attempted subprocess via os.{name}: {call_args[0]}', failed=False
        )

    def it_records_each_separate_call_in_warn_mode(
        self,
        exec_primitives: None,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        violations: MockType,
    ) -> None:
        activate_blocker(EnforcementMode.WARN)

        with pytest.raises(FileNotFoundError):
            os.execl('/bin/tool', 'tool')
        with pytest.raises(FileNotFoundError):
            os.execl('/bin/tool', 'tool')

        assert violations.call_count == 2

    def it_passes_through_a_wrapper_kept_after_deactivation(
        self,
        exec_primitives: None,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        violations: MockType,
    ) -> None:
        blocker = activate_blocker(EnforcementMode.STRICT)
        kept = os.execv
        blocker.deactivate()

        with pytest.raises(FileNotFoundError):
            kept('/bin/true', ['true'])

        violations.assert_not_called()

    def it_restores_the_real_function_after_a_mock_saved_the_wrapper(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mocker: MockerFixture,
        exec_primitives: None,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
    ) -> None:
        before = os.execv
        blocker = activate_blocker(EnforcementMode.STRICT)
        with monkeypatch.context() as patch:
            patch.setattr(os, 'execv', mocker.stub())
            blocker.deactivate()
        activate_blocker(EnforcementMode.STRICT)

        blocker.deactivate()

        assert os.execv is before

    def it_stays_in_force_when_a_test_mocks_getpid(
        self,
        mocker: MockerFixture,
        exec_primitives: None,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
    ) -> None:
        activate_blocker(EnforcementMode.STRICT)
        mocker.patch('os.getpid', return_value=4242)

        with pytest.raises(SubprocessViolationError):
            os.execv('/bin/tool', ['tool'])

    @pytest.mark.skipif(not hasattr(os, 'fork'), reason='Windows has no fork')
    def it_passes_through_without_a_violation_in_a_forked_child(
        self,
        exec_primitives: None,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        violations: MockType,
    ) -> None:
        activate_blocker(EnforcementMode.STRICT)

        def reaches_the_real_exec_without_a_violation() -> bool:
            with pytest.raises(FileNotFoundError):
                os.execv('/bin/tool', ['tool'])
            return violations.call_count == 0

        assert run_in_forked_child(reaches_the_real_exec_without_a_violation) == 0

    def it_reports_the_function_name_when_called_without_arguments(
        self,
        exec_primitives: None,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
    ) -> None:
        activate_blocker(EnforcementMode.STRICT)

        with pytest.raises(SubprocessViolationError) as exc_info:
            os.execv()  # type: ignore[call-arg]

        assert exc_info.value.command == 'execv'

    def it_skips_functions_the_platform_lacks(
        self,
        monkeypatch: pytest.MonkeyPatch,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
    ) -> None:
        monkeypatch.delattr(os, 'execlpe')

        activate_blocker(EnforcementMode.STRICT).deactivate()

        assert not hasattr(os, 'execlpe')

    @pytest.mark.parametrize('restore', ['deactivate', 'reset'])
    def it_restores_the_original_functions(
        self,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        restore: str,
    ) -> None:
        originals = _current_functions(EXEC_FAMILY)
        blocker = activate_blocker(EnforcementMode.STRICT)

        getattr(blocker, restore)()

        assert _current_functions(EXEC_FAMILY) == originals


@pytest.mark.medium
class DescribeSpawnInterception:
    @pytest.fixture
    def spawn_primitives(self, mocker: MockerFixture) -> None:
        stubs = {
            name: mocker.patch.object(os, name, create=True, return_value=0)
            for name in ('spawnv', 'spawnve', 'spawnvp', 'spawnvpe')
        }
        _register_as_real(mocker, stubs)

    @pytest.mark.parametrize(
        ('name', 'call_args'),
        [
            ('spawnv', (0, '/bin/tool', ['tool', '-x'])),
            ('spawnve', (0, '/bin/tool', ['tool', '-x'], {})),
            ('spawnvp', (0, '/bin/tool', ['tool', '-x'])),
            ('spawnvpe', (0, '/bin/tool', ['tool', '-x'], {})),
        ],
    )
    def it_reports_the_executable_and_its_arguments(
        self,
        spawn_primitives: None,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        name: str,
        call_args: tuple[object, ...],
    ) -> None:
        activate_blocker(EnforcementMode.STRICT)

        with pytest.raises(SubprocessViolationError) as exc_info:
            getattr(os, name)(*call_args)

        assert (exc_info.value.method, exc_info.value.command, exc_info.value.command_args) == (
            f'os.{name}',
            '/bin/tool',
            ('-x',),
        )

    @pytest.mark.skipif(not hasattr(os, 'spawnlpe'), reason='os.spawnlpe is not available')
    @pytest.mark.parametrize(
        ('name', 'call_args'),
        [
            ('spawnl', (0, '/bin/tool', 'tool', '-x')),
            ('spawnle', (0, '/bin/tool', 'tool', '-x', {})),
            ('spawnlp', (0, '/bin/tool', 'tool', '-x')),
            ('spawnlpe', (0, '/bin/tool', 'tool', '-x', {})),
        ],
    )
    def it_records_one_violation_for_a_delegating_call_in_warn_mode(
        self,
        spawn_primitives: None,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        violations: MockType,
        name: str,
        call_args: tuple[object, ...],
    ) -> None:
        activate_blocker(EnforcementMode.WARN)

        getattr(os, name)(*call_args)

        violations.assert_called_once_with(
            'process', 'test_x.py::it_x', f'Attempted subprocess via os.{name}: /bin/tool -x', failed=False
        )

    @pytest.mark.parametrize('restore', ['deactivate', 'reset'])
    def it_restores_the_original_functions(
        self,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        restore: str,
    ) -> None:
        originals = _current_functions(SPAWN_FAMILY)
        blocker = activate_blocker(EnforcementMode.STRICT)

        getattr(blocker, restore)()

        assert _current_functions(SPAWN_FAMILY) == originals


MALFORMED_CALLS = [
    ('execv', ('/bin/tool',), {}),
    ('execv', (None, ['tool']), {}),
    ('execv', ('/bin/tool', 'tool'), {}),
    ('execv', ('/bin/tool', ['tool', 1]), {}),
    ('execv', ('/bin/tool', ['tool'], 'extra'), {}),
    ('execve', ('/bin/tool', ['tool']), {}),
    ('spawnv', (0, '/bin/tool'), {}),
    ('spawnv', (0, 1.5, ['tool']), {}),
    ('spawnl', (), {'mode': 0}),
    ('execlp', (), {'unknown': 1}),
]


@pytest.mark.medium
class DescribeMalformedAndUnusualCalls:
    @pytest.mark.parametrize(('name', 'call_args', 'keywords'), MALFORMED_CALLS)
    def it_leaves_a_malformed_call_to_the_original_function(  # noqa: PLR0913
        self,
        mocker: MockerFixture,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        violations: MockType,
        name: str,
        call_args: tuple[object, ...],
        keywords: dict[str, object],
    ) -> None:
        original = mocker.patch.object(os, name, side_effect=TypeError)
        mocker.patch.dict(process_adapter.REAL_OS_FUNCTIONS, {name: original})
        activate_blocker(EnforcementMode.STRICT)

        with pytest.raises(TypeError):
            getattr(os, name)(*call_args, **keywords)

        original.assert_called_once_with(*call_args, **keywords)
        violations.assert_not_called()

    @pytest.mark.parametrize(
        ('name', 'call_args', 'keywords', 'command', 'arguments'),
        [
            ('spawnv', (), {'args': ['tool', '-x'], 'file': '/bin/tool', 'mode': 0}, '/bin/tool', ('-x',)),
            ('spawnve', (0,), {'env': {}, 'args': ['tool'], 'file': '/bin/tool'}, '/bin/tool', ()),
            ('execve', (), {'argv': ['tool', '-x'], 'env': {}, 'path': '/bin/tool'}, '/bin/tool', ('-x',)),
            ('execvp', (), {'args': ['tool', b'-x'], 'file': b'tool'}, 'tool', ('-x',)),
            ('execve', (987654, ['tool'], {}), {}, '987654', ()),
        ],
    )
    def it_describes_any_valid_call(  # noqa: PLR0913
        self,
        mocker: MockerFixture,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        name: str,
        call_args: tuple[object, ...],
        keywords: dict[str, object],
        command: str,
        arguments: tuple[str, ...],
    ) -> None:
        _register_as_real(mocker, {name: mocker.patch.object(os, name)})
        activate_blocker(EnforcementMode.STRICT)

        with pytest.raises(SubprocessViolationError) as exc_info:
            getattr(os, name)(*call_args, **keywords)

        assert (exc_info.value.command, exc_info.value.command_args) == (command, arguments)


@pytest.mark.medium
class DescribeOsFunctionsReplacedBeforeActivation:
    @pytest.mark.parametrize('name', ['execv', 'execvp', 'spawnv'])
    @pytest.mark.parametrize('mode', [EnforcementMode.STRICT, EnforcementMode.WARN])
    def it_leaves_the_replacement_in_place(
        self,
        mocker: MockerFixture,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        violations: MockType,
        mode: EnforcementMode,
        name: str,
    ) -> None:
        replacement = mocker.patch.object(os, name)
        blocker = activate_blocker(mode)

        getattr(os, name)('tool', ['tool'])
        during = getattr(os, name)
        blocker.deactivate()

        assert (during, getattr(os, name)) == (replacement, replacement)
        violations.assert_not_called()


@pytest.mark.medium
class DescribeOsFunctionsForLargerTests:
    @pytest.mark.parametrize('size', [TestSize.MEDIUM, TestSize.LARGE])
    def it_does_not_install_wrappers(self, size: TestSize) -> None:
        originals = _current_functions(EXEC_FAMILY)
        blocker = SubprocessPatchingBlocker()
        blocker.activate(size, EnforcementMode.STRICT)

        during = _current_functions(EXEC_FAMILY)
        blocker.deactivate()

        assert during == originals

    def it_removes_a_wrapper_left_behind_by_a_small_test(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mocker: MockerFixture,
        exec_primitives: None,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
    ) -> None:
        original = os.execv
        blocker = activate_blocker(EnforcementMode.STRICT)
        with monkeypatch.context() as patch:
            patch.setattr(os, 'execv', mocker.stub())
            blocker.deactivate()

        blocker.activate(TestSize.LARGE, EnforcementMode.STRICT)

        assert os.execv is original


class IndexableDescriptor:
    """A descriptor that is not an int, which the real functions also accept."""

    def __index__(self) -> int:
        """Return the descriptor number."""
        return 987654


class BrokenDescriptor:
    """Claims to be a descriptor, then refuses to give its number."""

    def __index__(self) -> int:
        """Refuse."""
        raise TypeError


@pytest.mark.medium
class DescribeFileDescriptorCalls:
    def it_leaves_a_descriptor_whose_index_is_broken_to_the_real_function(
        self,
        mocker: MockerFixture,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
    ) -> None:
        real = mocker.patch.object(os, 'execve', create=True)
        _register_as_real(mocker, {'execve': real})
        activate_blocker(EnforcementMode.STRICT)
        descriptor = BrokenDescriptor()

        getattr(os, 'execve')(descriptor, ['tool'], {})  # noqa: B009 - os.execve is typed NoReturn

        real.assert_called_once_with(descriptor, ['tool'], {})

    @pytest.mark.parametrize(
        ('name', 'call_args'),
        [
            ('execve', (IndexableDescriptor(), ['tool', '-x'], {})),
            ('execle', (IndexableDescriptor(), 'tool', '-x', {})),
            ('spawnve', (0, IndexableDescriptor(), ['tool', '-x'], {})),
            ('spawnle', (0, IndexableDescriptor(), 'tool', '-x', {})),
        ],
    )
    def it_reports_the_number_of_a_descriptor_given_as_an_index(
        self,
        mocker: MockerFixture,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        name: str,
        call_args: tuple[object, ...],
    ) -> None:
        _register_as_real(mocker, {name: mocker.patch.object(os, name, create=True)})
        activate_blocker(EnforcementMode.STRICT)

        with pytest.raises(SubprocessViolationError) as exc_info:
            getattr(os, name)(*call_args)

        assert (exc_info.value.command, exc_info.value.command_args) == ('987654', ('-x',))

    def it_reports_a_descriptor_when_the_test_mocks_operator_index(
        self,
        mocker: MockerFixture,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
    ) -> None:
        _register_as_real(mocker, {'execve': mocker.patch.object(os, 'execve', create=True)})
        activate_blocker(EnforcementMode.STRICT)
        mocker.patch('operator.index', side_effect=TypeError)

        with pytest.raises(SubprocessViolationError):
            getattr(os, 'execve')(987654, ['tool'], {})  # noqa: B009

    def it_reports_the_real_program_when_the_test_mocks_fsdecode(
        self,
        mocker: MockerFixture,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
    ) -> None:
        _register_as_real(mocker, {'execve': mocker.patch.object(os, 'execve', create=True)})
        activate_blocker(EnforcementMode.STRICT)
        mocker.patch('os.fsdecode', return_value='mocked')

        with pytest.raises(SubprocessViolationError) as exc_info:
            getattr(os, 'execve')('/bin/tool', ['tool', '-x'], {})  # noqa: B009

        assert (exc_info.value.command, exc_info.value.command_args) == ('/bin/tool', ('-x',))

    def it_leaves_an_operand_that_is_neither_a_path_nor_a_descriptor_to_the_function(
        self,
        mocker: MockerFixture,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
    ) -> None:
        execve = mocker.patch.object(os, 'execve', create=True)
        _register_as_real(mocker, {'execve': execve})
        activate_blocker(EnforcementMode.STRICT)

        getattr(os, 'execve')(1.5, ['tool'], {})  # noqa: B009

        execve.assert_called_once_with(1.5, ['tool'], {})

    def it_leaves_an_index_to_a_function_that_cannot_run_descriptors(
        self,
        mocker: MockerFixture,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
    ) -> None:
        execv = mocker.patch.object(os, 'execv', create=True)
        _register_as_real(mocker, {'execv': execv})
        activate_blocker(EnforcementMode.STRICT)
        descriptor = IndexableDescriptor()

        getattr(os, 'execv')(descriptor, ['tool'])  # noqa: B009

        execv.assert_called_once_with(descriptor, ['tool'])

    @pytest.mark.parametrize(
        ('name', 'call_args'),
        [
            ('execve', (987654, ['tool', '-x'], {})),
            ('execle', (987654, 'tool', '-x', {})),
            ('spawnve', (0, 987654, ['tool', '-x'], {})),
            ('spawnle', (0, 987654, 'tool', '-x', {})),
        ],
    )
    def it_reports_a_descriptor_that_the_function_can_run(
        self,
        mocker: MockerFixture,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        name: str,
        call_args: tuple[object, ...],
    ) -> None:
        _register_as_real(mocker, {name: mocker.patch.object(os, name, create=True)})
        activate_blocker(EnforcementMode.STRICT)

        with pytest.raises(SubprocessViolationError) as exc_info:
            getattr(os, name)(*call_args)

        assert (exc_info.value.method, exc_info.value.command, exc_info.value.command_args) == (
            f'os.{name}',
            '987654',
            ('-x',),
        )

    @pytest.mark.parametrize(
        ('name', 'call_args'),
        [
            ('execv', (987654, ['tool'])),
            ('execl', (987654, 'tool')),
            ('spawnv', (0, 987654, ['tool'])),
            ('spawnvp', (0, 987654, ['tool'])),
        ],
    )
    def it_leaves_a_descriptor_that_the_function_cannot_run(
        self,
        mocker: MockerFixture,
        activate_blocker: Callable[[EnforcementMode], SubprocessPatchingBlocker],
        violations: MockType,
        name: str,
        call_args: tuple[object, ...],
    ) -> None:
        original = mocker.patch.object(os, name, create=True)
        _register_as_real(mocker, {name: original})
        activate_blocker(EnforcementMode.STRICT)

        getattr(os, name)(*call_args)

        original.assert_called_once_with(*call_args)
        violations.assert_not_called()


DESCRIPTOR_TEST_FILE = """
import os
import sys

import pytest

PYTHON_FD = os.open(sys.executable, os.O_RDONLY)
os.set_inheritable(PYTHON_FD, True)


@pytest.mark.small
def it_replaces_the_process():
    os.execle(PYTHON_FD, sys.executable, '-c', 'pass', dict(os.environ))


@pytest.mark.small
def it_runs_afterwards():
    assert True
"""


@pytest.mark.medium
class DescribeFileDescriptorEnforcementEndToEnd:
    @pytest.mark.skipif(os.execve not in os.supports_fd, reason='os.execve does not accept a file descriptor')
    def it_fails_an_exec_of_a_descriptor_and_keeps_running(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(test_descriptor=DESCRIPTOR_TEST_FILE)
        pytester.makeini('[pytest]\npython_functions = it_*\n')

        result = pytester.runpytest_subprocess(
            '--test-categories-enforcement=strict',
            '--test-categories-distribution-enforcement=off',
        )

        result.assert_outcomes(failed=1, passed=1)
        result.stdout.fnmatch_lines(['*Attempted os.execle: *'])
