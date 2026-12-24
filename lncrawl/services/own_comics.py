"""Comics from this computer: CBZ and CBR issues, one title per series.

A comic reader's files are one archive per issue. Issues of the same series
(by the ComicInfo.xml inside, else by the file's name without its number)
become the chapters of one title, in issue order, tagged "Comic" so the Reader
shelves them apart from manga. A CBR is a RAR archive: Windows' own ``tar``
(Windows 10 and later) opens it.
"""

from dataclasses import dataclass, field
import logging
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
from typing import Any, Dict, List, Optional, Set
import xml.etree.ElementTree as ET
import zipfile

import sqlmodel as sq

from ..context import ctx
from ..dao import Chapter, ChapterImage
from ..utils.file_tools import files_in, natural_key, safe_filename
from .importer import (
    ParsedBook,
    ParsedChapter,
    _sync_structure,
    _upsert_novel,
    _write_chapters,
    _write_images,
    parse_cbz,
)

logger = logging.getLogger(__name__)

TAG = "Comic"
OWN_HOST = "comics.local"
SUFFIXES = (".cbz", ".cbr")
DEPTH = 6
EXTRAS = 100000  # issues with no number of their own are numbered after this

_RE_BRACKETS = re.compile(r"\([^)]*\)|\[[^\]]*\]")
# what ends a name before its issue number: "Saga 001", "Saga #1", "Saga - 001", "Saga v2 012"
_RE_ISSUE = re.compile(r"[\s_#-]*(?:v\d+[\s_-]*)?#?(\d+(?:\.\d+)?)\s*$", re.I)

_lock = threading.Lock()
_stop = threading.Event()
_state: Dict[str, Any] = {
    "running": False,
    "titles": 0,
    "done": 0,
    "issues": 0,
    "failed": 0,
    "current": "",
    "error": "",
}


@dataclass
class Issue:
    file: Path
    title: str
    number: Optional[float]


@dataclass
class Series:
    title: str
    writer: str = ""
    summary: str = ""
    manga: bool = False
    issues: List[Issue] = field(default_factory=list)


def comic_info(file: Path) -> Dict[str, str]:
    """What the issue's ComicInfo.xml says (Series, Number, Title, Writer, Summary…)."""
    try:
        with zipfile.ZipFile(file) as zf:
            name = next(
                (n for n in zf.namelist() if n.rsplit("/", 1)[-1].lower() == "comicinfo.xml"),
                None,
            )
            if not name or zf.getinfo(name).file_size > 1024 * 1024:
                return {}
            root = ET.fromstring(zf.read(name))
    except (zipfile.BadZipFile, ET.ParseError, OSError, KeyError):
        return {}  # a CBR, or no ComicInfo: the file's name says it
    return {child.tag: (child.text or "").strip() for child in root if (child.text or "").strip()}


def _number(value: str) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def plans(path: Path) -> List[Series]:
    """The series at ``path``, each with its issues in order."""
    files = [path] if path.is_file() else files_in(path, SUFFIXES, DEPTH)
    if not files:
        raise ValueError(f"No CBZ or CBR files in {path}")
    found: Dict[str, Series] = {}
    for file in files:
        info = comic_info(file)
        plain = re.sub(r"\s+", " ", _RE_BRACKETS.sub(" ", file.stem).replace("_", " ")).strip()
        issue = _RE_ISSUE.search(plain)
        name = info.get("Series") or (plain[: issue.start()].strip(" -") if issue else plain)
        if not name:
            name = file.parent.name  # "001.cbz" in a folder named for its series
        series = found.setdefault(name.casefold(), Series(title=name))
        series.writer = series.writer or info.get("Writer", "")
        series.summary = series.summary or info.get("Summary", "")
        series.manga = series.manga or info.get("Manga", "").lower().startswith("yes")
        number = _number(info.get("Number", "")) if info.get("Number") else None
        if number is None and issue:
            number = _number(issue.group(1))
        title = f"#{number:g}" if number is not None else plain
        if info.get("Title"):
            title = f"{title} {info['Title']}" if number is not None else info["Title"]
        series.issues.append(Issue(file=file, title=title, number=number))
    for series in found.values():
        series.issues.sort(
            key=lambda i: (i.number is None, i.number or 0, natural_key(i.file.name))
        )
    return list(found.values())


