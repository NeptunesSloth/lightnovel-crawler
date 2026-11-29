"""Long downloads (a video episode) that must not be taken for a hang.

A chapter's text arrives in a second or two, and the download engine gives up
on a novel when nothing finishes for a couple of minutes. An episode is a
single file of a few hundred megabytes: it can take minutes with nothing
"finishing" while bytes arrive all along. Whoever writes such a file says so
here with every chunk, and the engine's watchdogs ask before they give up.
"""

import threading
from time import monotonic
from typing import Any, Optional

# A transfer that has had no bytes for this long no longer counts as alive.
ALIVE_WITHIN = 90.0

_lock = threading.Lock()
_last_bytes = 0.0


def note() -> None:
    """Bytes of a long download just arrived."""
    global _last_bytes
    with _lock:
        _last_bytes = monotonic()


def alive(within: float = ALIVE_WITHIN) -> bool:
    """Whether a long download received bytes lately."""
    with _lock:
        return bool(_last_bytes) and monotonic() - _last_bytes < within


class Beat:
    """A cancellation signal that also notes the transfer each time it is asked.

    The scraper asks its signal between chunks of a file it streams to disk, so
    handing it one of these marks the transfer alive chunk by chunk.
    """

    def __init__(self, signal: Optional[Any] = None) -> None:
        self._signal = signal

    def is_set(self) -> bool:
        note()
        return bool(self._signal is not None and self._signal.is_set())
