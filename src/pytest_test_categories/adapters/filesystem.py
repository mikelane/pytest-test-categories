"""Production filesystem blocker adapter using patching.

This module provides the production implementation of FilesystemBlockerPort that
actually intercepts filesystem operations by patching builtins.open, pathlib.Path,
os module functions, and shutil functions.

The FilesystemPatchingBlocker follows hexagonal architecture principles:
- Implements the FilesystemBlockerPort interface (port)
- Patches filesystem operations to intercept access attempts
- Raises FilesystemAccessViolationError on unauthorized access
- Restores original functions on deactivation

Example:
    >>> blocker = FilesystemPatchingBlocker()
    >>> try:
    ...     blocker.activate(TestSize.SMALL, EnforcementMode.STRICT, frozenset())
    ...     # Any open() call will now be intercepted
    ... finally:
    ...     blocker.deactivate()  # Restore original filesystem behavior

See Also:
    - FilesystemBlockerPort: The abstract interface in ports/filesystem.py
    - FakeFilesystemBlocker: Test adapter in adapters/fake_filesystem.py
    - SocketPatchingNetworkBlocker: Similar production adapter pattern for network

"""

from __future__ import annotations

import builtins
import os
import pathlib
import shutil
from functools import partial
from io import (
    BufferedRandom,
    BufferedReader,
    BufferedWriter,
    FileIO,
    TextIOWrapper,
)
from pathlib import Path
from types import ModuleType
from typing import (
    TYPE_CHECKING,
    Any,
)

from pydantic import (
    Field,
    PrivateAttr,
)

from pytest_test_categories.adapters.patching import Patches
from pytest_test_categories.adapters.worker_replacement import StdlibWorkerReplacement
from pytest_test_categories.exceptions import FilesystemAccessViolationError
from pytest_test_categories.ports.filesystem import (
    FilesystemBlockerPort,
    FilesystemOperation,
)
from pytest_test_categories.ports.network import (
    BlockerState,
    EnforcementMode,
)
from pytest_test_categories.types import TestSize

if TYPE_CHECKING:
    from collections.abc import Callable

OpenReturnType = TextIOWrapper | BufferedReader | BufferedWriter | BufferedRandom | FileIO

# Baselines captured at import time, before any filesystem virtualizer (e.g. pyfakefs)
# could have run. pyfakefs rebinds module-level globals in every already-imported
# module -- including this one -- to point at its own fake implementations. Plain
# strings (a class's __module__) and types.ModuleType identity survive that rebinding
# unaffected, which is why they make reliable baselines: comparing the *current*
# value of `pathlib.Path.__module__` against `_REAL_PATH_MODULE` at check time reveals
# whether pyfakefs (or a similar tool) has swapped this module's `pathlib` global for
# its own fake module.
_REAL_PATH_MODULE = pathlib.Path.__module__
_REAL_OPEN_MODULE = builtins.open.__module__


def _virtual_filesystem_is_active() -> bool:
    """Detect whether a third-party filesystem virtualizer already owns interception.

    pyfakefs (the tool this project's own docs recommend for hermetic small tests)
    works by rebinding the `pathlib`, `os`, and `shutil` globals in every already
    -imported module -- including this adapter module -- to its own fake
    implementations, and by replacing `builtins.open` globally. When that has
    happened, every filesystem operation a test performs is already purely
    in-memory: there is no real I/O for this blocker to guard against, and
    patching pyfakefs's own fake classes would only make this blocker intercept
    (and misreport as violations) operations that never touch the real filesystem.

    Returns:
        True if any of `pathlib.Path`, `builtins.open`, `os`, or `shutil` no longer
        match what was captured at import time, meaning a virtualizer has already
        replaced this module's interception points.

    """
    if pathlib.Path.__module__ != _REAL_PATH_MODULE:
        return True
    # A test may have deleted open, which leaves the other file functions to guard
    if hasattr(builtins, 'open') and builtins.open.__module__ != _REAL_OPEN_MODULE:
        return True
    if not isinstance(os, ModuleType):
        # mypy sees `os` as statically typed to the real module and considers this
        # branch unreachable, but that's exactly the runtime rebinding pyfakefs
        # performs -- the whole point of this check is to catch it.
        return True  # type: ignore[unreachable]
    return not isinstance(shutil, ModuleType)


