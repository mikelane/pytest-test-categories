"""Production network blocker adapter using socket patching.

This module provides the production implementation of NetworkBlockerPort that
actually intercepts network connections by patching the socket module.

The SocketPatchingNetworkBlocker follows hexagonal architecture principles:
- Implements the NetworkBlockerPort interface (port)
- Patches socket.socket to intercept connection attempts
- Patches the socket module's lookup functions to intercept DNS lookups by small tests
- Raises NetworkAccessViolationError on unauthorized connections
- Restores original socket behavior on deactivation

Intercepted lookups: gethostbyname, gethostbyname_ex, getaddrinfo, gethostbyaddr
and getnameinfo. A call that needs no resolver, such as getaddrinfo on a numeric
address, is left alone. In WARN mode socket.create_connection with a hostname
records two violations, one for the lookup and one for the connection.

Example:
    >>> blocker = SocketPatchingNetworkBlocker()
    >>> try:
    ...     blocker.activate(TestSize.SMALL, EnforcementMode.STRICT)
    ...     # Any socket.connect() call will now be intercepted
    ... finally:
    ...     blocker.deactivate()  # Restore original socket behavior

See Also:
    - NetworkBlockerPort: The abstract interface in ports/network.py
    - FakeNetworkBlocker: Test adapter in adapters/fake_network.py
    - WallTimer: Similar production adapter pattern for timing

"""

from __future__ import annotations

import ipaddress
import operator
import socket
from typing import (
    TYPE_CHECKING,
    Any,
)

from pydantic import Field

from pytest_test_categories.adapters.patching import (
    mark_wrapper,
    patchable_original,
)
from pytest_test_categories.exceptions import NetworkAccessViolationError
from pytest_test_categories.ports.network import (
    BlockerState,
    EnforcementMode,
    NetworkBlockerPort,
    is_localhost,
)
from pytest_test_categories.types import TestSize

if TYPE_CHECKING:
    from collections.abc import Callable

_Host = str | bytes | bytearray

_SOCKADDR_LENGTHS = range(2, 5)

# Bound at import: a test may mock these, and the check runs while its mocks are in place
_ip_address = ipaddress.ip_address
_inet_aton = socket.inet_aton
_index = operator.index
_DOTTED_DECIMAL = frozenset('0123456789.')


def _host_name(host: _Host) -> str:
    return host if isinstance(host, str) else host.decode(errors='replace')


def _is_address_literal(host: str) -> bool:
    try:
        _ip_address(host)
    except ValueError:
        return _is_legacy_ipv4(host)
    return True


def _is_legacy_ipv4(host: str) -> bool:
    """Check for IPv4 shorthand such as 127.1, which needs no lookup."""
    # inet_aton ignores whatever follows whitespace, but the resolver looks up the whole string
    if any(character.isspace() for character in host):
        return False
    try:
        _inet_aton(host)
    except (OSError, ValueError):
        return False
    return True


def _resolvable_host(host: object) -> str | None:
    """Return the host if looking it up would consult a resolver."""
    if not isinstance(host, _Host):
        return None
    name = _host_name(host)
    if not name or _is_address_literal(name):
        return None
    return name


def _gethostbyname_target(host: object, /) -> tuple[str, int] | None:
    name = _resolvable_host(host)
    # gethostbyname alone translates this alias itself
    if name is None or name == '<broadcast>':
        return None
    return name, 0


def _gethostbyname_ex_target(host: object, /) -> tuple[str, int] | None:
    """Describe gethostbyname_ex, which reads only dotted decimal without a resolver everywhere.

    glibc hands every other form to the resolver, hexadecimal shorthand included.

    """
    if not isinstance(host, _Host):
        return None
    name = _host_name(host)
    if _DOTTED_DECIMAL.issuperset(name) and _is_legacy_ipv4(name):
        return None
    return name, 0


def _gethostbyaddr_target(host: object, /) -> tuple[str, int] | None:
    """Describe gethostbyaddr, which resolves even numeric addresses."""
    return (_host_name(host), 0) if isinstance(host, _Host) else None


def _getaddrinfo_target(  # noqa: PLR0913 - mirrors socket.getaddrinfo
    host: object,
    port: object,
    family: int = 0,
    type: int = 0,  # noqa: A002
    proto: int = 0,
    flags: int = 0,
) -> tuple[str, int] | None:
    if not isinstance(port, int | str | bytes | None):
        return None
    for number in (family, type, proto, flags):
        _index(number)
    name = _resolvable_host(host)
    if name is None or flags & socket.AI_NUMERICHOST:
        return None
    return name, port if isinstance(port, int) else 0


def _getnameinfo_target(sockaddr: object, flags: int, /) -> tuple[str, int] | None:
    if not isinstance(sockaddr, tuple) or len(sockaddr) not in _SOCKADDR_LENGTHS:
        return None
    host, *numbers = sockaddr
    port, *_ = [_index(number) for number in numbers]
    if not isinstance(host, str) or _index(flags) & socket.NI_NUMERICHOST:
        return None
    return host, port


