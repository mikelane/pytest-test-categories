"""Every attribute an adapter patches must be one the leftover sweep repairs (#255)."""

from __future__ import annotations

import sys
import types
from itertools import starmap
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
from pytest_test_categories.adapters.threading import ThreadPatchingMonitor
from pytest_test_categories.ports.network import EnforcementMode
from pytest_test_categories.types import TestSize

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

OPTIONAL_LIBRARIES = {
    'psycopg2': ['connect'],
    'psycopg': ['connect'],
    'pymysql': ['connect'],
    'pymongo': ['MongoClient'],
    'redis': ['Redis', 'StrictRedis'],
    'sqlalchemy': ['create_engine'],
}


ONE_PER_ADAPTER = {
    ('builtins', 'open'),
    ('socket', 'socket'),
    ('socket', 'getaddrinfo'),
    ('subprocess', 'run'),
    ('time', 'sleep'),
    ('sqlite3', 'connect'),
    ('psycopg2', 'connect'),
    ('threading', 'Thread'),
}


class _Client:
    pass


def _stub_library(name: str, attributes: list[str]) -> types.ModuleType:
    module = types.ModuleType(name)
    vars(module).update(dict.fromkeys(attributes, _Client))
    return module


def _attributes() -> dict[tuple[int, str], tuple[object, object]]:
    """Map every module and class attribute to its holder and value."""
    modules = [module for module in list(sys.modules.values()) if isinstance(module, types.ModuleType)]
    classes = {value for module in modules for value in list(vars(module).values()) if isinstance(value, type)}
    return {
        (id(holder), name): (holder, value)
        for holder in [*modules, *classes]
        for name, value in list(vars(holder).items())
        if not name.startswith('__') or name == '__init__'
    }


@pytest.mark.medium
def it_repairs_every_attribute_the_adapters_patch(mocker: MockerFixture) -> None:
    mocker.patch.dict(sys.modules, {name: _stub_library(name, names) for name, names in OPTIONAL_LIBRARIES.items()})
    filesystem = FilesystemPatchingBlocker()
    others: list[Any] = [
        SocketPatchingNetworkBlocker(),
        SubprocessPatchingBlocker(),
        SleepPatchingBlocker(),
        DatabasePatchingBlocker(),
        ThreadPatchingMonitor(),
    ]
    before = _attributes()
    filesystem.activate(TestSize.SMALL, EnforcementMode.STRICT, frozenset())
    [adapter.activate(TestSize.SMALL, EnforcementMode.STRICT) for adapter in others]
    during = _attributes()
    patched = {key: during[key] for key in before.keys() & during.keys() if during[key][1] is not before[key][1]}
    [adapter.deactivate() for adapter in [filesystem, *others]]
    list(starmap(setattr, [(holder, name, wrapper) for (_, name), (holder, wrapper) in patched.items()]))

    restore_leftovers()

    after = _attributes()
    assert {(getattr(holder, '__name__', ''), key[1]) for key, (holder, _) in patched.items()} >= ONE_PER_ADAPTER
    assert {(holder, key[1]) for key, (holder, value) in patched.items() if after[key][1] is value} == set()
