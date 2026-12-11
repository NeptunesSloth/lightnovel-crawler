"""Take in the titles another library has that this one does not.

For swapping libraries between laptops with no internet: plug in the other
laptop's drive (or a copy of its library folder), choose its folder, and every
title it has that this library lacks is copied in, with its chapters, pages,
videos and cover. A title already here, by its address or by its name and
kind, is left as it is. Its e-books are not copied: they are made again when
asked for.

The other library is only read. Its database is copied first and that copy is
brought up to this app's version, so a library made by an older version works.
"""

import json
import logging
from pathlib import Path
import re
import shutil
import sqlite3
import threading
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple
import unicodedata

from sqlalchemy.orm import make_transient
import sqlmodel as sq

from ..context import ctx
from ..dao import (
    Chapter,
    ChapterImage,
    ChapterTranslation,
    Novel,
    NovelTranslation,
    Volume,
    VolumeTranslation,
)
from ..relocation import BOOKS, DATABASE, MoveStopped, copy_tree

logger = logging.getLogger(__name__)

WORK = "taking-in.tmp"
# rows that belong to a title, all keyed by its id
PARTS = (NovelTranslation, Volume, VolumeTranslation, Chapter, ChapterTranslation, ChapterImage)

_lock = threading.Lock()
_stop = threading.Event()
_state: Dict[str, Any] = {"running": False}


def _key(title: str, manga: bool) -> Tuple[str, bool]:
    """A title by its letters and digits in any script: "全职高手" is not "斗破苍穹"."""
    text = unicodedata.normalize("NFKC", title or "").casefold()
    return re.sub(r"[\W_]+", "", text), bool(manga)


def _their_database(folder: Path) -> Path:
    if not folder.is_dir():
        raise ValueError(f"{folder} cannot be reached")
    if folder.resolve() == Path(ctx.config.app.app_dir).resolve():
        raise ValueError("That is this library")
    database = folder / DATABASE
    if not database.is_file():
        raise ValueError(f"{folder} is not a library: it has no {DATABASE}")
    return database


def _open_copy(database: Path, work: Path) -> Any:
    """A copy of their database at this app's version (theirs is only read)."""
    work.mkdir(parents=True, exist_ok=True)
    copy = work / DATABASE
    source = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
    try:
        target = sqlite3.connect(str(copy))
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()
    return upgraded(sq.create_engine(f"sqlite:///{copy.as_posix()}"))


def upgraded(engine: Any) -> Any:
    """``engine``'s library database brought up to this app's version (made if empty)."""
    from alembic import command
    from alembic.config import Config
    from alembic.util.exc import CommandError

    config = Config()
    migrations = Path(__file__).parent.parent / "migrations"
    config.set_main_option("script_location", migrations.as_posix())
    try:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
    except CommandError as error:
        engine.dispose()
        raise ValueError(
            "That library was made by a newer version of the app: update this one first"
        ) from error
    return engine


def plan(theirs: Any) -> Tuple[List[Novel], int]:
    """Their titles that are not here, and how many are here already."""
    with ctx.db.session() as mine:
        rows = mine.exec(sq.select(Novel.id, Novel.url, Novel.title, Novel.manga)).all()
    with sq.Session(theirs) as session:
        found = list(session.exec(sq.select(Novel)).all())
    return missing(found, rows)


def missing(found: List[Novel], rows: Sequence[Any]) -> Tuple[List[Novel], int]:
    """Of ``found``, the titles not among ``rows`` (id, url, title, manga) by id, address
    or name and kind; and how many of them are there already."""
    ids: Set[str] = {row[0] for row in rows}
    urls: Set[str] = {row[1] for row in rows}
    names = {_key(row[2], row[3]) for row in rows}
    names.discard(("", False))  # a title of no letters at all matches nothing by name
    names.discard(("", True))
    new: List[Novel] = []
    for novel in found:
        here = novel.id in ids or novel.url in urls or _key(novel.title, novel.manga) in names
        if not here:
            new.append(novel)
            names.add(_key(novel.title, novel.manga))  # the same title twice there: once here
            names.discard(("", False))
            names.discard(("", True))
    return new, len(found) - len(new)


