"""Swap titles with a USB stick that goes from laptop to laptop.

With no network, a stick passed around is how titles get from one marine's
library to the next. The stick holds a small library of its own (its folder
``LNCrawl swap``). Swapping with it does three things:

1. takes in the titles the stick has that this library lacks (as `library_merge`);
2. leaves on the stick the titles it lacks, favourites and the best rated first,
   until the stick is nearly full; adult titles only when asked;
3. writes this library's ratings to the stick's ``passed-along.json``, and reads
   back everyone else's, so a title shows who liked it.
"""

import json
import logging
import os
from pathlib import Path
import shutil
import threading
from typing import Any, Dict, List, Optional, Tuple

import sqlmodel as sq

from ..context import ctx
from ..dao import Novel
from ..relocation import DATABASE, MoveStopped, copy_tree
from . import library_merge
from .library_export import is_nsfw

logger = logging.getLogger(__name__)

FOLDER = "LNCrawl swap"
NOTES = "passed-along.json"
RESERVE = 1024**3  # left free on the stick

_lock = threading.Lock()
_stop = threading.Event()
_state: Dict[str, Any] = {"running": False}


def _size(folders: List[Path]) -> int:
    total = 0
    for folder in folders:
        for top, _, files in os.walk(folder):
            for name in files:
                try:
                    total += (Path(top) / name).stat().st_size
                except OSError:
                    pass
    return total


def _counted(files: int, size: int) -> None:
    with _lock:
        _state["bytes"] = _state.get("bytes", 0) + size


def _liked(user_extra: Dict[str, Any]) -> Tuple[Dict[str, int], List[str]]:
    """This user's ratings by title id, and their favourites, from the Reader's saved state."""
    state = user_extra.get("reader_state") or {}
    rated = {
        key: int(entry.get("v") or 0)
        for key, entry in (state.get("rateitems") or {}).items()
        if isinstance(entry, dict) and (entry.get("v") or 0) > 0
    }
    favs = [
        key
        for key, entry in (state.get("favitems") or {}).items()
        if isinstance(entry, dict) and entry.get("on")
    ]
    return rated, favs


def _pick_up(stick: Path, engine: Any) -> None:
    new, _ = library_merge.plan(engine)
    with _lock:
        _state["to_pick_up"] = len(new)
    for novel in new:
        if _stop.is_set():
            return
        try:
            library_merge.take(novel, engine, stick, _counted, _stop)
            with _lock:
                _state["picked_up"] += 1
        except MoveStopped:
            return
        except Exception as error:
            logger.warning(f"Could not take {novel.title} off the stick: {error}")
            with _lock:
                _state["failed"] += 1


def _order(mine: List[Novel], rated: Dict[str, int], favs: List[str]) -> List[Novel]:
    """Favourites and the best rated first, then the newest."""
    newest = sorted(mine, key=lambda n: n.created_at or 0, reverse=True)
    return sorted(newest, key=lambda n: (-(rated.get(n.id) or 0), n.id not in favs))


def _drop_off(
    stick: Path, engine: Any, rated: Dict[str, int], favs: List[str], adult: bool
) -> None:
    with sq.Session(engine) as session:
        theirs = session.exec(sq.select(Novel.id, Novel.url, Novel.title, Novel.manga)).all()
    with ctx.db.session() as sess:
        mine = list(sess.exec(sq.select(Novel)).all())
    new, _ = library_merge.missing(mine, theirs)
    for novel in _order(new, rated, favs):
        if _stop.is_set():
            return
        if not adult and is_nsfw(list(novel.tags or [])):
            continue
        if ctx.books.unavailable(novel.id):
            with _lock:
                _state["unplugged"] += 1  # its books are on a book drive not plugged in
            continue
        folders = [f for f in ctx.books.folders(novel.id) if f.is_dir()]
        if shutil.disk_usage(stick).free - _size(folders) < RESERVE:
            with _lock:
                _state["no_room"] += 1
            continue
        target = stick / "novels" / novel.id
        try:
            for folder in folders:
                copy_tree(folder, target, ("artifacts",), _counted, _stop)
            with ctx.db.session() as sess:
                rows = library_merge.title_rows(sess, novel.id)
            with sq.Session(engine) as session:
                session.add_all(rows)
                session.commit()
            with _lock:
                _state["dropped_off"] += 1
        except MoveStopped:
            return
        except Exception as error:
            logger.warning(f"Could not put {novel.title} on the stick: {error}")
            shutil.rmtree(target, ignore_errors=True)  # never a title on it without its rows
            with _lock:
                _state["failed"] += 1


