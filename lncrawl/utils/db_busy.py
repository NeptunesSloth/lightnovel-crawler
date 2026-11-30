"""Waiting out a busy SQLite database.

SQLite takes one writer at a time. A connection waits `busy_timeout` (15 s
here) for the one writing, then fails with "database is locked". A long write
somewhere (a clean-up after the app starts, a big import, a download worker
on a slow drive) made that the answer to a click: "Internal Server Error".
"""

import logging
import time
from typing import Callable, TypeVar

from sqlalchemy.exc import OperationalError

logger = logging.getLogger(__name__)

T = TypeVar("T")

# tried this many times in all; each try has already waited `busy_timeout`
BUSY_TRIES = 4
BUSY_WAIT = 2.0


def is_busy(error: BaseException) -> bool:
    """Whether this is SQLite saying another connection is writing."""
    if not isinstance(error, OperationalError):
        return False
    said = str(error).lower()
    return "database is locked" in said or "database is busy" in said


def while_busy(work: Callable[[], T], what: str, tries: int = BUSY_TRIES) -> T:
    """Do ``work``, again while the database is busy; its error at the last try.

    ``work`` opens its own session each time: one that failed is rolled back
    and has nothing of the try in it.
    """
    for attempt in range(tries):
        try:
            return work()
        except OperationalError as error:
            if not is_busy(error) or attempt == tries - 1:
                raise
            logger.warning(f"The database is busy; {what} is tried again ({attempt + 1})")
            time.sleep(BUSY_WAIT * (attempt + 1))
    raise AssertionError("unreachable")
