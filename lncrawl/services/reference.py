"""Reference books read with no connection: Kiwix ``.zim`` files kept beside the library.

A ZIM file is a whole website in one file: Wikipedia, WikiMed, iFixit, Project
Gutenberg, Stack Exchange. They are kept in ``<library>/reference`` and read with
libzim, which also searches their full text. They are got from the Kiwix catalog
while there is a connection (`catalog`, `fetch`): files of many gigabytes, so the
download carries on where it stopped.
"""

import logging
from pathlib import Path
import re
import threading
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote
from xml.etree import ElementTree

import requests

from ..context import ctx

logger = logging.getLogger(__name__)

FOLDER = "reference"
CATALOG = "https://library.kiwix.org/catalog/v2/entries"
_ATOM = "{http://www.w3.org/2005/Atom}"
_RE_BOOK = re.compile(r"^[\w.-]+$")
_CHUNK = 1024 * 1024

_lock = threading.Lock()
_open: Dict[str, Tuple[float, Any]] = {}  # book -> (file time, Archive)
_stop = threading.Event()
_state: Dict[str, Any] = {"running": False}


def available() -> bool:
    try:
        import libzim  # noqa: F401  # pyright: ignore[reportMissingImports]

        return True
    except ImportError:
        return False


def folder() -> Path:
    return Path(ctx.config.app.app_dir) / FOLDER


def _archive(book: str) -> Any:
    """The open ZIM file ``book`` (its file name without .zim); opened again when it changed."""
    from libzim.reader import Archive  # pyright: ignore[reportMissingImports]

    if not _RE_BOOK.match(book):
        raise KeyError(book)
    file = folder() / f"{book}.zim"
    try:
        stamp = file.stat().st_mtime
    except OSError as error:
        raise KeyError(book) from error
    with _lock:
        known = _open.get(book)
        if known is None or known[0] != stamp:
            known = (stamp, Archive(str(file)))
            _open[book] = known
        return known[1]


def _meta(archive: Any, key: str) -> str:
    try:
        return bytes(archive.get_metadata(key)).decode("utf-8", "replace").strip()
    except Exception:
        return ""


def books() -> List[Dict[str, Any]]:
    """The reference books in the library, by title."""
    if not available():
        return []
    found: List[Dict[str, Any]] = []
    try:
        files = sorted(folder().glob("*.zim"))
    except OSError:
        return []
    for file in files:
        try:
            archive = _archive(file.stem)
            found.append(
                {
                    "id": file.stem,
                    "title": _meta(archive, "Title") or file.stem,
                    "description": _meta(archive, "Description"),
                    "language": _meta(archive, "Language"),
                    "articles": archive.article_count,
                    "size": file.stat().st_size,
                    "search": bool(archive.has_fulltext_index),
                    "main": archive.main_entry.get_item().path if archive.has_main_entry else "",
                }
            )
        except Exception as error:  # a broken or half-copied file: left out, not fatal
            logger.info(f"Reference book {file.name} cannot be read: {error}")
    return sorted(found, key=lambda b: b["title"].lower())


def item(book: str, path: str) -> Tuple[bytes, str]:
    """An article, picture or script of ``book``: (its bytes, its type). KeyError if none."""
    archive = _archive(book)
    if not path:
        entry = archive.main_entry
    elif archive.has_entry_by_path(path):
        entry = archive.get_entry_by_path(path)
    else:
        raise KeyError(path)
    found = entry.get_item()  # follows a redirect
    return bytes(found.content), str(found.mimetype)


def main_path(book: str) -> str:
    """The path of ``book``'s front page. KeyError if it has none."""
    archive = _archive(book)
    if not archive.has_main_entry:
        raise KeyError(book)
    return str(archive.main_entry.get_item().path)


def icon(book: str) -> Optional[bytes]:
    try:
        return bytes(_archive(book).get_illustration_item(48).content)
    except Exception:
        return None


