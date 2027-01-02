"""A test's own patch of a guarded function must not leave the plugin's wrapper behind (#255).

The plugin patches around the call phase, but monkeypatch and mocker undo during
teardown, putting back the wrapper they saved as the original.

Every run is a separate process, and the checks run in unsized tests, where no
blocker is active. A later activation would otherwise repair the leftover and
hide the bug.

"""

from __future__ import annotations

import pytest

TARGETS_CONFTEST = """
from __future__ import annotations

import asyncio
import builtins
import concurrent.futures
import os
import pathlib
import shutil
import socket
import sqlite3
import subprocess
import threading
import time
from multiprocessing.process import BaseProcess

HOLDERS = [
    (builtins, ['open']),
    (pathlib.Path, ['read_text', 'write_text', 'read_bytes', 'write_bytes', 'open']),
    (pathlib.Path, ['unlink', 'mkdir', 'rmdir', 'rename', 'replace']),
    (os, ['remove', 'unlink', 'mkdir', 'makedirs', 'rmdir', 'rename', 'replace', 'system', 'popen']),
    (os, [name for name in dir(os) if name.startswith(('exec', 'spawn'))]),
    (shutil, ['copy', 'copy2', 'copytree', 'move', 'rmtree']),
    (subprocess, ['Popen', 'run', 'call', 'check_call', 'check_output']),
    (BaseProcess, ['start']),
    (socket, ['socket', 'gethostbyname', 'gethostbyname_ex', 'getaddrinfo', 'gethostbyaddr', 'getnameinfo']),
    (time, ['sleep']),
    (asyncio, ['sleep']),
    (sqlite3, ['connect']),
    (threading, ['Thread']),
    (concurrent.futures.ThreadPoolExecutor, ['__init__']),
    (concurrent.futures, ['ProcessPoolExecutor']),
]
ALL = {f'{holder.__name__}.{name}': (holder, name) for holder, names in HOLDERS for name in names}
ONE_PER_ADAPTER = [
    'Path.mkdir',
    'subprocess.Popen',
    'socket.socket',
    'asyncio.sleep',
    'sqlite3.connect',
    'ThreadPoolExecutor.__init__',
]
REAL = {label: getattr(holder, name) for label, (holder, name) in ALL.items()}


def replacement(*args, **kwargs):
    return None


def patch_with(patch, labels):
    for label in labels:
        patch(*ALL[label], replacement)


def not_real(labels):
    return [label for label in labels if getattr(*ALL[label]) is not REAL[label]]
"""


PATCHERS = {'monkeypatch': 'monkeypatch.setattr', 'mocker': 'mocker.patch.object'}


def _run_patching_test(pytester: pytest.Pytester, size: str, fixture: str, labels: str, mode: str) -> pytest.RunResult:
    pytester.makeconftest(TARGETS_CONFTEST)
    pytester.makepyfile(
        test_leak=f"""
        import pytest
        from conftest import ALL, ONE_PER_ADAPTER, not_real, patch_with

        @pytest.mark.{size}
        def test_patches({fixture}):
            patch_with({PATCHERS[fixture]}, {labels})

        def test_finds_the_real_functions():
            assert not_real({labels}) == []
        """
    )
    return pytester.runpytest_subprocess(f'--test-categories-enforcement={mode}')


@pytest.mark.medium
class DescribeRestoringAfterATestsOwnPatch:
    def it_restores_every_function_a_small_test_patched(self, pytester: pytest.Pytester) -> None:
        result = _run_patching_test(pytester, 'small', 'monkeypatch', 'ALL', 'strict')

        result.assert_outcomes(passed=2)

    @pytest.mark.parametrize(
        ('fixture', 'mode'),
        [
            pytest.param('monkeypatch', 'warn', id='monkeypatch-warn'),
            pytest.param('mocker', 'strict', id='mocker-strict'),
        ],
    )
    def it_restores_what_each_adapter_patched(self, pytester: pytest.Pytester, fixture: str, mode: str) -> None:
        result = _run_patching_test(pytester, 'small', fixture, 'ONE_PER_ADAPTER', mode)

        result.assert_outcomes(passed=2)

    def it_restores_what_a_medium_test_patched(self, pytester: pytest.Pytester) -> None:
        result = _run_patching_test(
            pytester,
            'medium',
            'monkeypatch',
            "['socket.socket', 'sqlite3.connect']",
            'strict',
        )

        result.assert_outcomes(passed=2)


