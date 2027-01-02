"""Test that SocketPatchingNetworkBlocker treats DNS lookups as network access.

No test here reaches a real resolver: every one replaces the socket lookup
functions with stubs before a blocker wraps them.
"""

from __future__ import annotations

import functools
import socket
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest

from pytest_test_categories.adapters import network as network_adapter
from pytest_test_categories.adapters.network import SocketPatchingNetworkBlocker
from pytest_test_categories.exceptions import NetworkAccessViolationError
from pytest_test_categories.ports.network import EnforcementMode
from pytest_test_categories.types import TestSize

if TYPE_CHECKING:
    from collections.abc import (
        Callable,
        Iterator,
    )
    from contextlib import AbstractContextManager

    from pytest_mock import (
        MockerFixture,
        MockType,
    )

LOOKUPS = ('gethostbyname', 'gethostbyname_ex', 'getaddrinfo', 'gethostbyaddr', 'getnameinfo')


def _current_lookups() -> list[object]:
    return [getattr(socket, name) for name in LOOKUPS]


@pytest.fixture
def resolver(mocker: MockerFixture) -> dict[str, MockType]:
    return {name: mocker.stub(name=name) for name in LOOKUPS}


@pytest.fixture
def violations(mocker: MockerFixture) -> MockType:
    return mocker.stub(name='violations')


@pytest.fixture
def blocking(
    monkeypatch: pytest.MonkeyPatch,
    resolver: dict[str, MockType],
    violations: MockType,
) -> Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]]:
    @contextmanager
    def activated(mode: EnforcementMode, size: TestSize = TestSize.SMALL) -> Iterator[SocketPatchingNetworkBlocker]:
        with monkeypatch.context() as patch:
            for name, stub in resolver.items():
                patch.setattr(socket, name, stub)
                patch.setitem(network_adapter.REAL_LOOKUPS, name, stub)
            blocker = SocketPatchingNetworkBlocker()
            blocker.violation_callback = violations
            blocker.current_test_nodeid = 'test_x.py::it_x'
            blocker.activate(size, mode)
            try:
                yield blocker
            finally:
                blocker.reset()

    return activated


