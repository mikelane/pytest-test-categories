"""Recognize the standard library replacing a worker of a pool that predates the test.

``multiprocessing.Pool`` and ``ProcessPoolExecutor`` replace workers from a thread of
their own. A violation raised there cannot fail a test: it kills that thread, and
shutting the pool down then waits for it forever.

"""

from __future__ import annotations

import sys
import threading
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import process as executor_process
from multiprocessing.pool import Pool
from typing import TYPE_CHECKING
from weakref import ref

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import CodeType

_Function = tuple[object, str]


def code_pairs(*calls: tuple[_Function, _Function]) -> frozenset[tuple[CodeType, CodeType]]:
    """Return the code of each (callee, caller) pair where this Python's caller makes that call."""
    pairs = ((_code_of(callee), _code_of(caller), callee[1]) for callee, caller in calls)
    return frozenset(
        (callee, caller) for callee, caller, name in pairs if callee and caller and name in caller.co_names
    )


def _code_of(function: _Function) -> CodeType | None:
    owner, name = function
    return getattr(getattr(owner, name, None), '__code__', None)


# Bound at import: a test may mock these, and the check runs while its mocks are in place
_getframe = sys._getframe  # noqa: SLF001
_get_ident = threading.get_ident
_is_alive = threading.Thread.is_alive
# Stands in for a thread that threading did not start, and never reports that it finished
_DummyThread = threading._DummyThread  # noqa: SLF001
_running_threads = threading.enumerate

_executor_manager = getattr(executor_process, '_ExecutorManagerThread', None)

REPLACEMENT_CALLS = code_pairs(
    ((Pool, '_maintain_pool'), (Pool, '_handle_workers')),
    ((_executor_manager, '_replace_dead_worker'), (_executor_manager, 'run')),
    ((ProcessPoolExecutor, '_replace_dead_worker'), (_executor_manager, 'run')),
    ((ProcessPoolExecutor, '_adjust_process_count'), (_executor_manager, 'run')),
)


class StdlibWorkerReplacement:
    """Tell whether the current call comes from a pool replacing one of its workers."""

    def __init__(
        self,
        calls: frozenset[tuple[CodeType, CodeType]] = REPLACEMENT_CALLS,
        current_ident: Callable[[], int | None] = _get_ident,
    ) -> None:
        """Start out knowing no thread, so nothing passes until ``remember_running_threads``.

        Args:
            calls: The (callee, caller) pairs that make up a replacement.
            current_ident: Tells which thread is asking.

        """
        self._calls = calls
        self._current_ident = current_ident
        self._threads: dict[int | None, ref[threading.Thread]] = {}

    def remember_running_threads(self) -> None:
        """Note which threads exist before the test can start any of its own.

        The thread taking the note runs the test, so it is left out.
        """
        activating = _get_ident()
        self._threads = {
            thread.ident: ref(thread)
            for thread in _running_threads()
            if thread.ident != activating and not isinstance(thread, _DummyThread)
        }

    def is_happening_here(self) -> bool:
        """Return True when a remembered thread is on a replacement path."""
        if not self._is_on_a_remembered_thread():
            return False
        frame = _getframe()
        while frame.f_back is not None:
            if (frame.f_code, frame.f_back.f_code) in self._calls:
                return True
            frame = frame.f_back
        return False

    def _is_on_a_remembered_thread(self) -> bool:
        remembered = self._threads.get(self._current_ident())
        thread = remembered() if remembered else None
        # The ident of a finished thread is handed to the next one
        return thread is not None and _is_alive(thread)
