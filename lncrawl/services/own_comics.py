"""Comics from this computer: CBZ and CBR issues, one title per series.

A comic reader's files are one archive per issue. Issues of the same series
(by the ComicInfo.xml inside, else by the file's name without its number)
become the chapters of one title, in issue order, tagged "Comic" so the Reader
shelves them apart from manga. A CBR is a RAR archive: Windows' own ``tar``
(Windows 10 and later) opens it.
"""

from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
from typing import Any, Dict, List, Optional
import xml.etree.ElementTree as ET
import zipfile

from ..context import ctx
from ..utils.file_tools import safe_filename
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

_RE_DIGITS = re.compile(r"(\d+)")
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


def _natural(name: str) -> List[object]:
    return [int(part) if part.isdigit() else part.lower() for part in _RE_DIGITS.split(name)]


def _files(folder: Path, depth: int = DEPTH) -> List[Path]:
    found: List[Path] = []
    try:
        entries = sorted(os.scandir(folder), key=lambda e: _natural(e.name))
    except OSError:
        return found
    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.is_dir() and depth > 0:
            found += _files(Path(entry.path), depth - 1)
        elif entry.is_file() and Path(entry.name).suffix.lower() in SUFFIXES:
            found.append(Path(entry.path))
    return found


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
    files = [path] if path.is_file() else _files(path)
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
        series.issues.sort(key=lambda i: (i.number is None, i.number or 0, _natural(i.file.name)))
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
    with tempfile.TemporaryDirectory(prefix="lncrawl-comic-") as scratch:
        for serial, issue in enumerate(series.issues, start=1):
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
                body = "".join(chapter.body for chapter in parsed.chapters)
                one = ParsedBook(title=series.title, images=parsed.images, tags=tags)
                one.manga = True
                one.chapters.append(
                    ParsedChapter(serial=serial, title=issue.title, body=body, images=images)
                )
                rows = _sync_structure(novel, one, created and serial == 1)
                _write_chapters(novel, one, rows, _stop)
                _write_images(novel, one, data, rows, _stop)
                if serial == 1 and not ctx.files.exists(novel.cover_file):
                    first = parsed.cover or _first_page(data, parsed)
                    if first:
                        ctx.files.save(novel.cover_file, first)
            except Exception as error:
                logger.warning(f"Could not add {issue.file}: {error}")
                with _lock:
                    _state["failed"] += 1
                continue
            with _lock:
                _state["issues"] += 1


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