def search(query: str, book: str = "", limit: int = 30) -> List[Dict[str, str]]:
    """Articles matching ``query``: by their words where a book can say, else by title."""
    from libzim.search import Query, Searcher  # pyright: ignore[reportMissingImports]
    from libzim.suggestion import SuggestionSearcher  # pyright: ignore[reportMissingImports]

    query = query.strip()
    if not query:
        return []
    chosen = [b for b in books() if not book or b["id"] == book]
    each = max(5, limit // max(1, len(chosen)))
    results: List[Dict[str, str]] = []
    for info in chosen:
        archive = _archive(info["id"])
        try:
            # titles first ("spl" finds Splints), then articles that only mention the words
            paths = [
                str(p) for p in SuggestionSearcher(archive).suggest(query).get_results(0, each)
            ]
            if archive.has_fulltext_index:
                found = Searcher(archive).search(Query().set_query(query)).get_results(0, each)
                paths += [str(getattr(hit, "path", hit)) for hit in found]
        except Exception as error:
            logger.info(f"Could not search {info['id']}: {error}")
            continue
        paths = list(dict.fromkeys(paths))[:each]
        for path in paths:
            try:
                title = archive.get_entry_by_path(path).title
            except Exception:
                title = path
            results.append(
                {"book": info["id"], "book_title": info["title"], "path": path, "title": title}
            )
    return results[:limit]


def remove(book: str) -> None:
    if not _RE_BOOK.match(book):
        raise KeyError(book)
    with _lock:
        _open.pop(book, None)  # closed when the last reader lets go of it
    (folder() / f"{book}.zim").unlink()


def catalog(query: str, language: str = "") -> List[Dict[str, Any]]:
    """Books in the Kiwix catalog matching ``query`` (needs a connection)."""
    url = f"{CATALOG}?count=40&q={quote(query.strip())}"
    if language:
        url += f"&lang={quote(language)}"
    root = ElementTree.fromstring(ctx.http.get(url))
    found: List[Dict[str, Any]] = []
    for entry in root.iter(f"{_ATOM}entry"):
        link = next(
            (
                one
                for one in entry.iter(f"{_ATOM}link")
                if (one.get("type") or "") == "application/x-zim"
            ),
            None,
        )
        if link is None or not link.get("href"):
            continue
        href = str(link.get("href"))
        found.append(
            {
                "title": (entry.findtext(f"{_ATOM}title") or "").strip(),
                "summary": (entry.findtext(f"{_ATOM}summary") or "").strip(),
                "language": (entry.findtext(f"{_ATOM}language") or "").strip(),
                "url": href[: -len(".meta4")] if href.endswith(".meta4") else href,
                "size": int(link.get("length") or 0),
            }
        )
    return found


def fetch(url: str) -> Dict[str, Any]:
    """Start downloading the ZIM file at ``url`` into the reference folder."""
    name = url.rstrip("/").rsplit("/", 1)[-1]
    if not url.startswith("https://") or not name.endswith(".zim") or not _RE_BOOK.match(name[:-4]):
        raise ValueError("That is not a Kiwix .zim download")
    with _lock:
        if _state.get("running"):
            raise ValueError(f"Already downloading {_state.get('name')}")
        _state.clear()
        _state.update(running=True, name=name, done=0, total=0, error="")
        _stop.clear()
    threading.Thread(target=_download, args=(url, name), daemon=True, name="reference").start()
    return status()


def _download(url: str, name: str) -> None:
    target = folder() / name
    part = target.with_name(f"{name}.part")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        have = part.stat().st_size if part.is_file() else 0
        headers = {"Range": f"bytes={have}-"} if have else {}
        # not through ctx.http: its one session is held for the whole of a download of hours
        with requests.Session() as sess:
            with sess.get(url, headers=headers, stream=True, timeout=60) as resp:
                resp.raise_for_status()
                if have and resp.status_code != 206:
                    have = 0  # the server would not carry on: from the start
                total = have + int(resp.headers.get("Content-Length") or 0)
                with _lock:
                    _state.update(done=have, total=total)
                with open(part, "ab" if have else "wb") as out:
                    for chunk in resp.iter_content(_CHUNK):
                        if _stop.is_set():
                            return  # the part is kept: the next try carries on from it
                        out.write(chunk)
                        with _lock:
                            _state["done"] += len(chunk)
        part.replace(target)
        logger.info(f"Reference book {name} downloaded")
    except Exception as error:
        logger.warning(f"Could not download {name}: {error}")
        with _lock:
            _state["error"] = str(error)
    finally:
        with _lock:
            _state["running"] = False


def stop() -> None:
    with _lock:
        _stop.set()


def status() -> Dict[str, Any]:
    with _lock:
        return dict(_state)
