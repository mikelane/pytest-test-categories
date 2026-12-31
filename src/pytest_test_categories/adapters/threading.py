"""Production thread monitor adapter using threading module patching.

This module provides the production implementation of ThreadMonitorPort that
actually intercepts thread creation by patching the threading module.

The ThreadPatchingMonitor follows hexagonal architecture principles:
- Implements the ThreadMonitorPort interface (port)
- Patches threading.Thread and concurrent.futures executors to intercept creation
- Emits pytest warnings on thread creation in small tests
- Restores original threading behavior on deactivation

Unlike other blockers that RAISE exceptions, this monitor WARNS because:
1. Many libraries use threading internally (logging, garbage collection)
2. Some test frameworks use threading
3. Blocking threading could break legitimate test infrastructure

Example:
    >>> monitor = ThreadPatchingMonitor()
    >>> try:
    ...     monitor.activate(TestSize.SMALL, EnforcementMode.WARN)
    ...     # Any threading.Thread() call will now emit a warning
    ... finally:
    ...     monitor.deactivate()  # Restore original threading behavior

See Also:
    - ThreadMonitorPort: The abstract interface in ports/threading.py
    - FakeThreadMonitor: Test adapter in adapters/fake_threading.py
    - SocketPatchingNetworkBlocker: Similar production adapter pattern for networking

"""

from __future__ import annotations

import concurrent.futures
import sys
import threading
import warnings
from typing import TYPE_CHECKING

from pydantic import Field

from pytest_test_categories.adapters.patching import (
    mark_wrapper,
    patchable_original,
)
from pytest_test_categories.ports.network import (
    BlockerState,
    EnforcementMode,
)
from pytest_test_categories.ports.threading import ThreadMonitorPort
from pytest_test_categories.types import TestSize

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import FrameType


# Bound at import: a test may mock these, and the check runs while its mocks are in place
_getframe = sys._getframe  # noqa: SLF001

# Captured at import, before any test can have mocked them. The initializer is patched on
# this class, so that mocking concurrent.futures.ThreadPoolExecutor does not redirect it.
_REAL_THREAD = threading.Thread
_REAL_PROCESS_POOL_EXECUTOR = concurrent.futures.ProcessPoolExecutor
_ThreadPoolExecutor = concurrent.futures.ThreadPoolExecutor
_REAL_EXECUTOR_INIT = _ThreadPoolExecutor.__init__


# Frames in these modules are part of creating a thread, not the code that asked for one
_THREAD_CREATING_MODULES = (__name__, 'threading')


def _stacklevel_of_thread_creator() -> int:
    """Return the warnings stacklevel that, used by our caller, points at the code creating the thread.

    The depth varies: threading.Timer, for one, adds a frame of its own.

    """
    frame: FrameType | None = _getframe()
    level = 0
    while frame is not None and frame.f_globals.get('__name__') in _THREAD_CREATING_MODULES:
        frame = frame.f_back
        level += 1
    return level


