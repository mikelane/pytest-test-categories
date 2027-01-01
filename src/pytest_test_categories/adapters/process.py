"""Production process blocker adapter using patching.

This module provides the production implementation of ProcessBlockerPort that
actually intercepts process spawning by patching subprocess and os modules.

The SubprocessPatchingBlocker follows hexagonal architecture principles:
- Implements the ProcessBlockerPort interface (port)
- Patches subprocess and os functions to intercept spawn attempts
- Raises SubprocessViolationError on unauthorized spawns
- Restores original functions on deactivation

Intercepted Entry Points:
- subprocess.Popen (and all subprocess convenience functions)
- subprocess.run
- subprocess.call
- subprocess.check_call
- subprocess.check_output
- os.system
- os.popen
- multiprocessing workers, through BaseProcess.start (Process, Pool,
  ProcessPoolExecutor and Manager in every start method)
- os.exec* (execl, execle, execlp, execlpe, execv, execve, execvp, execvpe)
- os.spawn* (spawnl, spawnle, spawnlp, spawnlpe, spawnv, spawnve, spawnvp,
  spawnvpe), where the platform provides them

In WARN mode an os.exec* call is recorded and then proceeds, so it still replaces
the pytest process and the recorded warning is lost with it. Only STRICT mode
keeps the test run alive.

A forked child inherits the patches but is never blocked. A reference taken
before activation (``from os import execv``) is not intercepted. Neither are
os.posix_spawn and os.fork.

Example:
    >>> blocker = SubprocessPatchingBlocker()
    >>> try:
    ...     blocker.activate(TestSize.SMALL, EnforcementMode.STRICT)
    ...     subprocess.run(['echo', 'hello'])  # Raises SubprocessViolationError
    ... finally:
    ...     blocker.deactivate()  # Restore original subprocess behavior

See Also:
    - ProcessBlockerPort: The abstract interface in ports/process.py
    - FakeProcessBlocker: Test adapter in adapters/fake_process.py
    - SocketPatchingNetworkBlocker: Similar production adapter pattern for network

"""

from __future__ import annotations

import inspect
import operator
import os
import subprocess
import threading
from contextlib import contextmanager
from multiprocessing.process import BaseProcess
from typing import (
    TYPE_CHECKING,
    Any,
    SupportsIndex,
)

from pydantic import (
    Field,
    PrivateAttr,
)

from pytest_test_categories.adapters.patching import (
    mark_wrapper,
    patchable_original,
)
from pytest_test_categories.adapters.worker_replacement import StdlibWorkerReplacement
from pytest_test_categories.exceptions import SubprocessViolationError
from pytest_test_categories.ports.network import (
    BlockerState,
    EnforcementMode,
)
from pytest_test_categories.ports.process import ProcessBlockerPort
from pytest_test_categories.types import TestSize

if TYPE_CHECKING:
    from collections.abc import (
        Callable,
        Iterator,
    )

# Bound at import so that a test mocking os.getpid cannot pass itself off as a forked child
_getpid = os.getpid
_fsdecode = os.fsdecode
_index = operator.index

_EXEC_FUNCTIONS = ('execl', 'execle', 'execlp', 'execlpe', 'execv', 'execve', 'execvp', 'execvpe')
_SPAWN_FUNCTIONS = ('spawnl', 'spawnle', 'spawnlp', 'spawnlpe', 'spawnv', 'spawnve', 'spawnvp', 'spawnvpe')


OS_SIGNATURES = {
    name: inspect.signature(getattr(os, name)) for name in (*_EXEC_FUNCTIONS, *_SPAWN_FUNCTIONS) if hasattr(os, name)
}


# The others raise or start nothing when given a file descriptor
_DESCRIPTOR_FUNCTIONS = ('execle', 'execve', 'spawnle', 'spawnve')