def _notes(stick: Path, engine: Any, name: str, rated: Dict[str, int]) -> None:
    """Add this library's ratings to the stick's, and keep everyone's with the titles here."""
    file = stick / NOTES
    try:
        notes: Dict[str, Any] = json.loads(file.read_text(encoding="utf-8"))
        if not isinstance(notes, dict):
            notes = {}
    except (OSError, ValueError):
        notes = {}
    with ctx.db.session() as sess:
        mine = {n.url: n for n in sess.exec(sq.select(Novel)).all()}
    with sq.Session(engine) as session:
        on_stick = set(session.exec(sq.select(Novel.url)).all())
    for url, novel in mine.items():
        stars = rated.get(novel.id)
        if stars and url in on_stick:
            entry = notes.setdefault(url, {"title": novel.title, "ratings": {}})
            entry.setdefault("ratings", {})[name] = stars
    part = file.with_name(f"{NOTES}.part")
    part.write_text(json.dumps(notes, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(part, file)
    # everyone else's ratings, kept with the titles here: the Reader shows who liked one
    with ctx.db.session() as sess:
        for url, entry in notes.items():
            novel = mine.get(url)
            others = {k: v for k, v in (entry.get("ratings") or {}).items() if k != name}
            if novel is None or not others:
                continue
            row = sess.get(Novel, novel.id)
            if row is not None and (row.extra or {}).get("passed_along") != others:
                row.extra = {**(row.extra or {}), "passed_along": others}
                sess.add(row)
        sess.commit()


def _run(stick: Path, name: str, adult: bool, user_extra: Dict[str, Any]) -> None:
    engine = None
    try:
        stick.mkdir(parents=True, exist_ok=True)
        engine = library_merge.upgraded(
            sq.create_engine(f"sqlite:///{(stick / DATABASE).as_posix()}")
        )
        rated, favs = _liked(user_extra)
        with _lock:
            _state["phase"] = "picking up"
        _pick_up(stick, engine)
        if not _stop.is_set():
            with _lock:
                _state["phase"] = "leaving titles"
            _drop_off(stick, engine, rated, favs, adult)
        if not _stop.is_set():
            _notes(stick, engine, name, rated)
        logger.info(f"Swapped with the stick in {stick}: {status()}")
    except Exception as error:
        logger.warning(f"Could not swap with the stick in {stick}: {error}")
        with _lock:
            _state["error"] = str(error)
    finally:
        if engine is not None:
            engine.dispose()
        with _lock:
            _state["running"] = False
            _state["phase"] = ""


def start(
    where: str, name: str, adult: bool, user_extra: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Swap with the stick at ``where`` (the stick, or its "LNCrawl swap" folder)."""
    root = Path(where.strip().strip('"'))
    if not root.is_dir():
        raise ValueError(f"{root} cannot be reached: is the stick plugged in?")
    library = Path(ctx.config.app.app_dir).resolve()
    stick = root if root.name == FOLDER else root / FOLDER
    if library == stick.resolve() or library in stick.resolve().parents:
        raise ValueError("That is this library, not a stick")
    name = " ".join(name.split())[:40]
    if not name:
        raise ValueError("Say whose ratings these are: a name shown to the others")
    with _lock:
        if _state.get("running"):
            raise ValueError("Already swapping")
        _state.clear()
        _state.update(
            running=True,
            folder=str(stick),
            phase="",
            to_pick_up=0,
            picked_up=0,
            dropped_off=0,
            no_room=0,
            unplugged=0,
            failed=0,
            bytes=0,
            error="",
        )
        _stop.clear()
    args = (stick, name, adult, dict(user_extra or {}))
    threading.Thread(target=_run, args=args, daemon=True, name="swap").start()
    return status()


def stop() -> None:
    with _lock:
        _stop.set()


def status() -> Dict[str, Any]:
    with _lock:
        return dict(_state)
