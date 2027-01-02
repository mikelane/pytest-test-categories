"""A wrapper whose blocker is inactive calls the real function silently (#255).

Code run during teardown, or holding a reference taken during a test, can still
reach a wrapper after its blocker has deactivated.

Blockers are shared and reused, so a wrapper kept from one test finds its blocker
active again during the next, and enforces that test's rules.

"""

from __future__ import annotations

import asyncio
import builtins
import os
import pathlib
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import types
from typing import (
    TYPE_CHECKING,
    Any,
)

import pytest

from pytest_test_categories.adapters.database import DatabasePatchingBlocker
from pytest_test_categories.adapters.filesystem import FilesystemPatchingBlocker
from pytest_test_categories.adapters.network import SocketPatchingNetworkBlocker
from pytest_test_categories.adapters.patching import restore_leftovers
from pytest_test_categories.adapters.process import SubprocessPatchingBlocker
from pytest_test_categories.adapters.sleep import SleepPatchingBlocker
from pytest_test_categories.exceptions import SleepViolationError
from pytest_test_categories.ports.network import EnforcementMode
from pytest_test_categories.types import TestSize

if TYPE_CHECKING:
    from collections.abc import (
        Callable,
        Iterator,
    )
    from pathlib import Path

    from pytest_mock import (
        MockerFixture,
        MockType,
    )

NOOP_COMMAND = [sys.executable, '-c', '']
DISCARD_PORT = ('127.0.0.1', 9)


def _activate(blocker: Any) -> None:  # noqa: ANN401
    # Only the filesystem blocker also takes the paths it allows
    extras: dict[type, tuple[frozenset[Path], ...]] = {FilesystemPatchingBlocker: (frozenset(),)}
    extra = extras.get(type(blocker), ())
    blocker.activate(TestSize.SMALL, EnforcementMode.STRICT, *extra)


@pytest.fixture
def violations(mocker: MockerFixture) -> MockType:
    return mocker.stub(name='violations')


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / 'source'
    path.write_text('content')
    (tmp_path / 'tree').mkdir()
    return path


def _connect(socket_class: type, method: str) -> tuple[object, object]:
    with socket_class(socket.AF_INET, socket.SOCK_DGRAM) as client:
        return getattr(client, method)(DISCARD_PORT), client.getpeername()


def _read(opener: Callable[[], Any]) -> str:
    with opener() as handle:
        content: str = handle.read()
    return content


def _select_one(connect: Callable[[str], Any]) -> object:
    connection = connect(':memory:')
    result = connection.execute('select 1').fetchone()
    connection.close()
    return result


CASES = [
    pytest.param(
        FilesystemPatchingBlocker, lambda: builtins.open, lambda f, s: _read(lambda: f(s)), 'content', id='open'
    ),
    pytest.param(
        FilesystemPatchingBlocker, lambda: pathlib.Path.read_text, lambda f, s: f(s), 'content', id='Path.read_text'
    ),
    pytest.param(
        FilesystemPatchingBlocker,
        lambda: pathlib.Path.open,
        lambda f, s: _read(lambda: f(s)),
        'content',
        id='Path.open',
    ),
    pytest.param(
        FilesystemPatchingBlocker,
        lambda: os.makedirs,
        lambda f, s: (f(s.parent / 'made'), (s.parent / 'made').is_dir()),
        (None, True),
        id='makedirs',
    ),
    pytest.param(
        FilesystemPatchingBlocker,
        lambda: os.rename,
        lambda f, s: (f(s, s.parent / 'renamed'), (s.parent / 'renamed').read_text()),
        (None, 'content'),
        id='os.rename',
    ),
    pytest.param(
        FilesystemPatchingBlocker,
        lambda: shutil.copy,
        lambda f, s: pathlib.Path(f(s, s.parent / 'copy')).read_text(),
        'content',
        id='copy',
    ),
    pytest.param(
        FilesystemPatchingBlocker,
        lambda: shutil.rmtree,
        lambda f, s: (f(s.parent / 'tree'), (s.parent / 'tree').exists()),
        (None, False),
        id='rmtree',
    ),
    pytest.param(
        SubprocessPatchingBlocker, lambda: subprocess.Popen, lambda f, _: f(NOOP_COMMAND).wait(), 0, id='Popen'
    ),
    pytest.param(
        SubprocessPatchingBlocker, lambda: subprocess.run, lambda f, _: f(args=NOOP_COMMAND).returncode, 0, id='run'
    ),
    pytest.param(SubprocessPatchingBlocker, lambda: subprocess.call, lambda f, _: f(NOOP_COMMAND), 0, id='call'),
    pytest.param(
        SubprocessPatchingBlocker, lambda: subprocess.check_call, lambda f, _: f(NOOP_COMMAND), 0, id='check_call'
    ),
    pytest.param(
        SubprocessPatchingBlocker,
        lambda: subprocess.check_output,
        lambda f, _: f([sys.executable, '-c', 'print("out")']).strip(),
        b'out',
        id='check_output',
    ),
    pytest.param(SubprocessPatchingBlocker, lambda: os.system, lambda f, _: f('exit 0'), 0, id='system'),
    pytest.param(
        SubprocessPatchingBlocker, lambda: os.popen, lambda f, _: _read(lambda: f('echo out')), 'out\n', id='popen'
    ),
    pytest.param(
        SocketPatchingNetworkBlocker,
        lambda: socket.socket,
        lambda f, _: _connect(f, 'connect'),
        (None, DISCARD_PORT),
        id='connect',
    ),
    pytest.param(
        SocketPatchingNetworkBlocker,
        lambda: socket.socket,
        lambda f, _: _connect(f, 'connect_ex'),
        (0, DISCARD_PORT),
        id='connect_ex',
    ),
    pytest.param(
        SleepPatchingBlocker, lambda: asyncio.sleep, lambda f, _: asyncio.run(f(0, 'done')), 'done', id='asyncio'
    ),
    pytest.param(DatabasePatchingBlocker, lambda: sqlite3.connect, lambda f, _: _select_one(f), (1,), id='sqlite3'),
]