def _as_zip(file: Path, scratch: Path) -> Path:
    """The issue as a ZIP: a CBZ is one (and many a CBR is too, renamed); a RAR is unpacked."""
    if zipfile.is_zipfile(file):
        return file
    tar = shutil.which("tar")
    if not tar:
        raise ValueError("A CBR (RAR) needs Windows' own tar to be opened")
    pages = scratch / "pages"
    shutil.rmtree(pages, ignore_errors=True)
    pages.mkdir(parents=True)
    done = subprocess.run(
        [tar, "-xf", str(file), "-C", str(pages)],
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if done.returncode:
        raise ValueError(f"Could not open it: {(done.stderr or '').strip()[:200]}")
    made = scratch / "issue.cbz"
    with zipfile.ZipFile(made, "w", zipfile.ZIP_STORED) as zf:
        for page in sorted(pages.rglob("*")):
            if page.is_file():
                # by its bytes: a page dated before 1980 cannot be put in a ZIP by its file
                zf.writestr(page.relative_to(pages).as_posix(), page.read_bytes())
    shutil.rmtree(pages, ignore_errors=True)
    return made


def _add_series(series: Series) -> None:
    slug = safe_filename(series.title).strip().replace(" ", "-").lower()
    tags = ["Manga"] if series.manga else [TAG]
    book = ParsedBook(
        title=series.title,
        source_url=f"https://{OWN_HOST}/{slug or 'comic'}",
        authors=series.writer or None,
        synopsis=series.summary or None,
        tags=tags,
    )
    book.manga = True
    novel, created = _upsert_novel(book, series.title)
    ctx.tags.insert(tags)
    kept = {c.title: c.serial for c in ctx.chapters.list(novel_id=novel.id)} if not created else {}
    new_list = created  # the first issue added makes the title's list; the rest add to it
    with tempfile.TemporaryDirectory(prefix="lncrawl-comic-") as scratch:
        for serial, issue in zip(_serials(series.issues, kept), series.issues):
            if _stop.is_set():
                return
            with _lock:
                _state["current"] = issue.file.name
            try:
                data = _as_zip(issue.file, Path(scratch))
                parsed = parse_cbz(data, issue.file.name)
                if parsed is None:
                    raise ValueError("No pages in it")
                images = [i for chapter in parsed.chapters for i in chapter.images]
                apart = _filed_elsewhere(novel.id, serial, images)
                if apart:
                    # another "001.cbz" has pages under these ids: this one gets its own
                    parsed = parse_cbz(data, f"{series.title} {serial} {issue.file.name}") or parsed
                    images = [i for chapter in parsed.chapters for i in chapter.images]
                body = "".join(chapter.body for chapter in parsed.chapters)
                one = ParsedBook(title=series.title, images=parsed.images, tags=tags)
                one.manga = True
                one.chapters.append(
                    ParsedChapter(serial=serial, title=issue.title, body=body, images=images)
                )
                rows = _sync_structure(novel, one, new_list)
                new_list = False
                row = rows.get(serial)
                if apart and row is not None and row.is_done:
                    ctx.files.save_text(row.content_file, body)  # it showed the other's pages
                _write_chapters(novel, one, rows, _stop)
                _write_images(novel, one, data, rows, _stop)
                if issue is series.issues[0] and not ctx.files.exists(novel.cover_file):
                    cover = parsed.cover or _first_page(data, parsed)
                    if cover:
                        ctx.files.save(novel.cover_file, cover)
            except Exception as error:
                logger.warning(f"Could not add {issue.file}: {error}")
                with _lock:
                    _state["failed"] += 1
                continue
            with _lock:
                _state["issues"] += 1


def _filed_elsewhere(novel_id: str, serial: int, images: List[str]) -> bool:
    """Whether any of these pages is one another issue has already."""
    with ctx.db.session() as sess:
        own = sq.select(Chapter.id).where(Chapter.novel_id == novel_id, Chapter.serial == serial)
        found = sess.exec(
            sq.select(ChapterImage.id)
            .where(sq.col(ChapterImage.id).in_(images[:500]))
            .where(sq.col(ChapterImage.chapter_id).not_in(own))
        ).first()
    return found is not None


def _serials(issues: List[Issue], kept: Dict[str, int]) -> List[int]:
    """Each issue's chapter number: its own issue number, so one added later goes in its
    place and no issue already stored is shown with another's pages. One with no whole
    number (an annual, a variant) is numbered after ``EXTRAS``, keeping the number it
    was given before, so it never takes the place of a numbered issue added later."""
    taken: Set[int] = set()
    found: List[Optional[int]] = []
    for issue in issues:
        number = issue.number
        own: Optional[int] = None
        if number is not None and 1 <= number < EXTRAS and number == int(number):
            own = int(number)
        if own is None or own in taken:
            own = kept.get(issue.title)
            if own is not None and (own < EXTRAS or own in taken):
                own = None
        if own is not None:
            taken.add(own)
        found.append(own)
    last = max([EXTRAS] + [n for n in list(taken) + list(kept.values()) if n > EXTRAS])
    serials: List[int] = []
    for own in found:
        if own is None:
            last += 1
            own = last
        serials.append(own)
    return serials


def _first_page(data: Path, parsed: ParsedBook) -> Optional[bytes]:
    if not parsed.chapters or not parsed.chapters[0].images:
        return None
    with zipfile.ZipFile(data) as zf:
        return zf.read(parsed.images[parsed.chapters[0].images[0]])


def _run(path: Path) -> None:
    try:
        found = plans(path)
        with _lock:
            _state["titles"] = len(found)
        for series in found:
            if _stop.is_set():
                break
            try:
                _add_series(series)
            except Exception as error:
                logger.warning(f"Could not add {series.title}: {error}", exc_info=True)
                with _lock:
                    _state["failed"] += 1
            with _lock:
                _state["done"] += 1
    except Exception as error:
        with _lock:
            _state["error"] = str(error)[:300]
    finally:
        with _lock:
            _state.update(running=False, current="")


def status() -> Dict[str, Any]:
    with _lock:
        return dict(_state)


def stop() -> None:
    _stop.set()


def start(path: Path) -> Dict[str, Any]:
    if not path.is_absolute() or not path.exists():
        raise ValueError(f"{path} cannot be found")
    with _lock:
        if _state["running"]:
            raise ValueError("Already adding comics: wait for it to finish")
        _stop.clear()
        _state.update(running=True, titles=0, done=0, issues=0, failed=0, current="", error="")
    threading.Thread(target=_run, args=(path,), daemon=True, name="own-comics").start()
    return status()
