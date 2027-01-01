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
    from collections.abc import Callable
    from pathlib import Path

    from pytest_mock import MockerFixture

NOOP_COMMAND = [sys.executable, '-c', '']
DISCARD_PORT = ('127.0.0.1', 9)


def _activate(blocker: Any) -> None:  # noqa: ANN401
    extra: tuple[frozenset[Path], ...] = (frozenset(),) if isinstance(blocker, FilesystemPatchingBlocker) else ()
    blocker.activate(TestSize.SMALL, EnforcementMode.STRICT, *extra)


@pytest.fixture
def violations(mocker: MockerFixture) -> Any:  # noqa: ANN401
    return mocker.Mock(spec=print)


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / 'source'
    path.write_text('content')
    (tmp_path / 'tree').mkdir()
    return path


def _connect(socket_class: type, method: str) -> None:
    with socket_class(socket.AF_INET, socket.SOCK_DGRAM) as client:
        getattr(client, method)(DISCARD_PORT)


CASES = [
    pytest.param(FilesystemPatchingBlocker, lambda: builtins.open, lambda f, s: f(s).close(), id='open'),
    pytest.param(FilesystemPatchingBlocker, lambda: pathlib.Path.read_text, lambda f, s: f(s), id='Path.read_text'),
    pytest.param(FilesystemPatchingBlocker, lambda: pathlib.Path.open, lambda f, s: f(s).close(), id='Path.open'),
    pytest.param(FilesystemPatchingBlocker, lambda: os.makedirs, lambda f, s: f(s.parent / 'made'), id='makedirs'),
    pytest.param(FilesystemPatchingBlocker, lambda: os.rename, lambda f, s: f(s, s.parent / 'renamed'), id='os.rename'),
    pytest.param(FilesystemPatchingBlocker, lambda: shutil.copy, lambda f, s: f(s, s.parent / 'copy'), id='copy'),
    pytest.param(FilesystemPatchingBlocker, lambda: shutil.rmtree, lambda f, s: f(s.parent / 'tree'), id='rmtree'),
    pytest.param(SubprocessPatchingBlocker, lambda: subprocess.Popen, lambda f, _: f(NOOP_COMMAND).wait(), id='Popen'),
    pytest.param(SubprocessPatchingBlocker, lambda: subprocess.run, lambda f, _: f(args=NOOP_COMMAND), id='run'),
    pytest.param(SubprocessPatchingBlocker, lambda: subprocess.call, lambda f, _: f(NOOP_COMMAND), id='call'),
    pytest.param(
        SubprocessPatchingBlocker, lambda: subprocess.check_call, lambda f, _: f(NOOP_COMMAND), id='check_call'
    ),
    pytest.param(
        SubprocessPatchingBlocker, lambda: subprocess.check_output, lambda f, _: f(NOOP_COMMAND), id='check_output'
    ),
    pytest.param(SubprocessPatchingBlocker, lambda: os.system, lambda f, _: f('exit 0'), id='system'),
    pytest.param(SubprocessPatchingBlocker, lambda: os.popen, lambda f, _: f('exit 0').close(), id='popen'),
    pytest.param(
        SocketPatchingNetworkBlocker, lambda: socket.socket, lambda f, _: _connect(f, 'connect'), id='connect'
    ),
    pytest.param(
        SocketPatchingNetworkBlocker, lambda: socket.socket, lambda f, _: _connect(f, 'connect_ex'), id='connect_ex'
    ),
    pytest.param(SleepPatchingBlocker, lambda: time.sleep, lambda f, _: f(0), id='time.sleep'),
    pytest.param(SleepPatchingBlocker, lambda: asyncio.sleep, lambda f, _: asyncio.run(f(0, 'done')), id='asyncio'),
    pytest.param(DatabasePatchingBlocker, lambda: sqlite3.connect, lambda f, _: f(':memory:').close(), id='sqlite3'),
]


@pytest.mark.medium
class DescribeAKeptWrapper:
    @pytest.mark.parametrize(('blocker_class', 'take', 'use'), CASES)
    def it_calls_the_real_function_silently_once_its_blocker_is_inactive(
        self,
        blocker_class: type,
        take: Callable[[], Any],
        use: Callable[[Any, Path], object],
        violations: Any,  # noqa: ANN401
        source: Path,
    ) -> None:
        blocker = blocker_class(violation_callback=violations)
        _activate(blocker)
        kept = take()
        blocker.deactivate()

        use(kept, source)

        violations.assert_not_called()


class _Client:
    def __init__(self, *args: object, **kwargs: object) -> None:
        pass


def _connect_stub(*args: object, **kwargs: object) -> None:  # noqa: ARG001
    return None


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
    modules = {name: types.ModuleType(name) for name in libraries}
    for name, module in modules.items():
        vars(module).update(libraries[name])
    mocker.patch.dict(sys.modules, modules)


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
        violations: Any,  # noqa: ANN401
    ) -> None:
        blocker = DatabasePatchingBlocker(violation_callback=violations)
        _activate(blocker)
        kept = getattr(sys.modules[library], name)
        blocker.deactivate()

        kept('host')

        violations.assert_not_called()


@pytest.mark.small
class DescribeAReusedBlocker:
    def it_enforces_the_current_rules_on_a_wrapper_kept_from_an_earlier_activation(self) -> None:
        blocker = SleepPatchingBlocker()
        _activate(blocker)
        kept = time.sleep
        blocker.deactivate()
        _activate(blocker)

        with pytest.raises(SleepViolationError):
            kept(0)

        blocker.deactivate()

    def it_leaves_an_active_outer_owner_enforcing_after_an_inner_one_is_swept(self) -> None:
        outer = SleepPatchingBlocker()
        _activate(outer)
        inner = SleepPatchingBlocker()
        _activate(inner)
        inner.deactivate()

        restore_leftovers()

        with pytest.raises(SleepViolationError):
            time.sleep(0)
        outer.deactivate()
