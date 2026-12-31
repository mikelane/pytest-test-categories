"""Run part of a test in a child made by ``os.fork``."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable


def run_in_forked_child(check: Callable[[], bool]) -> int:
    """Return 0 when the check holds in a forked child, and 1 when it fails or raises."""
    pid = os.fork()
    if pid == 0:
        status = 1
        try:
            status = 0 if check() else 1
        finally:
            os._exit(status)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