SCOPED_CONFTEST = """
import pathlib
import shutil

REAL_MKDIR = pathlib.Path.mkdir
REAL_RMTREE = shutil.rmtree


def mock_mkdir(*args, **kwargs):
    return None


def pytest_sessionfinish(session):
    print('SESSION_END_MKDIR_IS_MOCK', pathlib.Path.mkdir is mock_mkdir)
    print('SESSION_END_MKDIR_IS_REAL', pathlib.Path.mkdir is REAL_MKDIR)
"""


@pytest.mark.medium
class DescribeScopedPatches:
    @pytest.mark.parametrize('last_marker', ['', '@pytest.mark.large'], ids=['unsized', 'large'])
    def it_restores_after_a_module_patch_ends_in_an_unrestricted_test(
        self, pytester: pytest.Pytester, last_marker: str
    ) -> None:
        pytester.makeconftest(SCOPED_CONFTEST)
        pytester.makepyfile(
            test_a=f"""
            import pytest
            import shutil

            @pytest.mark.small
            def test_patches(module_mocker):
                module_mocker.patch.object(shutil, 'rmtree')

            {last_marker}
            def test_ends_the_module():
                pass
            """,
            test_b="""
            import shutil
            from conftest import REAL_RMTREE

            def test_finds_the_real_function():
                assert shutil.rmtree is REAL_RMTREE
            """,
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict', '-p', 'no:randomly')

        result.assert_outcomes(passed=3)

    def it_keeps_a_session_mock_until_the_session_ends(self, pytester: pytest.Pytester) -> None:
        pytester.makeconftest(SCOPED_CONFTEST)
        pytester.makepyfile(
            test_mock="""
            import pathlib
            import pytest
            from conftest import mock_mkdir

            @pytest.mark.small
            def test_patches(session_mocker):
                session_mocker.patch.object(pathlib.Path, 'mkdir', mock_mkdir)

            def test_still_sees_the_mock():
                assert pathlib.Path.mkdir is mock_mkdir

            @pytest.mark.small
            def test_small_still_sees_a_mock_underneath():
                pathlib.Path('never-created').mkdir

            def test_still_sees_the_mock_after_a_small_test():
                assert pathlib.Path.mkdir is mock_mkdir
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict', '-p', 'no:randomly', '-s')

        result.assert_outcomes(passed=4)
        result.stdout.fnmatch_lines(['*SESSION_END_MKDIR_IS_MOCK False*', '*SESSION_END_MKDIR_IS_REAL True*'])

    def it_keeps_a_session_mock_of_a_module_function_made_in_a_test_body(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(
            test_mock="""
            import shutil
            import pytest

            def mock_rmtree(path):
                pass

            @pytest.mark.small
            def test_patches(session_mocker):
                session_mocker.patch.object(shutil, 'rmtree', mock_rmtree)

            def test_still_sees_the_mock():
                assert shutil.rmtree is mock_rmtree
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict', '-p', 'no:randomly')

        result.assert_outcomes(passed=2)

    def it_keeps_a_users_mock_made_during_a_small_test(self, pytester: pytest.Pytester) -> None:
        pytester.makeconftest(SCOPED_CONFTEST)
        pytester.makepyfile(
            test_mock="""
            import pathlib
            import pytest
            from conftest import mock_mkdir

            @pytest.fixture(scope='session')
            def session_patch():
                with pytest.MonkeyPatch.context() as patch:
                    yield patch

            @pytest.mark.small
            def test_patches(session_patch):
                session_patch.setattr(pathlib.Path, 'mkdir', mock_mkdir)

            def test_still_sees_the_mock():
                assert pathlib.Path.mkdir is mock_mkdir
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict', '-p', 'no:randomly')

        result.assert_outcomes(passed=2)

    def it_lets_pytest_write_its_cache_after_a_small_test_patched_mkdir(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(
            test_mock="""
            import pathlib
            import pytest

            @pytest.mark.small
            def test_patches(monkeypatch):
                monkeypatch.setattr(pathlib.Path, 'mkdir', lambda *args, **kwargs: None)
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict')

        assert result.ret == 0
        result.stderr.no_fnmatch_line('*FilesystemAccessViolationError*')


KEPT_REFERENCES_TEST = """
import pathlib
import shutil
import subprocess
import sys
import time
import pytest

KEPT = {}


@pytest.fixture
def cleanup(tmp_path):
    target = tmp_path / 'made-in-teardown'
    yield
    pathlib.Path.mkdir(target)
    shutil.rmtree(target)
    subprocess.run([sys.executable, '-c', ''], check=True)
    time.sleep(0)


@pytest.mark.small
def test_keeps_references(cleanup, monkeypatch):
    KEPT['mkdir'] = pathlib.Path.mkdir
    KEPT['sleep'] = time.sleep
    monkeypatch.setattr(pathlib.Path, 'mkdir', lambda *args, **kwargs: None)
    monkeypatch.setattr(shutil, 'rmtree', lambda *args, **kwargs: None)
    monkeypatch.setattr(subprocess, 'run', lambda *args, **kwargs: None)
    monkeypatch.setattr(time, 'sleep', lambda *args: None)


def test_uses_the_references(tmp_path):
    KEPT['mkdir'](tmp_path / 'made-later')
    KEPT['sleep'](0)

    assert (tmp_path / 'made-later').is_dir()
"""


@pytest.mark.medium
class DescribeAWrapperReachedAfterItsTest:
    def it_records_no_violation_in_teardown_or_through_a_kept_reference(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(test_kept=KEPT_REFERENCES_TEST)

        result = pytester.runpytest_subprocess('--test-categories-enforcement=warn', '-p', 'no:randomly')

        result.assert_outcomes(passed=2)
        result.stdout.no_fnmatch_line('*Hermeticity Violation*')
        result.stdout.no_fnmatch_line('*[TC00*')


@pytest.mark.medium
class DescribeAnAlreadyMockedAsyncioSleep:
    @pytest.mark.parametrize(
        ('mock', 'check'),
        [
            pytest.param(
                'monkeypatch.setattr(asyncio, "sleep", one_argument_sleep)',
                'assert delays == [1]',
                id='one-argument-fake',
            ),
            pytest.param('mocker.patch("asyncio.sleep")', 'no_sleep.assert_awaited_once_with(1)', id='async-mock'),
        ],
    )
    def it_is_called_the_way_the_code_called_it(self, pytester: pytest.Pytester, mock: str, check: str) -> None:
        pytester.makepyfile(
            test_case=f"""
            import asyncio
            import pytest

            delays = []

            async def one_argument_sleep(delay):
                delays.append(delay)

            @pytest.fixture
            def no_sleep(monkeypatch, mocker):
                return {mock}

            @pytest.mark.small
            def test_backoff(no_sleep):
                asyncio.run(asyncio.sleep(1))
                {check}
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=warn')

        result.assert_outcomes(passed=1)


@pytest.mark.medium
class DescribeShortLivedHolders:
    def it_releases_each_tests_fake_filesystem(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(
            test_case="""
            import gc
            import pytest

            @pytest.mark.small
            @pytest.mark.parametrize('number', range(5))
            def test_uses_a_fake_filesystem(fs, number):
                pass

            def test_counts_the_survivors():
                from pyfakefs.fake_filesystem import FakeFilesystem
                gc.collect()
                assert sum(type(thing) is FakeFilesystem for thing in gc.get_objects()) <= 1
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict', '-p', 'no:randomly')

        result.assert_outcomes(passed=6)


@pytest.mark.medium
class DescribeAStubThatAnswersEveryAttribute:
    def it_is_not_mistaken_for_a_wrapper(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(
            test_case="""
            import time
            import pytest

            class Stub:
                def __getattr__(self, name):
                    return lambda *args, **kwargs: None

                def __call__(self, *args):
                    return None

            @pytest.fixture(scope='module')
            def stub():
                with pytest.MonkeyPatch.context() as patch:
                    patch.setattr(time, 'sleep', Stub())
                    yield

            @pytest.mark.small
            def test_first():
                pass

            def test_second(stub):
                pass

            @pytest.mark.small
            def test_third(stub):
                pass
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict', '-p', 'no:randomly')

        result.assert_outcomes(passed=3)


@pytest.mark.medium
class DescribeADeletedGuardedFunction:
    @pytest.mark.parametrize(
        ('module', 'holder', 'name'),
        [
            ('time', 'time', 'sleep'),
            ('subprocess', 'subprocess', 'run'),
            ('socket', 'socket', 'getaddrinfo'),
            ('threading', 'threading', 'Thread'),
            ('os', 'os', 'execv'),
            ('multiprocessing.process', 'multiprocessing.process.BaseProcess', 'start'),
        ],
    )
    def it_does_not_stop_the_next_small_test(
        self, pytester: pytest.Pytester, module: str, holder: str, name: str
    ) -> None:
        pytester.makepyfile(
            test_case=f"""
            import {module}
            import pytest

            @pytest.fixture(scope='module')
            def patch():
                with pytest.MonkeyPatch.context() as patch:
                    yield patch

            @pytest.mark.small
            def test_deletes(patch):
                patch.delattr({holder}, '{name}')

            @pytest.mark.small
            def test_next():
                pass
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict', '-p', 'no:randomly')

        result.assert_outcomes(passed=2)


@pytest.mark.medium
class DescribeAParametrizedPatchUndoneInSetup:
    def it_is_restored_before_the_next_body(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(
            test_case="""
            import shutil
            import pytest

            REAL_RMTREE = shutil.rmtree

            @pytest.fixture(scope='module')
            def parametrized_patch(request):
                with pytest.MonkeyPatch.context() as patch:
                    yield patch

            @pytest.mark.small
            @pytest.mark.parametrize('parametrized_patch', [1], indirect=True)
            def test_patches(parametrized_patch):
                parametrized_patch.setattr(shutil, 'rmtree', shutil.rmtree)

            @pytest.mark.parametrize('parametrized_patch', [2], indirect=True)
            def test_next(parametrized_patch):
                assert shutil.rmtree is REAL_RMTREE
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict', '-p', 'no:randomly')

        result.assert_outcomes(passed=2)


@pytest.mark.medium
class DescribeAnAutospeccedAsyncioSleep:
    @pytest.mark.parametrize(
        'body',
        [
            pytest.param(
                'pytest.raises(StopIteration, asyncio.sleep(1).send, None); sleep.assert_awaited_once_with(delay=1)',
                id='positional-call-matched-by-keyword',
            ),
            pytest.param(
                'pytest.raises(TypeError, lambda: asyncio.sleep(1, 2, 3, 4).send(None))', id='wrong-call-rejected'
            ),
        ],
    )
    # The coroutines are driven by hand: on Windows, starting an event loop connects
    # over localhost, which a strict small test blocks
    def it_has_the_signature_of_the_real_function(self, pytester: pytest.Pytester, body: str) -> None:
        pytester.makepyfile(
            test_case=f"""
            import asyncio
            import pytest

            @pytest.mark.small
            def test_backoff(mocker):
                sleep = mocker.patch('asyncio.sleep', autospec=True)
                {body}
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict')

        result.assert_outcomes(passed=1)


@pytest.mark.medium
class DescribeADeletedOpen:
    def it_leaves_the_other_file_functions_guarded(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(
            test_case="""
            import builtins
            import pathlib
            import pytest

            @pytest.fixture(scope='module')
            def patch():
                with pytest.MonkeyPatch.context() as patch:
                    yield patch

            @pytest.mark.small
            def test_deletes(patch):
                patch.delattr(builtins, 'open')

            @pytest.mark.small
            def test_next():
                pathlib.Path('/etc/hosts').read_text()
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict', '-p', 'no:randomly')

        result.assert_outcomes(passed=1, failed=1)
        result.stdout.fnmatch_lines(['*FilesystemAccessViolationError*'])


@pytest.mark.medium
class DescribeAStandInThatFailsOnAttributeLookup:
    @pytest.mark.parametrize('hook', ['__getattr__', '__getattribute__'])
    def it_does_not_end_the_session(self, pytester: pytest.Pytester, hook: str) -> None:
        pytester.makepyfile(
            test_case=f"""
            import time
            import pytest

            class Unbound:
                def {hook}(self, name):
                    raise RuntimeError('unbound proxy')

                def __call__(self, *args):
                    pass

            @pytest.fixture(scope='module')
            def stand_in():
                with pytest.MonkeyPatch.context() as patch:
                    patch.setattr(time, 'sleep', Unbound())
                    yield

            @pytest.mark.small
            def test_first():
                pass

            def test_unsized(stand_in):
                pass

            def test_after():
                pass
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict', '-p', 'no:randomly')

        result.assert_outcomes(passed=3)


@pytest.mark.medium
class DescribeALibraryStandIn:
    def it_survives_a_library_stand_in_that_rejects_unknown_attributes(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(
            test_case="""
            import sys
            import pytest

            class StrictLibrary:
                __slots__ = ('__spec__', 'connect')

                def __init__(self):
                    self.__spec__ = None
                    self.connect = lambda *args: 'connection'

                def __getattr__(self, name):
                    raise AssertionError(f'unexpected use of psycopg2.{name}')

            @pytest.fixture
            def psycopg2(monkeypatch):
                monkeypatch.setitem(sys.modules, 'psycopg2', StrictLibrary())

            @pytest.mark.small
            def test_with_stand_in(psycopg2):
                pass

            @pytest.mark.small
            def test_unrelated_small():
                pass

            @pytest.mark.medium
            def test_unrelated_medium():
                pass
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict', '-p', 'no:randomly')

        result.assert_outcomes(passed=3)

    def it_does_not_end_the_session_for_a_library_stand_in_that_is_no_longer_bound(
        self, pytester: pytest.Pytester
    ) -> None:
        pytester.makepyfile(
            test_case="""
            import sys
            import types
            import pytest

            class ContextBoundLibrary:
                current = None

                def __getattribute__(self, name):
                    if ContextBoundLibrary.current is None:
                        raise RuntimeError('working outside of a connection context')
                    return getattr(ContextBoundLibrary.current, name)

                def __setattr__(self, name, value):
                    setattr(ContextBoundLibrary.current, name, value)

            # In a list, as pytest inspects the attributes of a test module
            libraries = [ContextBoundLibrary()]

            @pytest.fixture
            def psycopg2(monkeypatch):
                module = types.ModuleType('psycopg2')
                module.connect = lambda *args: 'connection'
                monkeypatch.setattr(ContextBoundLibrary, 'current', module)
                monkeypatch.setitem(sys.modules, 'psycopg2', libraries[0])

            @pytest.mark.small
            def test_with_stand_in(psycopg2):
                pass

            def test_unrelated():
                pass
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict', '-p', 'no:randomly')

        result.assert_outcomes(passed=2)

    @pytest.mark.parametrize('target', ['socket.socket', 'subprocess.Popen'])
    def it_runs_a_small_test_with_a_class_stand_in_that_rejects_new_attributes(
        self, pytester: pytest.Pytester, target: str
    ) -> None:
        pytester.makepyfile(
            test_case=f"""
            import socket
            import subprocess
            import pytest

            class Frozen(type):
                def __setattr__(cls, name, value):
                    raise AttributeError('read-only class')

            class Replacement(metaclass=Frozen):
                pass

            @pytest.fixture
            def stand_in(monkeypatch):
                monkeypatch.setattr({target!r}, Replacement)

            @pytest.mark.small
            def test_with_stand_in(stand_in):
                pass
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict', '-p', 'no:randomly')

        result.assert_outcomes(passed=1)

    def it_runs_a_small_test_with_a_stand_in_that_cannot_be_weakly_referenced(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(
            test_case="""
            import socket
            import pytest

            class Replacement:
                __slots__ = ('__dict__',)

                def __init__(self, *args):
                    pass

            @pytest.fixture
            def stand_in(monkeypatch):
                monkeypatch.setattr(socket, 'socket', Replacement())

            @pytest.mark.small
            def test_with_stand_in(stand_in):
                pass
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict', '-p', 'no:randomly')

        result.assert_outcomes(passed=1)

    def it_restores_a_library_that_is_a_forwarding_proxy(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(
            test_case="""
            import sys
            import types
            import pytest

            def connect():
                return 'connection'

            class LazyLibrary:
                def __init__(self, module):
                    object.__setattr__(self, '_module', module)
                def __getattr__(self, name):
                    return getattr(self._module, name)
                def __setattr__(self, name, value):
                    setattr(self._module, name, value)

            library = types.ModuleType('psycopg2')
            library.connect = connect
            sys.modules['psycopg2'] = LazyLibrary(library)

            @pytest.mark.small
            def test_small():
                pass

            def test_finds_the_original():
                assert library.connect is connect
            """
        )

        result = pytester.runpytest_subprocess('--test-categories-enforcement=off', '-p', 'no:randomly')
        result.assert_outcomes(passed=2)

        result = pytester.runpytest_subprocess('--test-categories-enforcement=strict', '-p', 'no:randomly')
        result.assert_outcomes(passed=2)