class ThreadPatchingMonitor(ThreadMonitorPort):
    """Production adapter that patches threading modules to monitor thread creation.

    This adapter intercepts thread creation by replacing threading.Thread and
    ProcessPoolExecutor with wrapper classes, and ThreadPoolExecutor's initializer
    with a wrapper, all of which emit warnings.

    The patching is reversible - deactivate() restores the original classes.

    Attributes:
        state: Current monitor state (inherited from ThreadMonitorPort).
        current_test_size: The test size set during activation.
        current_enforcement_mode: The enforcement mode set during activation.
        current_test_nodeid: The pytest node ID of the current test.

    Warning:
        This adapter modifies global state (threading.Thread). Always use in a
        try/finally block or context manager to ensure cleanup.

    Example:
        >>> monitor = ThreadPatchingMonitor()
        >>> try:
        ...     monitor.activate(TestSize.SMALL, EnforcementMode.WARN)
        ...     threading.Thread(target=lambda: None)  # Emits warning
        ... finally:
        ...     monitor.deactivate()

    """

    current_test_size: TestSize | None = Field(default=None, description='Test size')
    current_enforcement_mode: EnforcementMode | None = Field(default=None, description='Enforcement mode')
    current_test_nodeid: str = Field(default='', description='Test node ID')

    def model_post_init(self, context: object, /) -> None:  # noqa: ARG002
        """Initialize post-Pydantic setup, storing reference to original classes."""
        object.__setattr__(self, '_original_thread_class', None)
        object.__setattr__(self, '_original_thread_pool_executor_init', None)
        object.__setattr__(self, '_original_process_pool_executor', None)

    @property
    def is_monitoring(self) -> bool:
        """Return True if actively monitoring for thread creation.

        Only small tests are monitored for threading usage.

        Returns:
            True if monitoring is active and test is SMALL, False otherwise.

        """
        return self.state == BlockerState.ACTIVE and self.current_test_size == TestSize.SMALL

    def _do_activate(self, test_size: TestSize, enforcement_mode: EnforcementMode) -> None:
        """Install threading wrappers to intercept thread creation.

        Installs wrapper classes for:
        - threading.Thread (Timer inherits from Thread so is covered)
        - concurrent.futures.ThreadPoolExecutor.__init__
        - concurrent.futures.ProcessPoolExecutor

        Note: We don't patch Timer separately because it inherits from Thread.
        When Thread is patched, Timer.__init__() calls Thread.__init__() which
        will trigger our monitoring.

        Args:
            test_size: The size category of the current test.
            enforcement_mode: How to handle detections.

        """
        self.current_test_size = test_size
        self.current_enforcement_mode = enforcement_mode

        object.__setattr__(self, '_original_thread_class', patchable_original(threading.Thread, _REAL_THREAD))
        object.__setattr__(
            self,
            '_original_thread_pool_executor_init',
            patchable_original(_ThreadPoolExecutor.__init__, _REAL_EXECUTOR_INIT),
        )
        object.__setattr__(
            self,
            '_original_process_pool_executor',
            patchable_original(concurrent.futures.ProcessPoolExecutor, _REAL_PROCESS_POOL_EXECUTOR),
        )

        self._patch_thread_class()
        self._patch_executor_init()
        self._patch_process_pool_executor()

    def _patch_thread_class(self) -> None:
        original = object.__getattribute__(self, '_original_thread_class')
        if original is not None:
            guarded = self.current_test_size == TestSize.SMALL
            threading.Thread = self._create_patched_thread_class() if guarded else original  # type: ignore[misc,assignment]

    def _patch_executor_init(self) -> None:
        original = object.__getattribute__(self, '_original_thread_pool_executor_init')
        if original is not None:
            guarded = self.current_test_size == TestSize.SMALL
            wrapper = self._create_patched_thread_pool_executor_init() if guarded else original
            _ThreadPoolExecutor.__init__ = wrapper  # type: ignore[method-assign]

    def _patch_process_pool_executor(self) -> None:
        original = object.__getattribute__(self, '_original_process_pool_executor')
        if original is not None:
            guarded = self.current_test_size == TestSize.SMALL
            wrapper = self._create_patched_process_pool_executor() if guarded else original
            concurrent.futures.ProcessPoolExecutor = wrapper  # type: ignore[misc,assignment]

    def _do_deactivate(self) -> None:
        """Restore the original threading classes.

        Restores all original classes that were saved during activation.

        """
        original_thread = object.__getattribute__(self, '_original_thread_class')
        if original_thread is not None:
            threading.Thread = original_thread  # type: ignore[misc]

        original_executor_init = object.__getattribute__(self, '_original_thread_pool_executor_init')
        if original_executor_init is not None:
            _ThreadPoolExecutor.__init__ = original_executor_init  # type: ignore[method-assign]

        original_process_executor = object.__getattribute__(self, '_original_process_pool_executor')
        if original_process_executor is not None:
            concurrent.futures.ProcessPoolExecutor = original_process_executor  # type: ignore[misc]

    def _do_on_thread_creation(self, thread_type: str, test_nodeid: str) -> None:
        """Emit a pytest warning for thread creation in small tests.

        Strict mode warns too: threads are monitored, never blocked.

        Args:
            thread_type: The type of thread being created.
            test_nodeid: The pytest node ID of the test creating the thread.

        """
        if self.current_test_size == TestSize.SMALL and self.current_enforcement_mode != EnforcementMode.OFF:
            warning_msg = (
                f"Small test '{test_nodeid}' uses {thread_type}. "
                f'Small tests should be single-threaded for determinism. '
                f'Consider using @pytest.mark.medium if concurrency testing is required.'
            )
            warnings.warn(warning_msg, stacklevel=_stacklevel_of_thread_creator())

    def reset(self) -> None:
        """Reset monitor to initial state, restoring original threading classes.

        This is safe to call regardless of current state.

        """
        original_thread = object.__getattribute__(self, '_original_thread_class')
        if original_thread is not None:
            threading.Thread = original_thread  # type: ignore[misc]
            object.__setattr__(self, '_original_thread_class', None)

        original_executor_init = object.__getattribute__(self, '_original_thread_pool_executor_init')
        if original_executor_init is not None:
            _ThreadPoolExecutor.__init__ = original_executor_init  # type: ignore[method-assign]
            object.__setattr__(self, '_original_thread_pool_executor_init', None)

        original_process_executor = object.__getattribute__(self, '_original_process_pool_executor')
        if original_process_executor is not None:
            concurrent.futures.ProcessPoolExecutor = original_process_executor  # type: ignore[misc]
            object.__setattr__(self, '_original_process_pool_executor', None)

        super().reset()
        self.current_test_size = None
        self.current_enforcement_mode = None
        self.current_test_nodeid = ''

    def _create_patched_thread_class(self) -> type:
        """Create a Thread class that emits warnings on creation.

        Returns:
            A Thread subclass that monitors creation for small tests.

        Note:
            We use original_thread.__init__(self, ...) instead of super().__init__()
            because Timer calls Thread.__init__(self) where self is a Timer instance.
            Using super() without arguments would fail because the implicit class
            (MonitoringThread) doesn't match the instance (Timer).

        """
        monitor = self
        original_thread = object.__getattribute__(self, '_original_thread_class')

        class MonitoringThread(original_thread):  # type: ignore[valid-type,misc]
            """Thread wrapper that emits warnings for small tests."""

            def __init__(self, *args: object, **kwargs: object) -> None:
                """Initialize thread and emit warning if monitoring small tests."""
                if monitor.is_monitoring:
                    monitor._do_on_thread_creation('threading.Thread', monitor.current_test_nodeid)  # noqa: SLF001
                original_thread.__init__(self, *args, **kwargs)

        mark_wrapper(MonitoringThread, original_thread, self)
        return MonitoringThread

    def _create_patched_thread_pool_executor_init(self) -> Callable[..., None]:
        """Create a ThreadPoolExecutor initializer that emits warnings.

        The initializer is patched instead of the class so that executors are also
        seen when the class was imported before the test started.

        Returns:
            A replacement __init__ that monitors creation for small tests.

        """
        monitor = self
        original_init = object.__getattribute__(self, '_original_thread_pool_executor_init')

        def monitored_init(executor: object, *args: object, **kwargs: object) -> None:
            """Initialize executor and emit warning if monitoring small tests."""
            if monitor.is_monitoring:
                monitor._do_on_thread_creation(  # noqa: SLF001
                    'concurrent.futures.ThreadPoolExecutor', monitor.current_test_nodeid
                )
            original_init(executor, *args, **kwargs)

        return mark_wrapper(monitored_init, original_init, self)

    def _create_patched_process_pool_executor(self) -> type:
        """Create a ProcessPoolExecutor class that emits warnings on creation.

        Returns:
            A ProcessPoolExecutor subclass that monitors creation for small tests.

        """
        monitor = self
        original_executor = object.__getattribute__(self, '_original_process_pool_executor')

        class MonitoringProcessPoolExecutor(original_executor):  # type: ignore[valid-type,misc]
            """ProcessPoolExecutor wrapper that emits warnings for small tests."""

            def __init__(self, *args: object, **kwargs: object) -> None:
                """Initialize executor and emit warning if monitoring small tests."""
                if monitor.is_monitoring:
                    monitor._do_on_thread_creation(  # noqa: SLF001
                        'concurrent.futures.ProcessPoolExecutor', monitor.current_test_nodeid
                    )
                super().__init__(*args, **kwargs)

        mark_wrapper(MonitoringProcessPoolExecutor, original_executor, self)
        return MonitoringProcessPoolExecutor