_PATH_METHODS = {
    'read_text': FilesystemOperation.READ,
    'write_text': FilesystemOperation.WRITE,
    'read_bytes': FilesystemOperation.READ,
    'write_bytes': FilesystemOperation.WRITE,
    'unlink': FilesystemOperation.DELETE,
    'mkdir': FilesystemOperation.CREATE,
    'rmdir': FilesystemOperation.DELETE,
    'rename': FilesystemOperation.MODIFY,
    'replace': FilesystemOperation.MODIFY,
}
_OS_PATH_FUNCTIONS = {
    'remove': FilesystemOperation.DELETE,
    'unlink': FilesystemOperation.DELETE,
    'mkdir': FilesystemOperation.CREATE,
    'makedirs': FilesystemOperation.CREATE,
    'rmdir': FilesystemOperation.DELETE,
}


class FilesystemPatchingBlocker(FilesystemBlockerPort):
    """Production adapter that patches filesystem operations to block access.

    This adapter intercepts filesystem access by patching:
    - builtins.open
    - pathlib.Path methods (read_text, write_text, read_bytes, write_bytes, etc.)
    - os module functions (remove, mkdir, makedirs, etc.)
    - shutil functions (copy, move, rmtree, etc.)

    The patching is reversible - deactivate() restores the original functions.

    Attributes:
        state: Current blocker state (inherited from FilesystemBlockerPort).
        current_test_size: The test size set during activation.
        current_enforcement_mode: The enforcement mode set during activation.
        current_allowed_paths: The allowed paths set during activation.
        current_test_nodeid: The pytest node ID of the current test.

    Warning:
        This adapter modifies global state (builtins.open). Always use in a
        try/finally block or context manager to ensure cleanup.

    Example:
        >>> blocker = FilesystemPatchingBlocker()
        >>> try:
        ...     blocker.activate(TestSize.SMALL, EnforcementMode.STRICT, frozenset())
        ...     open('/etc/passwd', 'r')  # Raises FilesystemAccessViolationError
        ... finally:
        ...     blocker.deactivate()

    """

    current_test_size: TestSize | None = Field(default=None, description='Test size')
    current_enforcement_mode: EnforcementMode | None = Field(default=None, description='Enforcement mode')
    current_allowed_paths: frozenset[Path] = Field(default_factory=frozenset, description='Allowed paths')
    current_test_nodeid: str = Field(default='', description='Test node ID')
    _worker_replacement: StdlibWorkerReplacement = PrivateAttr(default_factory=StdlibWorkerReplacement)
    _patches: Patches = PrivateAttr()

    def model_post_init(self, context: object, /) -> None:  # noqa: ARG002
        """Initialize post-Pydantic setup."""
        self._patches = Patches(self)

    def _do_activate(
        self,
        test_size: TestSize,
        enforcement_mode: EnforcementMode,
        allowed_paths: frozenset[Path],
    ) -> None:
        """Install filesystem wrappers to intercept operations.

        Installs wrapper functions that intercept filesystem operations
        and check them against the test size restrictions.

        Args:
            test_size: The size category of the current test.
            enforcement_mode: How to handle violations.
            allowed_paths: Paths that are always allowed.

        """
        self.current_test_size = test_size
        self.current_enforcement_mode = enforcement_mode
        self.current_allowed_paths = allowed_paths
        self._worker_replacement.remember_running_threads()

        if _virtual_filesystem_is_active():
            # A virtualizer already owns interception; installing patches here would
            # wrap its fake classes instead of the real filesystem (see module
            # docstring on _virtual_filesystem_is_active for why).
            return

        self._patches.install(builtins, 'open', self._create_patched_open)
        self._patches.install(pathlib.Path, 'open', self._create_patched_path_open)
        for name, operation in _PATH_METHODS.items():
            create = partial(self._create_patched_path_method, operation=operation)
            self._patches.install(pathlib.Path, name, create)
        for name, operation in _OS_PATH_FUNCTIONS.items():
            self._patches.install(os, name, partial(self._create_patched_os_function, operation=operation))
        for name in ('rename', 'replace'):
            self._patches.install(os, name, self._create_patched_os_rename)
        for name in ('copy', 'copy2', 'copytree', 'move'):
            self._patches.install(shutil, name, self._create_patched_shutil_copy)
        self._patches.install(shutil, 'rmtree', self._create_patched_shutil_rmtree)

    def _do_deactivate(self) -> None:
        """Restore the original filesystem functions."""
        self._patches.restore()

    def _do_check_access_allowed(self, path: Path, operation: FilesystemOperation) -> bool:  # noqa: ARG002
        """Check if filesystem access to path is allowed by test size rules.

        Rules applied:
        - SMALL: Block ALL filesystem access (no exceptions, no escape hatches)
        - MEDIUM/LARGE/XLARGE: Allow all filesystem access

        Small tests must be pure - no I/O of any kind. If a test needs filesystem
        access, it should use @pytest.mark.medium or mock with pyfakefs/io.StringIO.

        A pool that predates the test is also allowed to replace its workers,
        which writes to the pipes of the new process.

        Args:
            path: The target path (resolved to absolute).
            operation: The type of filesystem operation.

        Returns:
            True if the access is allowed, False if it should be blocked.

        """
        if self.state != BlockerState.ACTIVE:
            # Reached through a wrapper kept past deactivation, e.g. during teardown
            return True
        if self._worker_replacement.is_happening_here():
            # A violation here would kill the pool's management thread instead of failing the test.
            return True
        if _virtual_filesystem_is_active():
            # No real I/O can occur once a virtualizer (e.g. pyfakefs) is active,
            # even if it started mid-test (e.g. `with Patcher():`) after this
            # blocker's own wrappers were already installed. There is no
            # hermeticity violation to report.
            return True
        # BREAKING: No paths are allowed for small tests - strict hermeticity
        return self.current_test_size != TestSize.SMALL

    def _do_on_violation(
        self,
        path: Path,
        operation: FilesystemOperation,
        test_nodeid: str,
    ) -> None:
        """Handle a filesystem access violation based on enforcement mode.

        Behavior:
        - STRICT: Record violation and raise FilesystemAccessViolationError
        - WARN: Record violation, allow operation to proceed
        - OFF: Do nothing

        Args:
            path: The attempted path.
            operation: The attempted operation type.
            test_nodeid: The pytest node ID of the violating test.

        Raises:
            FilesystemAccessViolationError: If enforcement mode is STRICT.

        """
        is_strict = self.current_enforcement_mode == EnforcementMode.STRICT
        details = f'Attempted {operation.value} on filesystem path: {path}'

        # Record violation via callback if set
        if self.violation_callback is not None:
            callback = self.violation_callback
            if callable(callback):
                callback('filesystem', test_nodeid, details, failed=is_strict)

        if is_strict:
            raise FilesystemAccessViolationError(
                test_size=self.current_test_size,  # type: ignore[arg-type]
                test_nodeid=test_nodeid,
                path=path,
                operation=operation,
            )

    def reset(self) -> None:
        """Reset blocker to initial state, restoring original filesystem functions.

        This is safe to call regardless of current state.

        """
        self._patches.restore()

        super().reset()
        self.current_test_size = None
        self.current_enforcement_mode = None
        self.current_allowed_paths = frozenset()
        self.current_test_nodeid = ''

    def _create_patched_path_method(
        self,
        original: Callable[..., Any],
        operation: FilesystemOperation,
    ) -> Callable[..., Any]:
        """Create a patched pathlib.Path method.

        Args:
            original: The original unbound method.
            operation: The filesystem operation type.

        Returns:
            A wrapper function that checks permissions before delegating.

        """
        blocker = self

        def patched_method(self_path: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            path = Path(self_path)
            if not blocker._do_check_access_allowed(path, operation):  # noqa: SLF001
                blocker._do_on_violation(path, operation, blocker.current_test_nodeid)  # noqa: SLF001
            return original(self_path, *args, **kwargs)

        return patched_method

    def _create_patched_path_open(
        self,
        original: Callable[..., OpenReturnType],
    ) -> Callable[..., OpenReturnType]:
        """Create a patched Path.open() method.

        Args:
            original: The original Path.open method.

        Returns:
            A wrapper that checks permissions before delegating.

        """
        blocker = self

        def patched_open(
            self_path: Path,
            mode: str = 'r',
            *args: Any,  # noqa: ANN401
            **kwargs: Any,  # noqa: ANN401
        ) -> OpenReturnType:
            path = Path(self_path)
            operation = blocker._determine_operation_from_mode(mode)  # noqa: SLF001
            if not blocker._do_check_access_allowed(path, operation):  # noqa: SLF001
                blocker._do_on_violation(path, operation, blocker.current_test_nodeid)  # noqa: SLF001
            return original(self_path, mode, *args, **kwargs)

        return patched_open

    def _create_patched_os_function(
        self,
        original: Callable[..., None],
        operation: FilesystemOperation,
    ) -> Callable[..., None]:
        """Create a patched os module function.

        Args:
            original: The original os module function.
            operation: The filesystem operation type.

        Returns:
            A wrapper that checks permissions before delegating.

        """
        blocker = self

        def patched_func(path: str | Path, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
            path_obj = Path(path) if isinstance(path, str) else path
            if not blocker._do_check_access_allowed(path_obj, operation):  # noqa: SLF001
                blocker._do_on_violation(path_obj, operation, blocker.current_test_nodeid)  # noqa: SLF001
            return original(path, *args, **kwargs)

        return patched_func

    def _create_patched_os_rename(
        self,
        original: Callable[..., None],
    ) -> Callable[..., None]:
        """Create a patched os.rename/replace function.

        Args:
            original: The original os.rename or os.replace function.

        Returns:
            A wrapper that checks permissions before delegating.

        """
        blocker = self

        def patched_rename(src: str | Path, dst: str | Path, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
            src_path = Path(src) if isinstance(src, str) else src
            if not blocker._do_check_access_allowed(src_path, FilesystemOperation.MODIFY):  # noqa: SLF001
                blocker._do_on_violation(  # noqa: SLF001
                    src_path, FilesystemOperation.MODIFY, blocker.current_test_nodeid
                )
            return original(src, dst, *args, **kwargs)

        return patched_rename

    def _create_patched_shutil_copy(
        self,
        original: Callable[..., str],
    ) -> Callable[..., str]:
        """Create a patched shutil copy/move function.

        Args:
            original: The original shutil function.

        Returns:
            A wrapper that checks permissions before delegating.

        """
        blocker = self

        def patched_copy(src: str | Path, dst: str | Path, *args: Any, **kwargs: Any) -> str:  # noqa: ANN401
            src_path = Path(src) if isinstance(src, str) else src
            if not blocker._do_check_access_allowed(src_path, FilesystemOperation.READ):  # noqa: SLF001
                blocker._do_on_violation(  # noqa: SLF001
                    src_path, FilesystemOperation.READ, blocker.current_test_nodeid
                )
            return original(src, dst, *args, **kwargs)

        return patched_copy

    def _create_patched_shutil_rmtree(
        self,
        original: Callable[..., None],
    ) -> Callable[..., None]:
        """Create a patched shutil.rmtree function.

        Args:
            original: The original shutil.rmtree function.

        Returns:
            A wrapper that checks permissions before delegating.

        """
        blocker = self

        def patched_rmtree(path: str | Path, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
            path_obj = Path(path) if isinstance(path, str) else path
            if not blocker._do_check_access_allowed(path_obj, FilesystemOperation.DELETE):  # noqa: SLF001
                blocker._do_on_violation(  # noqa: SLF001
                    path_obj, FilesystemOperation.DELETE, blocker.current_test_nodeid
                )
            return original(path, *args, **kwargs)

        return patched_rmtree

    def _create_patched_open(
        self,
        original_open: Callable[..., OpenReturnType],
    ) -> Callable[..., OpenReturnType]:
        """Create a wrapper for builtins.open that intercepts file access.

        Returns:
            A wrapper function that checks permissions before delegating to real open.

        """
        blocker = self

        def patched_open(
            file: str | Path,
            mode: str = 'r',
            *args: Any,  # noqa: ANN401
            **kwargs: Any,  # noqa: ANN401
        ) -> OpenReturnType:
            """Check filesystem access permissions before opening file.

            Args:
                file: The file path to open.
                mode: The file mode (r, w, a, x, etc.).
                *args: Additional positional arguments for open().
                **kwargs: Additional keyword arguments for open().

            Returns:
                A file object if access is allowed.

            Raises:
                FilesystemAccessViolationError: If access is not allowed
                    and enforcement mode is STRICT.

            """
            path = Path(file) if isinstance(file, str) else file
            operation = blocker._determine_operation_from_mode(mode)  # noqa: SLF001

            if not blocker._do_check_access_allowed(path, operation):  # noqa: SLF001
                blocker._do_on_violation(path, operation, blocker.current_test_nodeid)  # noqa: SLF001

            return original_open(file, mode, *args, **kwargs)

        # builtins.open is the interception point itself, not an attribute holder
        # like pathlib.Path or the os/shutil modules, so replacing it replaces the
        # very object _virtual_filesystem_is_active() inspects. Without this, our
        # own patched_open (defined in this module) would make that check see a
        # "foreign" __module__ and mistake our own instrumentation for a virtual
        # filesystem on every subsequent access check. Reporting the wrapped
        # function's real module keeps the check honest about what actually
        # replaced builtins.open.
        patched_open.__module__ = original_open.__module__

        return patched_open

    @staticmethod
    def _determine_operation_from_mode(mode: str) -> FilesystemOperation:
        """Determine the filesystem operation type from open() mode.

        Args:
            mode: The file mode string (r, w, a, x, etc.).

        Returns:
            The corresponding FilesystemOperation.

        """
        if 'x' in mode:
            return FilesystemOperation.CREATE
        if 'w' in mode or 'a' in mode:
            return FilesystemOperation.WRITE
        return FilesystemOperation.READ
