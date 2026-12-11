"""Download folders the app keeps an eye on, adding what lands in them.

Whatever program saves into a watched folder, each thing in it (a file, or a
folder of them) is added once it has finished arriving: its size and times
the same at two looks a minute apart, with no half-downloaded file in it.
Videos go in as films and shows, music and audiobooks as albums, CBZ and CBR
as comics, each the way "Add from this computer" adds them, then films and
shows get their details looked up. Added again when it changes (a new episode
in a show's folder), brought up to date. The originals are left where they
are. The list is kept in the library's folder, so it goes where the library goes.
"""

import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from ..context import ctx

logger = logging.getLogger(__name__)

LIST = "watch.json"
EVERY = 60  # seconds between looks
RECENT = 20
DEPTH = 6
# what download programs name a file while it is still arriving
PARTIAL = (".part", ".partial", ".crdownload", ".download", ".tmp", ".!qb", ".!ut", ".aria2")

_lock = threading.Lock()
_stop = threading.Event()
_started = False
_seen: Dict[str, Tuple[int, float]] = {}  # each thing's look the last time: ready when it holds


def _list_file() -> Path:
    return Path(ctx.config.app.app_dir) / LIST  # read each time: the library can move


def load() -> Dict[str, Any]:
    try:
        kept = json.loads(_list_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        kept = {}
    kept = kept if isinstance(kept, dict) else {}
    return {
        "folders": list(kept.get("folders") or []),
        "done": dict(kept.get("done") or {}),
        "recent": list(kept.get("recent") or []),
    }


def _save(kept: Dict[str, Any]) -> None:
    file = _list_file()
    part = file.with_name(f"{file.name}.part")
    part.write_text(json.dumps(kept, indent=1), encoding="utf-8")
    os.replace(part, file)


def _files(path: Path) -> List[Path]:
    if path.is_file():
        return [path]
    found: List[Path] = []
    for root, dirs, names in os.walk(path):
        if len(Path(root).relative_to(path).parts) >= DEPTH:
            dirs.clear()
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        found += [Path(root) / n for n in names if not n.startswith(".")]
    return found


def look(path: Path) -> Optional[Tuple[int, float]]:
    """Its size and newest time, or None while something in it is still arriving."""
    size, newest = 0, 0.0
    for file in _files(path):
        if file.name.lower().endswith(PARTIAL):
            return None
        try:
            st = file.stat()
        except OSError:
            return None
        size += st.st_size
        newest = max(newest, st.st_mtime)
    return size, newest


def kinds(path: Path) -> List[str]:
    """What it holds that the app can add: "videos", "audio", "comics"."""
    from .own_audio import AUDIO_SUFFIXES
    from .own_comics import SUFFIXES as COMIC_SUFFIXES
    from .own_videos import VIDEO_SUFFIXES

    names = [f.name.lower() for f in _files(path)]
    return [
        kind
        for kind, suffixes in (
            ("videos", VIDEO_SUFFIXES),
            ("audio", AUDIO_SUFFIXES),
            ("comics", COMIC_SUFFIXES),
        )
        if any(n.endswith(suffixes) for n in names)
    ]


def _add(path: Path, kind: str) -> int:
    """Add what of ``kind`` is at ``path``; how many titles."""
    if kind == "videos":
        from . import own_videos

        stats = own_videos.add(path, signal=_stop)
        return stats.novels + stats.updated
    if kind == "comics":
        from . import own_comics

        found = own_comics.plans(path)
        for series in found:
            own_comics._add_series(series)
        return len(found)
    from . import own_audio
    from .hls import ffmpeg

    albums = own_audio.plans(path)
    exe = ffmpeg() or ""
    for album in albums:
        book = any(t.file.suffix.lower() == ".m4b" for t in album.tracks)
        own_audio._add_album(exe, album, "audiobook" if book else "music")
    return len(albums)


def _details() -> None:
    from . import metadata

    for novel_id in metadata.titles_wanting():
        if _stop.is_set():
            return
        try:
            metadata.apply(novel_id, _stop)
        except Exception as error:  # no signal: Fix match or Get everything later
            logger.info(f"Details for {novel_id}: {error}")


def _record(key: str, now: Tuple[int, float], note: Dict[str, Any]) -> None:
    with _lock:  # read afresh: folders may have been added or removed meanwhile
        kept = load()
        kept["done"][key] = list(now)
        if len(note) > 2:
            kept["recent"] = [note] + kept["recent"][: RECENT - 1]
        _save(kept)


def check() -> int:
    """One look through the watched folders: add what has finished arriving."""
    kept = load()
    added = 0
    videos = False
    for folder in kept["folders"]:
        try:
            entries = sorted(Path(folder).iterdir())
        except OSError:
            continue  # its drive is out: looked at again next time
        for entry in entries:
            if _stop.is_set():
                return added
            key = str(entry)
            if entry.name.startswith(".") or entry.name.lower().endswith(PARTIAL):
                continue
            now = look(entry)
            before = _seen.get(key)
            if now is None:
                _seen.pop(key, None)
                continue
            _seen[key] = now
            if now != before or kept["done"].get(key) == list(now):
                continue  # still arriving, or added already
            note: Dict[str, Any] = {"name": entry.name, "at": time.time()}
            try:
                found = kinds(entry)
                for kind in found:
                    note[kind] = _add(entry, kind)
                videos = videos or "videos" in found
                added += 1 if found else 0
            except Exception as error:
                logger.warning(f"Could not add {entry}: {error}", exc_info=True)
                note["error"] = str(error)[:300]
            _record(key, now, note)
    if videos:
        _details()
    return added


def _forget(kept: Dict[str, Any], folder: str) -> None:
    inside = f"{folder.rstrip(os.sep)}{os.sep}"
    kept["done"] = {k: v for k, v in kept["done"].items() if not k.startswith(inside)}


def add(path: Path) -> Dict[str, Any]:
    if not path.is_absolute() or not path.is_dir():
        raise ValueError(f"{path} is not a folder on this computer")
    with _lock:
        kept = load()
        if str(path) not in kept["folders"]:
            kept["folders"].append(str(path))
            _save(kept)
    return status()


def remove(path: str) -> Dict[str, Any]:
    with _lock:
        kept = load()
        kept["folders"] = [f for f in kept["folders"] if f != path]
        _forget(kept, path)
        _save(kept)
    return status()


def status() -> Dict[str, Any]:
    kept = load()
    return {"folders": kept["folders"], "recent": kept["recent"], "every": EVERY}


def _loop() -> None:
    while not _stop.wait(EVERY):
        try:
            check()
        except Exception as error:
            logger.warning(f"Watched folders: {error}", exc_info=True)


def watch() -> None:
    """Look through the watched folders every minute while the app runs."""
    global _started
    if not _started:
        _started = True
        threading.Thread(target=_loop, daemon=True, name="watch-folders").start()


def stop() -> None:
    _stop.set()