@pytest.mark.small
class DescribeDnsLookupBlocking:
    @pytest.mark.parametrize(
        ('name', 'call_args', 'host', 'port'),
        [
            ('gethostbyname', ('example.com',), 'example.com', 0),
            ('gethostbyname', (b'localhost',), 'localhost', 0),
            ('gethostbyname_ex', ('example.com',), 'example.com', 0),
            ('gethostbyname_ex', ('0x7f.1',), '0x7f.1', 0),
            ('gethostbyname_ex', ('93.184.216.34.',), '93.184.216.34.', 0),
            ('gethostbyname_ex', ('::1',), '::1', 0),
            ('gethostbyname_ex', ('<broadcast>',), '<broadcast>', 0),
            ('gethostbyname_ex', ('',), '', 0),
            ('getaddrinfo', ('example.com', 80), 'example.com', 80),
            ('getaddrinfo', ('example.com', 'http'), 'example.com', 0),
            ('gethostbyaddr', ('93.184.216.34',), '93.184.216.34', 0),
            ('getnameinfo', (('93.184.216.34', 80), 0), '93.184.216.34', 80),
        ],
    )
    def it_fails_a_lookup_without_calling_the_resolver(  # noqa: PLR0913
        self,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        resolver: dict[str, MockType],
        name: str,
        call_args: tuple[object, ...],
        host: str,
        port: int,
    ) -> None:
        with blocking(EnforcementMode.STRICT), pytest.raises(NetworkAccessViolationError) as exc_info:
            getattr(socket, name)(*call_args)

        assert (exc_info.value.host, exc_info.value.port) == (host, port)
        assert f'Attempted DNS lookup of {host} via socket.{name}' in str(exc_info.value)
        resolver[name].assert_not_called()

    @pytest.mark.parametrize(
        ('mocked', 'side_effect'),
        [('ipaddress.ip_address', None), ('socket.inet_aton', None), ('operator.index', TypeError)],
    )
    def it_fails_a_lookup_when_the_test_mocks_a_function_the_check_uses(
        self,
        mocker: MockerFixture,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        mocked: str,
        side_effect: type[Exception] | None,
    ) -> None:
        mocker.patch(mocked, side_effect=side_effect)

        with blocking(EnforcementMode.STRICT), pytest.raises(NetworkAccessViolationError):
            socket.getaddrinfo('example.com', 80)

    def it_checks_getnameinfo_when_the_test_mocks_operator_index(
        self,
        mocker: MockerFixture,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
    ) -> None:
        mocker.patch('operator.index', side_effect=TypeError)

        with blocking(EnforcementMode.STRICT), pytest.raises(NetworkAccessViolationError):
            socket.getnameinfo(('192.0.2.1', 80), 0)

    @pytest.mark.parametrize(
        ('name', 'call_args'),
        [
            ('gethostbyname', ('93.184.216.34',)),
            ('gethostbyname', ('',)),
            ('gethostbyname', ('<broadcast>',)),
            ('gethostbyname', ('127.1',)),
            ('gethostbyname', ('0x7f.1',)),
            ('gethostbyname_ex', ('93.184.216.34',)),
            ('gethostbyname_ex', (b'93.184.216.34',)),
            ('gethostbyname_ex', ('127.1',)),
            ('getaddrinfo', ('127.1', 80)),
            ('getaddrinfo', ('93.184.216.34', 80)),
            ('getaddrinfo', ('::1', 80)),
            ('getaddrinfo', ('fe80::1%lo0', 80)),
            ('getaddrinfo', (None, 80)),
            ('getaddrinfo', ('example.com', 80, 0, 0, 0, socket.AI_NUMERICHOST)),
            ('getnameinfo', (('93.184.216.34', 80), socket.NI_NUMERICHOST)),
        ],
    )
    def it_allows_calls_that_need_no_resolver(
        self,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        resolver: dict[str, MockType],
        violations: MockType,
        name: str,
        call_args: tuple[object, ...],
    ) -> None:
        with blocking(EnforcementMode.STRICT):
            getattr(socket, name)(*call_args)

        resolver[name].assert_called_once_with(*call_args)
        violations.assert_not_called()

    @pytest.mark.parametrize(
        ('name', 'call_args'),
        [
            ('gethostbyname', (None,)),
            ('gethostbyname', ()),
            ('gethostbyname', ('example.com', 'extra')),
            ('gethostbyname_ex', ()),
            ('gethostbyname_ex', ('example.com', 'extra')),
            ('gethostbyname_ex', (1,)),
            ('gethostbyaddr', ()),
            ('gethostbyaddr', ('93.184.216.34', 'extra')),
            ('gethostbyaddr', (None,)),
            ('getaddrinfo', ()),
            ('getaddrinfo', ('example.com',)),
            ('getaddrinfo', (1, 80)),
            ('getaddrinfo', ('example.com', 1.5)),
            ('getaddrinfo', ('example.com', 80, 'family')),
            ('getaddrinfo', ('example.com', 80, 0, 'type')),
            ('getaddrinfo', ('example.com', 80, 0, 0, 'proto')),
            ('getaddrinfo', ('example.com', 80, 0, 0, 0, 'flags')),
            ('getaddrinfo', ('example.com', 80, 0, 0, 0, 0, 'extra')),
            ('getnameinfo', ('not-a-sockaddr', 0)),
            ('getnameinfo', ()),
            ('getnameinfo', (('93.184.216.34', 80),)),
            ('getnameinfo', ((), 0)),
            ('getnameinfo', (('93.184.216.34',), 0)),
            ('getnameinfo', (('93.184.216.34', 80, 0, 0, 0), 0)),
            ('getnameinfo', ((1, 80), 0)),
            ('getnameinfo', (('93.184.216.34', 'http'), 0)),
            ('getnameinfo', (('93.184.216.34', 80), 'flags')),
            ('getnameinfo', (('93.184.216.34', 80), 0, 'extra')),
        ],
    )
    def it_leaves_invalid_arguments_to_the_resolver_to_reject(
        self,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        resolver: dict[str, MockType],
        name: str,
        call_args: tuple[object, ...],
    ) -> None:
        with blocking(EnforcementMode.STRICT):
            getattr(socket, name)(*call_args)

        resolver[name].assert_called_once_with(*call_args)

    @pytest.mark.parametrize(
        ('name', 'keywords'),
        [
            ('gethostbyname', {'host': 'example.com'}),
            ('getaddrinfo', {'host': 'example.com', 'port': 80, 'unknown': 1}),
        ],
    )
    def it_leaves_unexpected_keywords_to_the_resolver_to_reject(
        self,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        resolver: dict[str, MockType],
        name: str,
        keywords: dict[str, object],
    ) -> None:
        with blocking(EnforcementMode.STRICT):
            getattr(socket, name)(**keywords)

        resolver[name].assert_called_once_with(**keywords)

    @pytest.mark.parametrize(
        'sockaddr',
        [(), ('93.184.216.34',)],
    )
    def it_lets_python_report_a_malformed_address(self, sockaddr: tuple[str, ...]) -> None:
        blocker = SocketPatchingNetworkBlocker()
        blocker.activate(TestSize.SMALL, EnforcementMode.STRICT)

        with pytest.raises(TypeError):
            socket.getnameinfo(sockaddr, 0)  # type: ignore[arg-type]

        blocker.deactivate()

    def it_records_one_violation_and_returns_the_result_in_warn_mode(
        self,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        resolver: dict[str, MockType],
        violations: MockType,
    ) -> None:
        resolver['gethostbyname'].return_value = '192.0.2.1'

        with blocking(EnforcementMode.WARN):
            result = socket.gethostbyname('example.com')

        assert result == '192.0.2.1'
        violations.assert_called_once_with(
            'network',
            'test_x.py::it_x',
            'Attempted DNS lookup of example.com via socket.gethostbyname',
            failed=False,
        )

    def it_records_one_violation_for_a_fully_qualified_name_lookup(
        self,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        resolver: dict[str, MockType],
        violations: MockType,
    ) -> None:
        resolver['gethostbyaddr'].return_value = ('host.example.com', [], ['192.0.2.1'])

        with blocking(EnforcementMode.WARN):
            socket.getfqdn('example.com')

        violations.assert_called_once_with(
            'network',
            'test_x.py::it_x',
            'Attempted DNS lookup of example.com via socket.gethostbyaddr',
            failed=False,
        )

    @pytest.mark.parametrize(
        ('mode', 'size'),
        [
            (EnforcementMode.OFF, TestSize.SMALL),
            (EnforcementMode.STRICT, TestSize.MEDIUM),
            (EnforcementMode.STRICT, TestSize.LARGE),
        ],
    )
    def it_does_not_interfere(
        self,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        resolver: dict[str, MockType],
        violations: MockType,
        mode: EnforcementMode,
        size: TestSize,
    ) -> None:
        with blocking(mode, size):
            socket.gethostbyname('example.com')

        resolver['gethostbyname'].assert_called_once_with('example.com')
        violations.assert_not_called()

    def it_passes_through_a_wrapper_kept_after_deactivation(
        self,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        resolver: dict[str, MockType],
        violations: MockType,
    ) -> None:
        with blocking(EnforcementMode.STRICT) as blocker:
            kept = socket.gethostbyname
            blocker.deactivate()
            kept('example.com')

        resolver['gethostbyname'].assert_called_once_with('example.com')
        violations.assert_not_called()

    @pytest.mark.parametrize(
        ('name', 'call_args'),
        [
            ('getaddrinfo', ('<broadcast>', 80)),
            ('getaddrinfo', (b'<broadcast>', 80)),
        ],
    )
    def it_blocks_a_broadcast_alias_that_the_resolver_would_look_up(
        self,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        name: str,
        call_args: tuple[object, ...],
    ) -> None:
        with blocking(EnforcementMode.STRICT), pytest.raises(NetworkAccessViolationError):
            getattr(socket, name)(*call_args)

    @pytest.mark.parametrize('host', ['127.0.0.1 foo', '127.1 example.com', '127.0.0.1\x00.example.com'])
    def it_blocks_a_name_that_only_starts_with_an_address(
        self,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        host: str,
    ) -> None:
        with blocking(EnforcementMode.STRICT), pytest.raises(NetworkAccessViolationError):
            socket.gethostbyname(host)

    def it_leaves_the_local_host_name_alone(
        self,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
    ) -> None:
        original = socket.gethostname

        with blocking(EnforcementMode.STRICT):
            patched = socket.gethostname

        assert patched is original

    @pytest.mark.parametrize('restore', ['deactivate', 'reset'])
    def it_restores_the_lookup_functions(
        self,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        restore: str,
    ) -> None:
        with blocking(EnforcementMode.STRICT) as blocker:
            blocker.reset()
            originals = _current_lookups()
            blocker.activate(TestSize.SMALL, EnforcementMode.STRICT)

            getattr(blocker, restore)()

            assert _current_lookups() == originals