def _describe_os_call(
    name: str,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> tuple[str, tuple[str, ...]] | None:
    """Extract the executable and its arguments from an os.exec* or os.spawn* call.

    Returns None for a call the function would reject with a TypeError, which is
    left for it to report. A call without any operands is still described, by the
    function's name. The first argument is the program's own name, so it is not
    reported.
    """
    if not (args or kwargs):
        return name, ()
    try:
        operands = OS_SIGNATURES[name].bind(*args, **kwargs).arguments
    except TypeError:
        return None
    file = operands.get('path', operands.get('file'))
    argv = operands.get('argv', operands.get('args', ()))
    variant = name.removeprefix('exec').removeprefix('spawn')
    if variant.startswith('l') and variant.endswith('e'):
        argv = argv[:-1]
    if not isinstance(argv, list | tuple) or not all(isinstance(arg, str | bytes | os.PathLike) for arg in argv):
        return None
    arguments = tuple(_fsdecode(arg) for arg in argv[1:])
    if isinstance(file, str | bytes | os.PathLike):
        return _fsdecode(file), arguments
    descriptor = _descriptor_number(file) if name in _DESCRIPTOR_FUNCTIONS else None
    return None if descriptor is None else (str(descriptor), arguments)


def _descriptor_number(file: object) -> int | None:
    if not isinstance(file, SupportsIndex):
        return None
    try:
        return _index(file)
    except TypeError:
        return None


# Captured at import, before any test can have mocked them
REAL_OS_FUNCTIONS: dict[str, Callable[..., Any]] = {name: getattr(os, name) for name in OS_SIGNATURES}
REAL_PROCESS_START: Callable[..., None] = BaseProcess.start


class SubprocessPatchingBlocker(ProcessBlockerPort):
    """Production adapter that patches subprocess/os to block process spawning.

    This adapter intercepts process spawning by patching:
    - subprocess.Popen (base class for all subprocess operations)
    - subprocess.run, call, check_call, check_output
    - os.system, os.popen
    - os.spawn* family
    - os.exec* family
    - multiprocessing's BaseProcess.start, which covers Process and its
      subclasses in every start method, Pool, ProcessPoolExecutor and Manager

    The patching is reversible - deactivate() restores the original functions.

    Attributes:
        state: Current blocker state (inherited from ProcessBlockerPort).
        current_test_size: The test size set during activation.
        current_enforcement_mode: The enforcement mode set during activation.
        current_test_nodeid: The pytest node ID of the current test.

    Warning:
        This adapter modifies global state (subprocess, os modules). Always use
        in a try/finally block or context manager to ensure cleanup.

    Example:
        >>> blocker = SubprocessPatchingBlocker()
        >>> try:
        ...     blocker.activate(TestSize.SMALL, EnforcementMode.STRICT)
        ...     subprocess.run(['ls'])  # Raises SubprocessViolationError
        ... finally:
        ...     blocker.deactivate()

    """

    current_test_size: TestSize | None = Field(default=None, description='Test size')
    current_enforcement_mode: EnforcementMode | None = Field(default=None, description='Enforcement mode')
    current_test_nodeid: str = Field(default='', description='Test node ID')
    _worker_replacement: StdlibWorkerReplacement = PrivateAttr(default_factory=StdlibWorkerReplacement)

    def model_post_init(self, context: object, /) -> None:  # noqa: ARG002
        """Initialize post-Pydantic setup, storing references to original functions."""
        object.__setattr__(self, '_original_popen', None)
        object.__setattr__(self, '_original_run', None)
        object.__setattr__(self, '_original_call', None)
        object.__setattr__(self, '_original_check_call', None)
        object.__setattr__(self, '_original_check_output', None)
        object.__setattr__(self, '_original_os_system', None)
        object.__setattr__(self, '_original_os_popen', None)
        object.__setattr__(self, '_original_process_start', None)
        object.__setattr__(self, '_original_os_process_functions', {})
        object.__setattr__(self, '_activation_pid', None)
        object.__setattr__(self, '_delegation', threading.local())

    def _do_activate(self, test_size: TestSize, enforcement_mode: EnforcementMode) -> None:
        """Install subprocess/os wrappers to intercept process spawns.

        Installs wrapper functions that intercept process spawn attempts
        and check them against the test size restrictions.

        Args:
            test_size: The size category of the current test.
            enforcement_mode: How to handle violations.

        """
        self.current_test_size = test_size
        self.current_enforcement_mode = enforcement_mode
        self._worker_replacement.remember_running_threads()

        # Store originals
        object.__setattr__(self, '_original_popen', subprocess.Popen)
        object.__setattr__(self, '_original_run', subprocess.run)
        object.__setattr__(self, '_original_call', subprocess.call)
        object.__setattr__(self, '_original_check_call', subprocess.check_call)
        object.__setattr__(self, '_original_check_output', subprocess.check_output)
        object.__setattr__(self, '_original_os_system', os.system)
        object.__setattr__(self, '_original_os_popen', os.popen)
        object.__setattr__(self, '_original_process_start', patchable_original(BaseProcess.start, REAL_PROCESS_START))

        # Install patches
        subprocess.Popen = self._create_patched_popen()  # type: ignore[misc,assignment]
        subprocess.run = self._create_patched_run()
        subprocess.call = self._create_patched_call()
        subprocess.check_call = self._create_patched_check_call()
        subprocess.check_output = self._create_patched_check_output()  # type: ignore[assignment]
        os.system = self._create_patched_os_system()  # type: ignore[assignment]
        os.popen = self._create_patched_os_popen()
        self._patch_process_start()
        self._patch_os_process_functions()

    def _patch_process_start(self) -> None:
        original = object.__getattribute__(self, '_original_process_start')
        if original is not None:
            guarded = self.current_test_size == TestSize.SMALL
            BaseProcess.start = self._create_patched_process_start() if guarded else original  # type: ignore[method-assign]

    def _patch_os_process_functions(self) -> None:
        """Wrap every os.exec* and os.spawn* function this platform provides."""
        originals = {
            name: original
            for name, real in REAL_OS_FUNCTIONS.items()
            if hasattr(os, name) and (original := patchable_original(getattr(os, name), real)) is not None
        }
        object.__setattr__(self, '_original_os_process_functions', originals)
        object.__setattr__(self, '_activation_pid', _getpid())
        guarded = self.current_test_size == TestSize.SMALL
        for name, original in originals.items():
            setattr(os, name, self._create_patched_os_process_function(name, original) if guarded else original)

    def _do_deactivate(self) -> None:
        """Restore the original subprocess/os functions.

        Restores all the original functions that were saved during activation.

        """
        self._restore_originals()

    def _restore_originals(self) -> None:
        """Restore all original functions from stored references."""
        original_popen = object.__getattribute__(self, '_original_popen')
        if original_popen is not None:
            subprocess.Popen = original_popen  # type: ignore[misc]

        original_run = object.__getattribute__(self, '_original_run')
        if original_run is not None:
            subprocess.run = original_run

        original_call = object.__getattribute__(self, '_original_call')
        if original_call is not None:
            subprocess.call = original_call

        original_check_call = object.__getattribute__(self, '_original_check_call')
        if original_check_call is not None:
            subprocess.check_call = original_check_call

        original_check_output = object.__getattribute__(self, '_original_check_output')
        if original_check_output is not None:
            subprocess.check_output = original_check_output

        original_os_system = object.__getattribute__(self, '_original_os_system')
        if original_os_system is not None:
            os.system = original_os_system

        original_os_popen = object.__getattribute__(self, '_original_os_popen')
        if original_os_popen is not None:
            os.popen = original_os_popen

        original_process_start = object.__getattribute__(self, '_original_process_start')
        if original_process_start is not None:
            BaseProcess.start = original_process_start  # type: ignore[method-assign]

        for name, original in object.__getattribute__(self, '_original_os_process_functions').items():
            setattr(os, name, original)

    def _do_check_spawn_allowed(self, command: str, args: tuple[str, ...]) -> bool:  # noqa: ARG002
        """Check if process spawn is allowed by test size rules.

        Rules applied:
        - SMALL: Block all process spawning
        - MEDIUM/LARGE/XLARGE: Allow all process spawning

        Args:
            command: The command or executable to spawn.
            args: Arguments to pass to the command.

        Returns:
            True if the spawn is allowed, False if it should be blocked.

        """
        return self.current_test_size != TestSize.SMALL

    def _do_on_violation(
        self,
        command: str,
        args: tuple[str, ...],
        test_nodeid: str,
        method: str,
    ) -> None:
        """Handle a process spawn violation based on enforcement mode.

        Behavior:
        - STRICT: Record violation and raise SubprocessViolationError
        - WARN: Record violation, allow spawn to proceed
        - OFF: Do nothing

        Args:
            command: The attempted command.
            args: The attempted arguments.
            test_nodeid: The pytest node ID of the violating test.
            method: The spawn method used.

        Raises:
            SubprocessViolationError: If enforcement mode is STRICT.

        """
        is_strict = self.current_enforcement_mode == EnforcementMode.STRICT
        args_str = ' '.join(args) if args else ''
        details = f'Attempted subprocess via {method}: {command} {args_str}'.strip()

        # Record violation via callback if set
        if self.violation_callback is not None:
            callback = self.violation_callback
            if callable(callback):
                callback('process', test_nodeid, details, failed=is_strict)

        if is_strict:
            raise SubprocessViolationError(
                test_size=self.current_test_size,  # type: ignore[arg-type]
                test_nodeid=test_nodeid,
                command=command,
                command_args=args,
                method=method,
            )

    def reset(self) -> None:
        """Reset blocker to initial state, restoring original functions.

        This is safe to call regardless of current state.

        """
        self._restore_originals()

        # Clear stored references
        object.__setattr__(self, '_original_popen', None)
        object.__setattr__(self, '_original_run', None)
        object.__setattr__(self, '_original_call', None)
        object.__setattr__(self, '_original_check_call', None)
        object.__setattr__(self, '_original_check_output', None)
        object.__setattr__(self, '_original_os_system', None)
        object.__setattr__(self, '_original_os_popen', None)
        object.__setattr__(self, '_original_process_start', None)
        object.__setattr__(self, '_original_os_process_functions', {})

        super().reset()
        self.current_test_size = None
        self.current_enforcement_mode = None
        self.current_test_nodeid = ''

    def _extract_command_and_args(self, args_input: Any) -> tuple[str, tuple[str, ...]]:  # noqa: ANN401
        """Extract command and args from various input formats.

        Args:
            args_input: The args parameter from subprocess calls (str, list, tuple).

        Returns:
            Tuple of (command, args).

        """
        if isinstance(args_input, str):
            return args_input, ()
        if isinstance(args_input, (list, tuple)) and args_input:
            return str(args_input[0]), tuple(str(a) for a in args_input[1:])
        return str(args_input), ()

    def _create_patched_popen(self) -> type:
        """Create a Popen wrapper that intercepts process spawns.

        Returns:
            A Popen subclass that checks permissions before spawning.

        """
        blocker = self
        original_popen = object.__getattribute__(self, '_original_popen')

        class BlockingPopen(original_popen):  # type: ignore[valid-type,misc]
            """Popen wrapper that enforces process blocking rules."""

            def __init__(
                self,
                args: Any,  # noqa: ANN401
                *pargs: Any,  # noqa: ANN401
                **kwargs: Any,  # noqa: ANN401
            ) -> None:
                """Check permissions then delegate to actual Popen."""
                command, cmd_args = blocker._extract_command_and_args(args)  # noqa: SLF001

                if not blocker._do_check_spawn_allowed(command, cmd_args):  # noqa: SLF001
                    blocker._do_on_violation(  # noqa: SLF001
                        command, cmd_args, blocker.current_test_nodeid, 'subprocess.Popen'
                    )

                super().__init__(args, *pargs, **kwargs)

        return BlockingPopen

    def _create_patched_run(self) -> Callable[..., subprocess.CompletedProcess[Any]]:
        """Create a subprocess.run wrapper that intercepts process spawns.

        Returns:
            A wrapper function that checks permissions before running.

        """
        blocker = self
        original_run = object.__getattribute__(self, '_original_run')

        def patched_run(
            args: Any,  # noqa: ANN401
            *pargs: Any,  # noqa: ANN401
            **kwargs: Any,  # noqa: ANN401
        ) -> subprocess.CompletedProcess[Any]:
            """Check permissions then delegate to actual run."""
            command, cmd_args = blocker._extract_command_and_args(args)  # noqa: SLF001

            if not blocker._do_check_spawn_allowed(command, cmd_args):  # noqa: SLF001
                blocker._do_on_violation(  # noqa: SLF001
                    command, cmd_args, blocker.current_test_nodeid, 'subprocess.run'
                )

            return original_run(args, *pargs, **kwargs)  # type: ignore[no-any-return]

        return patched_run

    def _create_patched_call(self) -> Callable[..., int]:
        """Create a subprocess.call wrapper that intercepts process spawns.

        Returns:
            A wrapper function that checks permissions before calling.

        """
        blocker = self
        original_call = object.__getattribute__(self, '_original_call')

        def patched_call(
            args: Any,  # noqa: ANN401
            *pargs: Any,  # noqa: ANN401
            **kwargs: Any,  # noqa: ANN401
        ) -> int:
            """Check permissions then delegate to actual call."""
            command, cmd_args = blocker._extract_command_and_args(args)  # noqa: SLF001

            if not blocker._do_check_spawn_allowed(command, cmd_args):  # noqa: SLF001
                blocker._do_on_violation(  # noqa: SLF001
                    command, cmd_args, blocker.current_test_nodeid, 'subprocess.call'
                )

            return original_call(args, *pargs, **kwargs)  # type: ignore[no-any-return]

        return patched_call

    def _create_patched_check_call(self) -> Callable[..., int]:
        """Create a subprocess.check_call wrapper that intercepts process spawns.

        Returns:
            A wrapper function that checks permissions before calling.

        """
        blocker = self
        original_check_call = object.__getattribute__(self, '_original_check_call')

        def patched_check_call(
            args: Any,  # noqa: ANN401
            *pargs: Any,  # noqa: ANN401
            **kwargs: Any,  # noqa: ANN401
        ) -> int:
            """Check permissions then delegate to actual check_call."""
            command, cmd_args = blocker._extract_command_and_args(args)  # noqa: SLF001

            if not blocker._do_check_spawn_allowed(command, cmd_args):  # noqa: SLF001
                blocker._do_on_violation(  # noqa: SLF001
                    command, cmd_args, blocker.current_test_nodeid, 'subprocess.check_call'
                )

            return original_check_call(args, *pargs, **kwargs)  # type: ignore[no-any-return]

        return patched_check_call

    def _create_patched_check_output(self) -> Callable[..., bytes]:
        """Create a subprocess.check_output wrapper that intercepts process spawns.

        Returns:
            A wrapper function that checks permissions before calling.

        """
        blocker = self
        original_check_output = object.__getattribute__(self, '_original_check_output')

        def patched_check_output(
            args: Any,  # noqa: ANN401
            *pargs: Any,  # noqa: ANN401
            **kwargs: Any,  # noqa: ANN401
        ) -> bytes:
            """Check permissions then delegate to actual check_output."""
            command, cmd_args = blocker._extract_command_and_args(args)  # noqa: SLF001

            if not blocker._do_check_spawn_allowed(command, cmd_args):  # noqa: SLF001
                blocker._do_on_violation(  # noqa: SLF001
                    command, cmd_args, blocker.current_test_nodeid, 'subprocess.check_output'
                )

            return original_check_output(args, *pargs, **kwargs)  # type: ignore[no-any-return]

        return patched_check_output

    def _create_patched_os_system(self) -> Callable[[str], int]:
        """Create an os.system wrapper that intercepts process spawns.

        Returns:
            A wrapper function that checks permissions before calling.

        """
        blocker = self
        original_os_system = object.__getattribute__(self, '_original_os_system')

        def patched_os_system(command: str) -> int:
            """Check permissions then delegate to actual os.system."""
            if not blocker._do_check_spawn_allowed(command, ()):  # noqa: SLF001
                blocker._do_on_violation(  # noqa: SLF001
                    command, (), blocker.current_test_nodeid, 'os.system'
                )

            return original_os_system(command)  # type: ignore[no-any-return]

        return patched_os_system

    def _create_patched_os_popen(self) -> Callable[..., Any]:
        """Create an os.popen wrapper that intercepts process spawns.

        Returns:
            A wrapper function that checks permissions before calling.

        """
        blocker = self
        original_os_popen = object.__getattribute__(self, '_original_os_popen')

        def patched_os_popen(
            cmd: str,
            *pargs: Any,  # noqa: ANN401
            **kwargs: Any,  # noqa: ANN401
        ) -> Any:  # noqa: ANN401
            """Check permissions then delegate to actual os.popen."""
            if not blocker._do_check_spawn_allowed(cmd, ()):  # noqa: SLF001
                blocker._do_on_violation(  # noqa: SLF001
                    cmd, (), blocker.current_test_nodeid, 'os.popen'
                )

            return original_os_popen(cmd, *pargs, **kwargs)

        return patched_os_popen

    def _guards_this_process(self) -> bool:
        """Check that the blocker is active and this is the process that activated it.

        A forked child inherits the patches, and raising there would unwind it into
        a second copy of the pytest run. A test that mocks a patched function can
        also leave a wrapper behind after deactivation.

        """
        activation_pid = object.__getattribute__(self, '_activation_pid')
        return self.state == BlockerState.ACTIVE and _getpid() == activation_pid

    def _must_pass_through(self) -> bool:
        """Check whether an os.exec* or os.spawn* call was already handled or is not guarded.

        The os module builds these functions on top of one another, so a call
        made while delegating is part of one already checked.

        """
        delegation = object.__getattribute__(self, '_delegation')
        return not self._guards_this_process() or getattr(delegation, 'active', False)

    @contextmanager
    def _delegating(self) -> Iterator[None]:
        """Mark this thread as running an original os function."""
        delegation = object.__getattribute__(self, '_delegation')
        delegation.active = True
        try:
            yield
        finally:
            delegation.active = False

    def _create_patched_os_process_function(
        self,
        name: str,
        original: Callable[..., Any],
    ) -> Callable[..., Any]:
        """Create an os.exec* or os.spawn* wrapper that intercepts process spawns.

        Returns:
            A wrapper function that checks permissions before calling.

        """
        blocker = self

        def patched_os_process_function(
            *args: Any,  # noqa: ANN401
            **kwargs: Any,  # noqa: ANN401
        ) -> Any:  # noqa: ANN401
            """Check permissions then delegate to the actual os function."""
            if blocker._must_pass_through():  # noqa: SLF001
                return original(*args, **kwargs)

            description = _describe_os_call(name, args, kwargs)

            if description is not None and not blocker._do_check_spawn_allowed(*description):  # noqa: SLF001
                blocker._do_on_violation(  # noqa: SLF001
                    *description, blocker.current_test_nodeid, f'os.{name}'
                )

            with blocker._delegating():  # noqa: SLF001
                return original(*args, **kwargs)

        return mark_wrapper(patched_os_process_function, original, self)

    def _create_patched_process_start(self) -> Callable[..., None]:
        """Create a BaseProcess.start wrapper that intercepts worker processes.

        Returns:
            A replacement start that checks permissions before starting.

        """
        blocker = self
        original_start = object.__getattribute__(self, '_original_process_start')

        def patched_start(process: BaseProcess) -> None:
            """Check permissions then delegate to actual start."""
            if blocker._guards_this_process() and not blocker._worker_replacement.is_happening_here():  # noqa: SLF001
                blocker._check_process_start(process)  # noqa: SLF001
            original_start(process)

        return mark_wrapper(patched_start, original_start, self)

    def _check_process_start(self, process: BaseProcess) -> None:
        target = getattr(process, '_target', None)
        name = getattr(target, '__name__', str(target)) if target else type(process).__name__

        if not self._do_check_spawn_allowed(name, ()):
            self._do_on_violation(name, (), self.current_test_nodeid, 'multiprocessing.Process')
