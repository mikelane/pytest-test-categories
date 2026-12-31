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
from weakref import WeakSet

if TYPE_CHECKING:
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
_current_thread = threading.current_thread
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

    def __init__(self) -> None:
        """Know no threads until asked to remember the running ones."""
        self._threads: WeakSet[threading.Thread] = WeakSet()

    def remember_running_threads(self) -> None:
        """Note which threads exist before the test body runs."""
        self._threads = WeakSet(_running_threads())

    def is_happening_here(self) -> bool:
        """Whether a remembered pool management thread is replacing a worker right now."""
        if _current_thread() not in self._threads:
            return False
        frame = _getframe()
        while frame.f_back is not None:
            if (frame.f_code, frame.f_back.f_code) in REPLACEMENT_CALLS:
                return True
            frame = frame.f_back
        return False
