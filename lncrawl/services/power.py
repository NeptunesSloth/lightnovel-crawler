"""The laptop's battery: heavy background work waits for the charger, and the
app closes itself cleanly before the battery runs flat.

A laptop that dies mid-write can leave a half-written file behind; closing the
app first stops the downloads and closes the database while there is still
power to do it.
"""

import logging
from pathlib import Path
import sys
import threading
import time
from typing import Callable, Optional, Tuple

logger = logging.getLogger(__name__)

LOW = 7  # percent left on battery at which the app closes itself
EVERY = 60.0


def battery() -> Optional[Tuple[bool, int]]:
    """(running on battery, percent left), or None with no battery or no way to tell."""
    try:
        if sys.platform == "win32":
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [
                    ("ACLineStatus", ctypes.c_ubyte),
                    ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte),
                    ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", ctypes.c_ulong),
                    ("BatteryFullLifeTime", ctypes.c_ulong),
                ]

            status = Status()
            if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):  # type: ignore[attr-defined]
                return None
            # 128: no battery; 255: unknown
            if status.BatteryFlag & 128 or status.BatteryLifePercent == 255:
                return None
            return status.ACLineStatus == 0, int(status.BatteryLifePercent)
        for supply in Path("/sys/class/power_supply").glob("BAT*"):
            state = (supply / "status").read_text().strip()
            return state == "Discharging", int((supply / "capacity").read_text().strip())
    except Exception:
        logger.debug("Could not read the battery", exc_info=True)
    return None


def on_battery() -> bool:
    found = battery()
    return bool(found and found[0])


def is_low(found: Optional[Tuple[bool, int]]) -> bool:
    return bool(found and found[0] and found[1] <= LOW)


def watch(close: Callable[[], None]) -> None:
    """Close the app cleanly once the battery is nearly flat."""

    def loop() -> None:
        while True:
            time.sleep(EVERY)
            found = battery()
            if is_low(found):
                from ..utils.notify import desktop_notify

                assert found is not None
                logger.warning(f"Battery at {found[1]}%: closing the app before it runs flat")
                desktop_notify(
                    "Battery nearly flat",
                    "Lightnovel Crawler closed itself safely. Plug in and open it again.",
                )
                close()
                return

    threading.Thread(target=loop, daemon=True, name="battery").start()