STUB_RESOLVER_CONFTEST = """
import socket

from pytest_test_categories.adapters import network


def stub_lookup(*args, **kwargs):
    return 'stubbed'


socket.gethostbyname = stub_lookup
network.REAL_LOOKUPS['gethostbyname'] = stub_lookup
"""

LOOKUP_TEST_FILE = """
import socket

import pytest
from conftest import stub_lookup


@pytest.mark.small
def it_looks_up_a_name():
    socket.gethostbyname('example.com')


@pytest.mark.medium
def it_resolves_names_after_the_small_test():
    assert socket.gethostbyname('example.com') == 'stubbed'


@pytest.mark.small
def it_can_mock_the_lookup(mocker):
    mocker.patch('socket.gethostbyname', return_value='mocked')
    assert socket.gethostbyname('example.com') == 'mocked'


@pytest.mark.large
def it_finds_the_original_restored():
    assert socket.gethostbyname('example.com') == 'stubbed'
"""


@pytest.mark.medium
class DescribeDnsLookupBlockingEndToEnd:
    def it_fails_only_the_small_test_that_looks_up_a_name(self, pytester: pytest.Pytester) -> None:
        pytester.makeconftest(STUB_RESOLVER_CONFTEST)
        pytester.makepyfile(test_lookups=LOOKUP_TEST_FILE)
        pytester.makeini('[pytest]\npython_functions = it_*\n')

        result = pytester.runpytest_subprocess(
            '--test-categories-enforcement=strict',
            '--test-categories-distribution-enforcement=off',
        )

        result.assert_outcomes(passed=3, failed=1)
        result.stdout.fnmatch_lines(['*Attempted DNS lookup of example.com via socket.gethostbyname*'])


