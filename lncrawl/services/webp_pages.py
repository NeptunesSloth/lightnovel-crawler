"""Manga pages kept as WebP: the same picture in a quarter to a third less space.

A page's file keeps its name (``images/<id>.jpg``) whatever is inside it, so
everything that finds a page by name still does; what serves a page or puts it
in an e-book asks here what the file really is. Converting cannot be undone
(the JPEG is replaced), so:

- a page is replaced only when the WebP reads back whole and is clearly smaller;
- a page longer than WebP allows (16383 pixels) stays as it is;
- a manga that came from a file, with no site to download it from again, is
  left alone unless asked for.

It can be stopped and started again: a manga whose pages have all been looked
at is marked, and passed over until it gets new pages.
"""

import base64
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import sqlmodel as sq

from ..context import ctx
from ..dao import Novel
from ..utils.file_tools import atomic_write

logger = logging.getLogger(__name__)

QUALITY = 80
MAX_SIDE = 16383  # WebP's limit
WORTH_IT = 0.9  # a page is replaced only when the WebP is at most this much of it
MARKER = ".webp-done"  # in a manga's images folder: how many pages were looked at
IMPORTED_HOST = "imported.local"

_lock = threading.Lock()
_stop = threading.Event()
_state: Dict[str, Any] = {
    "running": False,
    "novels": 0,
    "novels_done": 0,
    "pages": 0,
    "converted": 0,
    "kept": 0,
    "failed": 0,
    "before": 0,
    "after": 0,
    "current": "",
    "error": "",
    "stopped": False,
}


# --------------------------------------------------------------------------- #
#                           what a page's file really is                       #
# --------------------------------------------------------------------------- #


def is_webp(data: bytes) -> bool:
    return data[:4] == b"RIFF" and data[8:12] == b"WEBP"


def media_type(path: Path) -> str:
    """The type to serve a stored page as: its name says .jpg either way."""
    try:
        with open(path, "rb") as file:
            return "image/webp" if is_webp(file.read(12)) else "image/jpeg"
    except OSError:
        return "image/jpeg"


def as_jpeg(data: bytes) -> bytes:
    """A stored page's bytes as a JPEG, for an e-book: many e-readers cannot show WebP."""
    if not is_webp(data):
        return data
    from PIL import Image

    with Image.open(BytesIO(data)) as img:
        out = BytesIO()
        img.convert("RGB").save(out, "JPEG", quality=90)
    return out.getvalue()


def to_webp(data: bytes) -> Optional[bytes]:
    """These image bytes as a WebP, or None when it should stay as it is.

    None for one already a WebP, one too long for WebP, an animation, one that
    cannot be read whole, and one WebP does not make clearly smaller.
    """
    if not data or is_webp(data):
        return None
    from PIL import Image

    try:
        with Image.open(BytesIO(data)) as img:
            if max(img.size) > MAX_SIDE or getattr(img, "is_animated", False):
                return None
            img.load()  # a page cut short fails here, and is left for a repair
            if img.mode not in ("L", "RGB"):
                img = img.convert("RGB")
            out = BytesIO()
            img.save(out, "WEBP", quality=QUALITY, method=4)
            size = img.size
        made = out.getvalue()
        if len(made) > len(data) * WORTH_IT:
            return None
        with Image.open(BytesIO(made)) as check:  # reads back whole, the same size
            check.load()
            if check.size != size:
                return None
        return made
    except Exception:
        return None


def wanted() -> bool:
    """Whether new pages are to be stored as WebP as they are downloaded."""
    try:
        return bool(getattr(ctx.config.app, "pages_as_webp", False))
    except Exception:
        return False


# --------------------------------------------------------------------------- #
#                                   preview                                    #
# --------------------------------------------------------------------------- #


def _manga(title: str = "") -> List[Tuple[str, str, str]]:
    """(id, title, domain) of every manga, or of those whose title has ``title`` in it."""
    with ctx.db.session() as sess:
        rows = [
            (n.id, n.title or "", n.domain or "") for n in sess.exec(sq.select(Novel)) if n.manga
        ]
    if title.strip():
        want = title.strip().lower()
        rows = [row for row in rows if want in row[1].lower()]
        rows.sort(key=lambda row: (row[1].lower() != want, len(row[1])))
    return rows


def _pages(novel_id: str) -> List[Path]:
    folder = ctx.files.resolve(f"novels/{novel_id}/images")
    try:
        return sorted(
            Path(entry.path)
            for entry in os.scandir(folder)
            if entry.name.endswith(".jpg") and entry.is_file()
        )
    except OSError:
        return []