def _their_book_drive(their_root: Path) -> Tuple[Optional[Path], Set[str]]:
    """Where their library keeps its books when split, and which titles are there."""
    try:
        config = json.loads((their_root / BOOKS).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, set()
    if not isinstance(config, dict) or not config.get("folder"):
        return None, set()
    return Path(config["folder"]), {str(item) for item in config.get("novels") or []}


def take(
    novel: Novel,
    theirs: Any,
    their_root: Path,
    counted: Optional[Callable[[int, int], None]] = None,
    stop: Optional[threading.Event] = None,
) -> None:
    """Copy one title's files, then its rows (so it never shows without them)."""

    def tally(files: int, size: int) -> None:
        with _lock:
            _state["bytes"] = _state.get("bytes", 0) + size

    sources = [their_root / "novels" / novel.id]
    drive, on_drive = _their_book_drive(their_root)
    if drive is not None and novel.id in on_drive:
        # split: only its cover is in their library, its books on their book drive
        sources.append(drive / "novels" / novel.id)
        if not sources[-1].is_dir():
            raise ValueError(f"its books are on that library's book drive ({drive}): plug it in")
    target = Path(ctx.config.app.app_dir) / "novels" / novel.id
    for source in sources:
        if source.is_dir():
            copy_tree(source, target, ("artifacts",), counted or tally, stop or _stop)
    with sq.Session(theirs) as session:
        rows = title_rows(session, novel.id)
    with ctx.db.session() as mine:
        mine.add_all(rows)
        mine.commit()


def title_rows(session: Any, novel_id: str) -> List[Any]:
    """A title's rows in ``session``, let go of it, to be added to another database."""
    rows: List[Any] = [session.get(Novel, novel_id)]
    for table in PARTS:
        rows.extend(session.exec(sq.select(table).where(table.novel_id == novel_id)).all())
    for row in rows:
        session.expunge(row)
        make_transient(row)
    return rows


def _run(folder: Path) -> None:
    work = Path(ctx.config.app.app_dir) / WORK
    theirs = None
    try:
        theirs = _open_copy(_their_database(folder), work)
        new, already = plan(theirs)
        with _lock:
            _state.update(total=len(new), already=already)
        for novel in new:
            if _stop.is_set():
                break
            try:
                take(novel, theirs, folder)
                with _lock:
                    _state["added"] += 1
            except MoveStopped:
                break
            except Exception as error:
                logger.warning(f"Could not take in {novel.title}: {error}")
                with _lock:
                    _state["failed"] += 1
                    _state["error"] = f"{novel.title}: {error}"
        logger.info(f"Took in {_state['added']} title(s) from {folder}")
    except Exception as error:
        logger.warning(f"Could not take in the library in {folder}: {error}")
        with _lock:
            _state["error"] = str(error)
    finally:
        if theirs is not None:
            theirs.dispose()
        shutil.rmtree(work, ignore_errors=True)
        with _lock:
            _state["running"] = False


def start(folder: str) -> Dict[str, Any]:
    path = Path(folder.strip().strip('"'))
    _their_database(path)  # a wrong folder is said at once
    with _lock:
        if _state.get("running"):
            raise ValueError("Already taking in a library")
        _state.clear()
        _state.update(
            running=True, folder=str(path), total=0, already=0, added=0, failed=0, bytes=0, error=""
        )
        _stop.clear()  # under the lock: a stop just after this is not lost
    threading.Thread(target=_run, args=(path,), daemon=True, name="take-in").start()
    return status()


def stop() -> None:
    with _lock:
        _stop.set()


def status() -> Dict[str, Any]:
    with _lock:
        return dict(_state)
