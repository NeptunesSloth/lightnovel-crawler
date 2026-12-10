"""A second copy of the library on another drive, kept up to date.

Chosen once in Tools (Library and drives → Second copy). Then, whenever that
folder can be reached (the drive is plugged in), the library is copied to it
once a day: only what is new or changed since the last time, and a consistent
copy of the database taken while the app runs. Nothing is removed from the copy,
so a title deleted by mistake is still there.

A file that cannot be read for the copy is a warning sign on a drive (bad
sectors): those are counted and named, and the app says so.
"""

import errno
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Dict, List

from ..context import ctx
from ..relocation import DATABASE, LATE, SKIPPED, MoveStopped, copy_tree
from ..utils.file_tools import format_size
from ..utils.notify import desktop_notify
from . import power

logger = logging.getLogger(__name__)

SETTINGS = "second-copy.json"
EVERY = 24 * 3600.0
# what a disk read error is reported as (Windows maps them to 13 and 22 too)
_READ_ERRORS = {errno.EIO, errno.EACCES, errno.EINVAL}
UNREADABLE_SHOWN = 20

_lock = threading.Lock()
_stop = threading.Event()
_state: Dict[str, Any] = {"running": False, "files": 0, "bytes": 0, "error": ""}


def _settings_file() -> Path:
    return Path(ctx.config.app.app_dir) / SETTINGS


def settings() -> Dict[str, Any]:
    try:
        found = json.loads(_settings_file().read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(**changes: Any) -> Dict[str, Any]:
    kept = {**settings(), **changes}
    _settings_file().write_text(json.dumps(kept, indent=2), encoding="utf-8")
    return kept


def status() -> Dict[str, Any]:
    with _lock:
        now = dict(_state)
    kept = settings()
    folder = str(kept.get("folder") or "")
    return {
        **now,
        "folder": folder,
        "reachable": bool(folder) and Path(folder).is_dir(),
        "last": kept.get("last"),
        "last_size": kept.get("last_size"),
        "unreadable": kept.get("unreadable") or [],
        "unreadable_count": kept.get("unreadable_count") or 0,
        "books_left_out": kept.get("books_left_out") or 0,
    }


def choose(folder: str) -> Dict[str, Any]:
    """Keep the second copy in ``folder`` ("" to stop keeping one)."""
    folder = folder.strip()
    if folder:
        target = Path(folder).expanduser().resolve()
        library = Path(ctx.config.app.app_dir).resolve()
        if target == library or library in target.parents or target in library.parents:
            raise ValueError("The second copy goes in a folder outside the library")
        target.mkdir(parents=True, exist_ok=True)
        folder = str(target)
    _save(folder=folder, last=None, unreadable=[], unreadable_count=0)
    return status()


def start() -> Dict[str, Any]:
    """Bring the second copy up to date now, in the background."""
    folder = str(settings().get("folder") or "")
    if not folder:
        raise ValueError("Choose a folder for the second copy first")
    if not Path(folder).is_dir():
        raise ValueError(f"{folder} cannot be reached: is its drive plugged in?")
    with _lock:
        if _state["running"]:
            return dict(_state)
        _state.update(running=True, files=0, bytes=0, error="")
        _stop.clear()  # under the lock: a stop just after this is not lost
    threading.Thread(target=_run, args=(Path(folder),), daemon=True, name="second-copy").start()
    return status()


def stop() -> None:
    with _lock:
        _stop.set()


def _copy_database(target: Path) -> None:
    """A consistent copy of the database, taken while the app goes on using it."""
    database = Path(ctx.config.app.app_dir) / DATABASE
    if not database.is_file():
        return
    part = target / f"{DATABASE}.part"
    source = sqlite3.connect(str(database))
    try:
        copy = sqlite3.connect(str(part))
        try:
            source.backup(copy)
        finally:
            copy.close()
    finally:
        source.close()
    for leftover in (f"{DATABASE}-wal", f"{DATABASE}-shm"):
        # from the app once run on the copy: not to be played onto this database
        (target / leftover).unlink(missing_ok=True)
    os.replace(part, target / DATABASE)


def _copy_books(target: Path, counted: Any, left_behind: List[str], left: Any) -> int:
    """A split library's books on its book drive, into the copy's own ``novels`` folder.

    The copy is a whole library (its book-drive.json is left out). Returns how many titles
    were left out because the book drive is not plugged in.
    """
    books = ctx.books.status()
    if not books.get("configured"):
        return 0
    ids: List[str] = books.get("on_drive") or []
    if not books.get("plugged"):
        return len(ids)
    folder = Path(books["folder"])
    for novel_id in ids:
        source = folder / "novels" / novel_id
        if source.is_dir():
            copy_tree(
                source,
                target / "novels" / novel_id,
                (),
                counted,
                _stop,
                left_behind=left_behind,
                on_left=left,
            )
    return 0


def _run(target: Path) -> None:
    unreadable: List[str] = []

    def counted(files: int, size: int) -> None:
        with _lock:
            _state["files"] += files
            _state["bytes"] += size

    def left(name: str, error: OSError) -> None:
        if error.errno in _READ_ERRORS:
            unreadable.append(name)
        else:
            logger.info(f"Second copy: {name} not copied this time: {error}")

    try:
        library = Path(ctx.config.app.app_dir)
        left_behind: List[str] = []
        # the database is copied apart (see _copy_database); settings and caches are left out
        skip = (*LATE, *SKIPPED, SETTINGS)
        copy_tree(library, target, skip, counted, _stop, left_behind=left_behind, on_left=left)
        books_left_out = _copy_books(target, counted, left_behind, left)
        _copy_database(target)
        with _lock:
            size = _state["bytes"]
        _save(
            last=time.time(),
            last_size=size,
            unreadable=unreadable[:UNREADABLE_SHOWN],
            unreadable_count=len(unreadable),
            books_left_out=books_left_out,
        )
        logger.info(f"Second copy brought up to date in {target} ({format_size(size)} copied)")
        if unreadable:
            desktop_notify(
                "Your library's drive may be failing",
                f"{len(unreadable)} file(s) could not be read for the second copy. "
                "Copy what you can to another drive soon.",
            )
    except MoveStopped:
        pass
    except Exception as error:
        logger.warning(f"The second copy could not be brought up to date: {error}")
        with _lock:
            _state["error"] = str(error)
    finally:
        with _lock:
            _state["running"] = False


def _daily() -> None:
    while True:
        time.sleep(3600)  # not straight away: the first minutes of a start are busy enough
        try:
            kept = settings()
            folder = str(kept.get("folder") or "")
            due = time.time() - float(kept.get("last") or 0) > EVERY
            # copying a whole library drains a battery: it waits for the charger
            if folder and due and Path(folder).is_dir() and not power.on_battery():
                start()
        except Exception as error:
            logger.info(f"Second copy: {error}")


def watch() -> None:
    """Keep the second copy up to date once a day, while its drive is plugged in."""
    threading.Thread(target=_daily, daemon=True, name="second-copy-daily").start()