def preview(title: str) -> Dict[str, Any]:
    """Three pages of the manga named, as they are and as WebP, for the eye to judge."""
    found = _manga(title)
    if not title.strip() or not found:
        raise ValueError("No manga in the library has that in its title")
    novel_id, name, _ = found[0]
    books = getattr(ctx, "books", None)
    if books is not None and books.unavailable(novel_id):
        raise ValueError(f"{name} is on a drive that is not plugged in")
    pages = _pages(novel_id)
    if not pages:
        raise ValueError(f"{name} has no pages in the library")
    picks = [pages[len(pages) * part // 4] for part in (1, 2, 3)]
    shown: List[Dict[str, Any]] = []
    for path in dict.fromkeys(picks):
        data = path.read_bytes()
        made = to_webp(data)
        if is_webp(data):
            note = "already WebP"
        elif made is None:
            note = "would stay as it is (too long for WebP, or not made smaller)"
        else:
            note = ""
        shown.append(
            {
                "before": len(data),
                "after": len(made) if made else len(data),
                "note": note,
                "before_src": _data_url(data),
                "after_src": _data_url(made or data),
            }
        )
    return {"id": novel_id, "title": name, "pages": len(pages), "shown": shown}


def _data_url(data: bytes) -> str:
    kind = "webp" if is_webp(data) else "jpeg"
    return f"data:image/{kind};base64,{base64.b64encode(data).decode()}"


# --------------------------------------------------------------------------- #
#                                   convert                                    #
# --------------------------------------------------------------------------- #


def status() -> Dict[str, Any]:
    with _lock:
        state = dict(_state)
    state["new_pages"] = wanted()
    return state


def stop() -> Dict[str, Any]:
    _stop.set()
    return status()


def start(novel_id: str = "", include_fileonly: bool = False) -> Dict[str, Any]:
    """Convert one manga's pages, or with no id every manga's, in the background."""
    with _lock:
        if _state["running"]:
            return dict(_state)
        _state.update(
            running=True,
            novels=0,
            novels_done=0,
            pages=0,
            converted=0,
            kept=0,
            failed=0,
            before=0,
            after=0,
            current="Looking for manga…",
            error="",
            stopped=False,
        )
    _stop.clear()
    threading.Thread(
        target=_convert, args=(novel_id, include_fileonly), daemon=True, name="webp"
    ).start()
    return status()


def _convert(novel_id: str, include_fileonly: bool) -> None:
    try:
        manga = _manga()
        if novel_id:
            manga = [row for row in manga if row[0] == novel_id]
        else:
            # the whole library was asked for: pages downloaded from now on too
            ctx.config.app.pages_as_webp = True
            if not include_fileonly:
                # nothing to download again from: added from a file, or no
                # longer hosted by its site
                gone = set(ctx.novels.gone_at_source()) if hasattr(ctx, "novels") else set()
                manga = [row for row in manga if row[2] != IMPORTED_HOST and row[0] not in gone]
        books = getattr(ctx, "books", None)
        with _lock:
            _state["novels"] = len(manga)
        workers = max(1, min(6, (os.cpu_count() or 2) - 1))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="webp") as pool:
            for one_id, title, _ in manga:
                if _stop.is_set():
                    break
                with _lock:
                    _state["current"] = title
                if not (books is not None and books.unavailable(one_id)):
                    _convert_novel(one_id, pool)
                with _lock:
                    _state["novels_done"] += 1
    except Exception as error:
        logger.warning(f"Converting pages to WebP stopped: {error}")
        with _lock:
            _state["error"] = str(error)
    finally:
        with _lock:
            _state["running"] = False
            _state["stopped"] = _stop.is_set()
            _state["current"] = ""


def _convert_novel(novel_id: str, pool: ThreadPoolExecutor) -> None:
    pages = _pages(novel_id)
    if not pages:
        return
    marker = pages[0].parent / MARKER
    try:
        if json.loads(marker.read_text(encoding="utf-8")).get("pages") == len(pages):
            return  # all looked at before, and none added since
    except (OSError, ValueError):
        pass
    whole = True
    for result in pool.map(_convert_page, pages):
        with _lock:
            _state["pages"] += 1
            if result is None:
                _state["failed"] += 1
            else:
                before, after = result
                _state["converted" if after < before else "kept"] += 1
                _state["before"] += before
                _state["after"] += after
        whole = whole and result is not None
    if whole and not _stop.is_set():
        try:
            marker.write_text(json.dumps({"pages": len(pages), "at": int(time.time())}))
        except OSError:
            pass


def _convert_page(path: Path) -> Optional[Tuple[int, int]]:
    """(bytes before, bytes after) for a page looked at; None when it could not be."""
    if _stop.is_set():
        return None
    try:
        data = path.read_bytes()
        made = to_webp(data)
        if made is None:
            return len(data), len(data)
        with atomic_write(path, "wb") as tmp:
            tmp.write(made)
        return len(data), len(made)
    except Exception as error:
        logger.warning(f"Could not convert {path}: {error}")
        return None