@pytest.mark.medium
class DescribeAKeptWrapper:
    @pytest.mark.parametrize(('blocker_class', 'take', 'use', 'expected'), CASES)
    def it_calls_the_real_function_silently_once_its_blocker_is_inactive(  # noqa: PLR0913 - one per parameter
        self,
        blocker_class: type,
        take: Callable[[], Any],
        use: Callable[[Any, Path], object],
        expected: object,
        violations: MockType,
        source: Path,
    ) -> None:
        blocker = blocker_class(violation_callback=violations)
        _activate(blocker)
        kept = take()
        blocker.deactivate()

        result = use(kept, source)

        assert result == expected
        violations.assert_not_called()

    def it_calls_what_time_sleep_was_once_its_blocker_is_inactive(
        self,
        mocker: MockerFixture,
        violations: MockType,
    ) -> None:
        sleep = mocker.patch('time.sleep')
        blocker = SleepPatchingBlocker(violation_callback=violations)
        _activate(blocker)
        kept = time.sleep
        blocker.deactivate()

        kept(0)

        sleep.assert_called_once_with(0)
        violations.assert_not_called()


class _Client:
    def __init__(self, *args: object, **kwargs: object) -> None:
        pass


def _connect_stub(*args: object, **kwargs: object) -> None:  # noqa: ARG001
    return None


def _stub_module(name: str, members: dict[str, object]) -> types.ModuleType:
    module = types.ModuleType(name)
    vars(module).update(members)
    return module


@pytest.fixture
def stub_libraries(mocker: MockerFixture) -> None:
    libraries: dict[str, dict[str, object]] = {
        'psycopg2': {'connect': _connect_stub},
        'psycopg': {'connect': _connect_stub},
        'pymysql': {'connect': _connect_stub},
        'pymongo': {'MongoClient': _Client},
        'redis': {'Redis': _Client, 'StrictRedis': _Client},
        'sqlalchemy': {'create_engine': _connect_stub},
    }
    mocker.patch.dict(sys.modules, {name: _stub_module(name, members) for name, members in libraries.items()})


@pytest.mark.medium
class DescribeAKeptDatabaseLibraryWrapper:
    @pytest.mark.usefixtures('stub_libraries')
    @pytest.mark.parametrize(
        ('library', 'name'),
        [
            ('psycopg2', 'connect'),
            ('psycopg', 'connect'),
            ('pymysql', 'connect'),
            ('pymongo', 'MongoClient'),
            ('redis', 'Redis'),
            ('redis', 'StrictRedis'),
            ('sqlalchemy', 'create_engine'),
        ],
    )
    def it_is_silent_once_its_blocker_is_inactive(
        self,
        library: str,
        name: str,
        violations: MockType,
    ) -> None:
        blocker = DatabasePatchingBlocker(violation_callback=violations)
        _activate(blocker)
        kept = getattr(sys.modules[library], name)
        blocker.deactivate()

        kept('host')

        violations.assert_not_called()


@pytest.fixture
def sleep_blocker() -> Iterator[SleepPatchingBlocker]:
    blocker = SleepPatchingBlocker()
    yield blocker
    blocker.reset()


# Requesting the outer blocker first is what gets this one reset first
@pytest.fixture
def inner_sleep_blocker(sleep_blocker: SleepPatchingBlocker) -> Iterator[SleepPatchingBlocker]:  # noqa: ARG001
    blocker = SleepPatchingBlocker()
    yield blocker
    blocker.reset()


@pytest.mark.small
class DescribeAReusedBlocker:
    def it_enforces_the_current_rules_on_a_wrapper_kept_from_an_earlier_activation(
        self, sleep_blocker: SleepPatchingBlocker
    ) -> None:
        _activate(sleep_blocker)
        kept = time.sleep
        sleep_blocker.deactivate()
        _activate(sleep_blocker)

        with pytest.raises(SleepViolationError):
            kept(0)


@pytest.mark.small
class DescribeNestedBlockers:
    def it_leaves_an_active_outer_owner_enforcing_after_an_inner_one_is_swept(
        self, sleep_blocker: SleepPatchingBlocker, inner_sleep_blocker: SleepPatchingBlocker
    ) -> None:
        _activate(sleep_blocker)
        _activate(inner_sleep_blocker)
        inner_sleep_blocker.deactivate()

        restore_leftovers()

        with pytest.raises(SleepViolationError):
            time.sleep(0)
