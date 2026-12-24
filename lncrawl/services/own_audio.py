"""Music and audiobook files from this computer, kept in the library for good.

Streaming apps' downloads stop playing after a month with no signal; these are
the files themselves. A folder of audio files is one title: an album (each file
a track) or an audiobook (each file a part). What their tags say (album,
artist, track number, title) is used where they have it; else the folder's and
the files' names. A file on the library's own drive is linked, not copied.
"""

from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
from typing import Any, Dict, List, Literal, Optional, Tuple

from ..context import ctx
from ..dao import Novel
from ..utils.file_tools import files_in, link_into_place, natural_key, safe_filename
from .hls import ffmpeg
from .importer import ParsedBook, ParsedChapter, _sync_structure, _upsert_novel, _write_chapters

logger = logging.getLogger(__name__)

Kind = Literal["music", "audiobook"]
OWN_HOST = "audio.local"
TAGS = {"music": "Music", "audiobook": "Audiobook"}
AUDIO_SUFFIXES = (".mp3", ".m4a", ".m4b", ".aac", ".flac", ".ogg", ".opus", ".wav", ".wma")
COVER_NAMES = ("cover", "folder", "front", "albumart")
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")
DEPTH = 6

_RE_NUMBER = re.compile(r"(\d+)")
_RE_DISC = re.compile(r"(?i)^(?:cd|dis[ck])\s*(\d+)$")
_RE_META = re.compile(r"^\s{4}(\w+)\s*:\s?(.*)$")

_lock = threading.Lock()
_stop = threading.Event()
_state: Dict[str, Any] = {
    "running": False,
    "titles": 0,
    "done": 0,
    "files": 0,
    "failed": 0,
    "current": "",
    "error": "",
}


@dataclass
class Track:
    file: Path
    title: str
    disc: int = 0
    number: int = 0
    named: bool = False  # by its own tag, not by its file


@dataclass
class Album:
    title: str
    artist: str
    folder: Path
    tracks: List[Track] = field(default_factory=list)


def _first_number(value: str) -> int:
    found = _RE_NUMBER.search(value or "")
    return int(found.group(1)) if found else 0


def tags_of(exe: str, file: Path) -> Dict[str, str]:
    """The file's own tags (title, artist, album, track, disc…), as ffmpeg reads them."""
    found = subprocess.run([exe, "-hide_banner", "-i", str(file)], capture_output=True, text=True)
    tags: Dict[str, str] = {}
    inside = False
    for line in found.stderr.splitlines():
        if line.startswith("  Metadata:"):
            inside = True
            continue
        if inside:
            meta = _RE_META.match(line)
            if not meta:
                break  # the file's own block ends where its streams begin
            tags.setdefault(meta.group(1).lower(), meta.group(2).strip())
    return tags


def plans(path: Path) -> List[Album]:
    """The albums (or books) at ``path``: grouped by their album tag, else their folder."""
    exe = ffmpeg()
    if not exe:
        raise ValueError("ffmpeg is missing: it is needed to read the files' tags")
    files = [path] if path.is_file() else files_in(path, AUDIO_SUFFIXES, DEPTH)
    if not files:
        raise ValueError(f"No music or audiobook files in {path}")
    albums: Dict[Tuple[str, str], Album] = {}
    for file in files:
        tags = tags_of(exe, file)
        album = tags.get("album") or (file.parent.name if path.is_dir() else file.stem)
        artist = tags.get("album_artist") or tags.get("artist") or ""
        # a disc's folder ("CD2") of an album untagged: its album is the folder above
        folder = _RE_DISC.match(file.parent.name)
        if not tags.get("album") and folder:
            album = file.parent.parent.name
        key = (album.casefold(), (tags.get("album_artist") or "").casefold())
        found = albums.setdefault(key, Album(album, artist, file.parent))
        found.tracks.append(
            Track(
                file=file,
                title=tags.get("title") or file.stem,
                disc=_first_number(tags.get("disc", "")) or (int(folder.group(1)) if folder else 0),
                number=_first_number(tags.get("track", "")),
                named=bool(tags.get("title")),
            )
        )
    for album in albums.values():
        album.tracks.sort(key=lambda t: (t.disc, t.number or 10**6, natural_key(str(t.file))))
    return list(albums.values())


def _cover(exe: str, album: Album) -> Optional[bytes]:
    for file in sorted(album.folder.iterdir(), key=lambda f: f.name.lower()):
        if file.stem.lower() in COVER_NAMES and file.suffix.lower() in IMAGE_SUFFIXES:
            return file.read_bytes()
    # else the picture inside the first track, if it has one
    out = subprocess.run(
        [exe, "-loglevel", "error", "-i", str(album.tracks[0].file), "-an", "-frames:v", "1"]
        + ["-c:v", "mjpeg", "-f", "image2", "-"],
        capture_output=True,
    )
    return out.stdout or None