_LOOKUP_TARGETS: dict[str, Callable[..., tuple[str, int] | None]] = {
    'gethostbyname': _gethostbyname_target,
    'gethostbyname_ex': _gethostbyname_ex_target,
    'getaddrinfo': _getaddrinfo_target,
    'gethostbyaddr': _gethostbyaddr_target,
    'getnameinfo': _getnameinfo_target,
}


def _lookup_target(name: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[str, int] | None:
    """Return the host and port a lookup would resolve, if it would consult a resolver.

    Arguments the real function rejects with a TypeError resolve nothing, so they
    are left for it to report.

    """
    try:
        return _LOOKUP_TARGETS[name](*args, **kwargs)
    except TypeError:
        return None


# Captured at import, before any test can have mocked them
REAL_LOOKUPS: dict[str, Callable[..., Any]] = {name: getattr(socket, name) for name in _LOOKUP_TARGETS}


class SocketPatchingNetworkBlocker(NetworkBlockerPort):
    """Production adapter that patches socket.socket to block network access.

    This adapter intercepts socket connections by replacing socket.socket with
    a wrapper class that checks permissions before allowing connections.

    The patching is reversible - deactivate() restores the original socket class.

    Attributes:
        state: Current blocker state (inherited from NetworkBlockerPort).
        current_test_size: The test size set during activation.
        current_enforcement_mode: The enforcement mode set during activation.
        current_test_nodeid: The pytest node ID of the current test.

    Warning:
        This adapter modifies global state (socket.socket). Always use in a
        try/finally block or context manager to ensure cleanup.

    Example:
        >>> blocker = SocketPatchingNetworkBlocker()
        >>> try:
        ...     blocker.activate(TestSize.SMALL, EnforcementMode.STRICT)
        ...     requests.get('https://example.com')  # Raises NetworkAccessViolationError
        ... finally:
        ...     blocker.deactivate()

    """

    current_test_size: TestSize | None = Field(default=None, description='Test size')
    current_enforcement_mode: EnforcementMode | None = Field(default=None, description='Enforcement mode')
    current_test_nodeid: str = Field(default='', description='Test node ID')

    def model_post_init(self, context: object, /) -> None:  # noqa: ARG002
        """Initialize post-Pydantic setup, storing reference to original socket."""
        # Store the original socket class as a private attribute (not a Pydantic field)
        # This ensures we can always restore it even if patched multiple times
        object.__setattr__(self, '_original_socket_class', None)
        object.__setattr__(self, '_original_lookups', {})

    def _do_activate(self, test_size: TestSize, enforcement_mode: EnforcementMode) -> None:
        """Install socket wrapper to intercept connection attempts.

        Installs a wrapper socket class that intercepts connect() calls
        and checks them against the test size restrictions.

        Args:
            test_size: The size category of the current test.
            enforcement_mode: How to handle violations.

        """
        self.current_test_size = test_size
        self.current_enforcement_mode = enforcement_mode

        # Store original socket class before patching
        object.__setattr__(self, '_original_socket_class', socket.socket)

        # Create and install the patched socket class
        socket.socket = self._create_patched_socket_class()  # type: ignore[misc,assignment]
        self._patch_lookups()

    def _patch_lookups(self) -> None:
        """Wrap the socket functions that consult a resolver."""
        originals = {
            name: original
            for name, real in REAL_LOOKUPS.items()
            if (original := patchable_original(getattr(socket, name), real)) is not None
        }
        object.__setattr__(self, '_original_lookups', originals)
        # Only small tests are restricted. Others get the originals, which clears
        # leftover wrappers and keeps the functions picklable.
        guarded = self.current_test_size == TestSize.SMALL
        for name, original in originals.items():
            setattr(socket, name, self._create_patched_lookup(name, original) if guarded else original)

    def _restore_lookups(self) -> None:
        for name, original in object.__getattribute__(self, '_original_lookups').items():
            setattr(socket, name, original)
        object.__setattr__(self, '_original_lookups', {})

    def _create_patched_lookup(self, name: str, original: Callable[..., Any]) -> Callable[..., Any]:
        """Create a lookup wrapper that reports lookups made by small tests.

        Returns:
            A wrapper function that checks permissions before resolving.

        """
        blocker = self

        def patched_lookup(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            """Check permissions then delegate to the actual lookup."""
            if blocker._guards_lookups():  # noqa: SLF001
                target = _lookup_target(name, args, kwargs)
                if target is not None:
                    blocker._on_lookup_violation(name, *target)  # noqa: SLF001

            return original(*args, **kwargs)

        return mark_wrapper(patched_lookup, original, self)

    def _guards_lookups(self) -> bool:
        """Only an active, enforcing blocker guarding a small test restricts lookups.

        A test that mocks a lookup can leave a wrapper behind after deactivation,
        which then has to stay out of the way.

        """
        return (
            self.state == BlockerState.ACTIVE
            and self.current_test_size == TestSize.SMALL
            and self.current_enforcement_mode != EnforcementMode.OFF
        )

    def _on_lookup_violation(self, name: str, host: str, port: int) -> None:
        details = f'Attempted DNS lookup of {host} via socket.{name}'
        self._report_violation(details, host, port, self.current_test_nodeid, lookup_function=name)

    def _do_deactivate(self) -> None:
        """Restore the original socket.socket class.

        Restores the original socket.socket class that was saved during
        activation.

        """
        # Restore original socket class
        original = object.__getattribute__(self, '_original_socket_class')
        if original is not None:
            socket.socket = original  # type: ignore[misc]
        self._restore_lookups()

    def _do_check_connection_allowed(self, host: str, port: int) -> bool:  # noqa: ARG002
        """Check if connection to host:port is allowed by test size rules.

        Rules applied:
        - SMALL: Block all network access
        - MEDIUM: Allow localhost only
        - LARGE/XLARGE: Allow all connections

        Args:
            host: The target hostname or IP address.
            port: The target port number.

        Returns:
            True if the connection is allowed, False if it should be blocked.

        """
        if self.current_test_size == TestSize.SMALL:
            # Small tests cannot access any network
            return False

        if self.current_test_size == TestSize.MEDIUM:
            # Medium tests can only access localhost
            return is_localhost(host)

        # Large and XLarge tests can access any network
        return True

    def _do_on_violation(self, host: str, port: int, test_nodeid: str) -> None:
        """Handle a network access violation based on enforcement mode.

        Behavior:
        - STRICT: Record violation and raise NetworkAccessViolationError
        - WARN: Record violation, allow connection to proceed
        - OFF: Do nothing

        Args:
            host: The attempted destination host.
            port: The attempted destination port.
            test_nodeid: The pytest node ID of the violating test.

        Raises:
            NetworkAccessViolationError: If enforcement mode is STRICT.

        """
        self._report_violation(f'Attempted network connection to {host}:{port}', host, port, test_nodeid)

    def _report_violation(
        self,
        details: str,
        host: str,
        port: int,
        test_nodeid: str,
        lookup_function: str | None = None,
    ) -> None:
        is_strict = self.current_enforcement_mode == EnforcementMode.STRICT

        # Record violation via callback if set
        if self.violation_callback is not None:
            callback = self.violation_callback
            if callable(callback):
                callback('network', test_nodeid, details, failed=is_strict)

        if is_strict:
            # test_size is guaranteed to be set when ACTIVE (checked by icontract)
            raise NetworkAccessViolationError(
                test_size=self.current_test_size,  # type: ignore[arg-type]
                test_nodeid=test_nodeid,
                host=host,
                port=port,
                lookup_function=lookup_function,
            )

    def reset(self) -> None:
        """Reset blocker to initial state, restoring original socket.

        This is safe to call regardless of current state.

        """
        # Restore original socket if we have one stored
        original = object.__getattribute__(self, '_original_socket_class')
        if original is not None:
            socket.socket = original  # type: ignore[misc]
            object.__setattr__(self, '_original_socket_class', None)
        self._restore_lookups()

        super().reset()
        self.current_test_size = None
        self.current_enforcement_mode = None
        self.current_test_nodeid = ''

    def _create_patched_socket_class(self) -> type:
        """Create a socket class that intercepts connections.

        Returns:
            A socket subclass that checks connections against blocker rules.

        """
        blocker = self
        original_socket = object.__getattribute__(self, '_original_socket_class')

        class BlockingSocket(original_socket):  # type: ignore[valid-type,misc]
            """Socket wrapper that enforces network blocking rules."""

            def connect(self, address: tuple[str, int] | object) -> None:
                """Check permissions then delegate to actual connect.

                Args:
                    address: The target address (host, port) tuple.

                Raises:
                    NetworkAccessViolationError: If connection is not allowed
                        and enforcement mode is STRICT.

                """
                # Extract host and port from address tuple (2 = min tuple length)
                if isinstance(address, tuple) and len(address) >= 2:  # noqa: PLR2004
                    host, port = address[0], address[1]

                    # Check if connection is allowed (accessing parent via closure)
                    if not blocker._do_check_connection_allowed(host, port):  # noqa: SLF001
                        blocker._do_on_violation(  # noqa: SLF001
                            host, port, blocker.current_test_nodeid
                        )

                # If we get here, either:
                # 1. Connection is allowed
                # 2. Enforcement mode is WARN or OFF
                # Proceed with the actual connection
                return super().connect(address)  # type: ignore[no-any-return]

            def connect_ex(self, address: tuple[str, int] | object) -> int:
                """Check permissions then delegate to actual connect_ex.

                Args:
                    address: The target address (host, port) tuple.

                Returns:
                    0 on success, or an error code.

                Raises:
                    NetworkAccessViolationError: If connection is not allowed
                        and enforcement mode is STRICT.

                """
                # Extract host and port from address tuple (2 = min tuple length)
                if isinstance(address, tuple) and len(address) >= 2:  # noqa: PLR2004
                    host, port = address[0], address[1]

                    # Check if connection is allowed (accessing parent via closure)
                    if not blocker._do_check_connection_allowed(host, port):  # noqa: SLF001
                        blocker._do_on_violation(  # noqa: SLF001
                            host, port, blocker.current_test_nodeid
                        )

                # If we get here, proceed with the actual connection
                return super().connect_ex(address)  # type: ignore[no-any-return]

        return BlockingSocket