@pytest.mark.small
class DescribeLeftoverLookupWrappers:
    @pytest.mark.parametrize('name', LOOKUPS)
    def it_restores_the_real_function_however_often_a_mock_saved_the_wrapper(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mocker: MockerFixture,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        name: str,
    ) -> None:
        with blocking(EnforcementMode.STRICT) as blocker:
            blocker.deactivate()
            before = getattr(socket, name)
            blocker.activate(TestSize.SMALL, EnforcementMode.STRICT)
            with monkeypatch.context() as patch:
                patch.setattr(socket, name, mocker.stub())
                blocker.deactivate()
            blocker.activate(TestSize.SMALL, EnforcementMode.STRICT)

            blocker.deactivate()

            assert getattr(socket, name) is before

    def it_records_one_violation_after_a_wrapper_was_left_behind(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mocker: MockerFixture,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        violations: MockType,
    ) -> None:
        with blocking(EnforcementMode.WARN) as blocker:
            with monkeypatch.context() as patch:
                patch.setattr(socket, 'getaddrinfo', mocker.stub())
                blocker.deactivate()
            blocker.activate(TestSize.SMALL, EnforcementMode.WARN)

            socket.getaddrinfo('example.com', 80)

        violations.assert_called_once()

    def it_keeps_a_mock_that_is_in_place_at_activation(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mocker: MockerFixture,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
    ) -> None:
        # Undone before the blocking fixture restores the real lookups, or this
        # would put the fixture's stub back at teardown
        with blocking(EnforcementMode.WARN) as blocker, monkeypatch.context() as patch:
            blocker.deactivate()
            mock = mocker.MagicMock()
            patch.setattr(socket, 'getaddrinfo', mock)
            blocker.activate(TestSize.SMALL, EnforcementMode.WARN)

            socket.getaddrinfo('example.com', 80)
            blocker.deactivate()

            assert socket.getaddrinfo is mock

        mock.assert_called_once_with('example.com', 80)

    def it_keeps_a_decorator_that_copied_the_attributes_of_a_wrapper(
        self,
        monkeypatch: pytest.MonkeyPatch,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
    ) -> None:
        with blocking(EnforcementMode.WARN) as blocker, monkeypatch.context() as patch:
            decorated = functools.wraps(socket.getaddrinfo)(lambda *_: 'decorated')
            blocker.deactivate()
            patch.setattr(socket, 'getaddrinfo', decorated)
            blocker.activate(TestSize.SMALL, EnforcementMode.WARN)

            assert str(socket.getaddrinfo('example.com', 80)) == 'decorated'

    def it_keeps_the_wrapper_of_a_blocker_that_is_still_active(
        self,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
    ) -> None:
        with blocking(EnforcementMode.STRICT):
            outer = socket.getaddrinfo
            inner = SocketPatchingNetworkBlocker()
            inner.activate(TestSize.SMALL, EnforcementMode.STRICT)

            inner.deactivate()

            assert socket.getaddrinfo is outer