def _place(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file() and target.stat().st_size == source.stat().st_size:
        return  # here already: added before
    # the one there before stays until this one is whole
    if not link_into_place(source, target):
        part = target.with_name(f"{target.name}.part")
        shutil.copyfile(source, part)
        os.replace(part, target)


def audio_file(novel_id: str, serial: int, suffix: str) -> str:
    return f"novels/{novel_id}/audio/{serial:06}{suffix.lower()}"


def _stored(novel_id: str) -> Dict[int, Path]:
    """The tracks' files the library has of a title, by their numbers."""
    folder = ctx.files.resolve(audio_file(novel_id, 0, ".mp3")).parent
    return {int(f.stem): f for f in folder.glob("*.*") if f.stem.isdigit()}


def _serials(novel: Novel, tracks: List[Track], created: bool) -> List[int]:
    """Each track's number in the library: one added before keeps its own, a new one goes after.

    Known by disc, number and title, not by its place: an album added a disc or a track at a
    time wrote each over the ones before. Where that says too little (a file with no tags in
    no disc's folder), or the track was added before this was kept, only the same size is the
    same track: one too many can be deleted, one written over is gone.

    shortcut: a disc added late goes after the others, not in its place
    """
    if created:
        return list(range(1, len(tracks) + 1))
    kept: Dict[str, Any] = novel.extra.get("tracks") or {}
    files = _stored(novel.id)
    free = {c.serial: c.title for c in ctx.chapters.list(novel_id=novel.id)}
    last = max(free, default=0)
    found: List[int] = []
    for track in tracks:
        size = track.file.stat().st_size
        own: Optional[int] = None
        for serial, title in free.items():
            known = kept.get(str(serial))
            if known != _key(track) if known else title != track.title:
                continue
            same = serial in files and files[serial].stat().st_size == size
            if same or (known and (track.named or track.disc)):
                own = serial
                break
        if own is None:
            last += 1
            own = last
        else:
            del free[own]
        found.append(own)
    return found


def _key(track: Track) -> List[Any]:
    return [track.disc, track.number, track.title]


def _add_album(exe: str, album: Album, kind: Kind) -> None:
    slug = safe_filename(f"{album.artist} {album.title}").strip().replace(" ", "-").lower()
    book = ParsedBook(
        title=album.title,
        source_url=f"https://{OWN_HOST}/{kind}/{slug or 'audio'}",
        authors=album.artist or None,
        tags=[TAGS[kind]],
    )
    novel, created = _upsert_novel(book, album.title)
    if not ctx.files.exists(novel.cover_file):
        try:
            cover = _cover(exe, album)
            if cover:
                ctx.files.save(novel.cover_file, cover)
        except Exception as error:
            logger.info(f"No cover for {album.title}: {error}")
    ctx.tags.insert(book.tags)
    kept: Dict[str, Any] = dict(novel.extra.get("tracks") or {})
    before = _stored(novel.id)
    for serial, track in zip(_serials(novel, album.tracks, created), album.tracks):
        if _stop.is_set():
            return
        with _lock:
            _state["current"] = track.file.name
        name = audio_file(novel.id, serial, track.file.suffix)
        try:
            _place(track.file, ctx.files.resolve(name))
        except Exception as error:
            logger.warning(f"Could not add {track.file}: {error}")
            with _lock:
                _state["failed"] += 1
            continue
        old = before.get(serial)
        if old is not None and old.name != Path(name).name:
            old.unlink(missing_ok=True)  # the same track, as another sort of file
        kept[str(serial)] = _key(track)
        body = f'<p><audio controls preload="metadata" src="audio/{Path(name).name}"></audio></p>'
        book.chapters.append(ParsedChapter(serial=serial, title=track.title, body=body))
        with _lock:
            _state["files"] += 1
    novel.extra = {**novel.extra, "tracks": kept}  # saved with the novel just below
    rows = _sync_structure(novel, book, created)
    for chapter in book.chapters:
        row = rows.get(chapter.serial)
        if row is not None and row.is_done:
            ctx.files.save_text(row.content_file, chapter.body)  # its file may be of another sort
    _write_chapters(novel, book, rows, _stop)


def _run(path: Path, kind: Kind) -> None:
    try:
        exe = ffmpeg() or ""
        albums = plans(path)
        with _lock:
            _state["titles"] = len(albums)
        for album in albums:
            if _stop.is_set():
                break
            try:
                _add_album(exe, album, kind)
            except Exception as error:
                logger.warning(f"Could not add {album.title}: {error}", exc_info=True)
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


def start(path: Path, kind: Kind) -> Dict[str, Any]:
    if kind not in TAGS:
        raise ValueError(f"Add music or audiobooks, not {kind}")
    if not path.is_absolute() or not path.exists():
        raise ValueError(f"{path} cannot be found")
    with _lock:
        if _state["running"]:
            raise ValueError("Already adding music or audiobooks: wait for it to finish")
        _stop.clear()
        _state.update(running=True, titles=0, done=0, files=0, failed=0, current="", error="")
    threading.Thread(target=_run, args=(path, kind), daemon=True, name="own-audio").start()
    return status()
