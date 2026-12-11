"""A PIN that keeps adult titles hidden in the Reader until it is entered.

Kept hashed (PBKDF2) in the user's settings. Five wrong tries lock it for five
minutes, so a 4-digit PIN cannot simply be tried through.
"""

import hashlib
import hmac
import os
import threading
import time
from typing import Any, Dict, Tuple

TRIES = 5
LOCKED_FOR = 300.0
_ROUNDS = 200_000
_wrong: Dict[str, Tuple[int, float]] = {}  # user id -> (wrong tries in a row, when last)
_lock = threading.Lock()


def hashed(pin: str, salt: bytes = b"") -> Dict[str, str]:
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, _ROUNDS)
    return {"salt": salt.hex(), "hash": digest.hex()}


def matches(saved: Any, pin: str) -> bool:
    if not isinstance(saved, dict) or not saved.get("salt") or not saved.get("hash"):
        return False
    again = hashed(pin, bytes.fromhex(str(saved["salt"])))["hash"]
    return hmac.compare_digest(again, str(saved["hash"]))


def locked_for(user_id: str) -> int:
    """Seconds left before this user may try again (0: may try now)."""
    with _lock:
        count, at = _wrong.get(user_id, (0, 0.0))
    left = LOCKED_FOR - (time.monotonic() - at)
    return int(left) + 1 if count >= TRIES and left > 0 else 0


def check(user_id: str, saved: Any, pin: str) -> bool:
    """Whether ``pin`` is the saved one, counting a wrong one against the user."""
    now = time.monotonic()
    with _lock:
        count, at = _wrong.get(user_id, (0, 0.0))
        if now - at > LOCKED_FOR:
            count = 0
        if count >= TRIES:
            return False
        # counted before the slow check: tries sent at once cannot get past the limit
        _wrong[user_id] = (count + 1, now)
    ok = matches(saved, pin)
    if ok:
        with _lock:
            _wrong.pop(user_id, None)
    return ok