FIXTURE_MOCKED_LOOKUP = """
import socket

import pytest


@pytest.fixture
def resolver(mocker):
    return mocker.patch('socket.gethostbyname', return_value='192.0.2.1')


@pytest.mark.small
def it_uses_the_mocked_lookup(resolver):
    assert socket.gethostbyname('example.com') == '192.0.2.1'
"""


@pytest.mark.medium
class DescribeLookupsMockedByAFixture:
    @pytest.mark.parametrize('mode', ['strict', 'warn'])
    def it_keeps_the_mock_working(self, pytester: pytest.Pytester, mode: str) -> None:
        pytester.makepyfile(test_lookups=FIXTURE_MOCKED_LOOKUP)
        pytester.makeini('[pytest]\npython_functions = it_*\n')

        result = pytester.runpytest_subprocess(
            f'--test-categories-enforcement={mode}',
            '--test-categories-distribution-enforcement=off',
        )

        result.assert_outcomes(passed=1)
        result.stdout.no_fnmatch_line('*Network:*')


@pytest.mark.small
class DescribeLookupsReplacedBeforeActivation:
    @pytest.mark.parametrize('name', LOOKUPS)
    @pytest.mark.parametrize('mode', [EnforcementMode.STRICT, EnforcementMode.WARN])
    def it_leaves_the_replacement_in_place(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mocker: MockerFixture,
        violations: MockType,
        mode: EnforcementMode,
        name: str,
    ) -> None:
        replacement = mocker.MagicMock()
        monkeypatch.setattr(socket, name, replacement)
        blocker = SocketPatchingNetworkBlocker()
        blocker.violation_callback = violations
        blocker.activate(TestSize.SMALL, mode)

        getattr(socket, name)('example.com', 80)
        during = getattr(socket, name)
        blocker.deactivate()

        assert (during, getattr(socket, name)) == (replacement, replacement)
        violations.assert_not_called()


@pytest.mark.small
class DescribeLookupsForLargerTests:
    @pytest.mark.parametrize('name', LOOKUPS)
    @pytest.mark.parametrize('size', [TestSize.MEDIUM, TestSize.LARGE])
    def it_does_not_install_wrappers(
        self,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        resolver: dict[str, MockType],
        size: TestSize,
        name: str,
    ) -> None:
        with blocking(EnforcementMode.STRICT, size):
            assert getattr(socket, name) is resolver[name]

    def it_removes_a_wrapper_left_behind_by_a_small_test(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mocker: MockerFixture,
        blocking: Callable[..., AbstractContextManager[SocketPatchingNetworkBlocker]],
        resolver: dict[str, MockType],
    ) -> None:
        with blocking(EnforcementMode.STRICT) as blocker:
            with monkeypatch.context() as patch:
                patch.setattr(socket, 'getaddrinfo', mocker.stub())
                blocker.deactivate()

            blocker.activate(TestSize.MEDIUM, EnforcementMode.STRICT)

            assert socket.getaddrinfo is resolver['getaddrinfo']


SENDABLE_LOOKUP_FILE = """
import pickle
import socket

import pytest


@pytest.mark.medium
def it_can_send_a_lookup_function_to_a_worker():
    assert pickle.loads(pickle.dumps(socket.gethostbyname)) is socket.gethostbyname
"""


@pytest.mark.medium
class DescribeLookupFunctionsInMediumTests:
    def it_leaves_them_picklable(self, pytester: pytest.Pytester) -> None:
        pytester.makepyfile(test_lookups=SENDABLE_LOOKUP_FILE)
        pytester.makeini('[pytest]\npython_functions = it_*\n')

        result = pytester.runpytest_subprocess(
            '--test-categories-enforcement=strict',
            '--test-categories-distribution-enforcement=off',
        )

        result.assert_outcomes(passed=1)
