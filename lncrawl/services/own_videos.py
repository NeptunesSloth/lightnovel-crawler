"""Movies and TV shows already on this computer, added to the library.

A film is one video; a show is a folder of them, in season folders or named
``S01E02``. Each becomes what an anime downloaded from a site is: a novel
whose chapters are players for videos kept at ``novels/<id>/videos/``, so the
Reader plays it, remembers where watching stopped, and the library ZIP
carries it to another machine.

A video that is an MP4 already is linked into the library when it is on the
same drive (no second copy of a 40 GB show), else copied. Another kind (MKV,
AVI, WebM, MOV) is put into an MP4 by the ffmpeg that comes with the app: with
its picture as it is where an MP4 can hold it, made again as H.264 where not.
"""

from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import re
import subprocess
from threading import Event
from typing import Callable, Dict, List, Literal, Optional, Tuple

from ..context import ctx
from ..exceptions import AbortedException
from ..utils.file_tools import atomic_write, safe_filename
from .crawler import video_file
from .importer import (
    ImportStats,
    ParsedBook,
    ParsedChapter,
    ProgressFn,
    _sync_structure,
    _upsert_novel,
    _write_chapters,
)

logger = logging.getLogger(__name__)

# where a title added from this computer says it is from: it has no site
OWN_HOST = "videos.local"
MOVIE_TAG = "Movie"
SHOW_TAG = "TV Show"

PLAYS_AS_IS = (".mp4", ".m4v")
VIDEO_SUFFIXES = PLAYS_AS_IS + (".mkv", ".webm", ".avi", ".mov", ".ts", ".wmv", ".flv")
SUBTITLE_SUFFIXES = (".vtt", ".srt")
COVER_NAMES = ("poster", "cover", "folder", "fanart")
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")
# folders of a show looked into for its episodes: the show's own, and its seasons'
DEPTH = 2

Kind = Literal["movie", "tv"]

_RE_SEASON_FOLDER = re.compile(r"(?:season|series|staffel|saison|s)[ ._-]*0*(\d{1,3})\b", re.I)
_RE_SXXEYY = re.compile(r"\bS(\d{1,2})[ ._-]*E(\d{1,3})\b", re.I)
_RE_NXNN = re.compile(r"\b(\d{1,2})x(\d{2,3})\b")
_RE_EPISODE = re.compile(r"\b(?:episode|ep|e)[ ._-]*(\d{1,3})\b", re.I)
_RE_NUMBER = re.compile(r"(\d+)")
_RE_LANGUAGE = re.compile(r"\.([a-z]{2,3}(?:-[a-z]{2,4})?)$", re.I)
# what a file name carries that is no part of the title
_RE_JUNK = re.compile(
    r"\b(2160p|1080p|720p|480p|4k|uhd|hdr|bluray|blu-ray|brrip|bdrip|webrip|web-dl|webdl|hdtv|"
    r"dvdrip|x264|x265|h264|h265|hevc|aac|ac3|dts|10bit|remux|proper|repack)\b.*$",
    re.I,
)


@dataclass
class OwnEpisode:
    file: Path
    season: int
    number: int  # its number in its season, as named or by its place
    title: str
    subtitles: List[Tuple[str, Path]] = field(default_factory=list)  # (language, file)


@dataclass
class OwnTitle:
    """What was found at a path: a film, or a show and its episodes in order."""

    kind: Kind
    title: str
    episodes: List[OwnEpisode]
    cover: Optional[Path] = None

    @property
    def size(self) -> int:
        return sum(episode.file.stat().st_size for episode in self.episodes)

    @property
    def seasons(self) -> List[int]:
        return sorted({episode.season for episode in self.episodes})


def _natural(name: str) -> List[object]:
    return [int(part) if part.isdigit() else part.casefold() for part in _RE_NUMBER.split(name)]


def clean_title(name: str) -> str:
    """A title from a file or folder name: "The.Big.Sleep.1946.1080p.BluRay" -> "The Big Sleep 1946"."""
    text = re.sub(r"[._]+", " ", name)
    text = re.sub(
        r"[\[\(][^\]\)]*[\]\)]",
        lambda m: m.group(0) if re.search(r"\d{4}", m.group(0)) else " ",
        text,
    )
    text = _RE_JUNK.sub("", text)
    return " ".join(text.split()).strip(" -") or name


def _videos_in(folder: Path, depth: int = DEPTH) -> List[Path]:
    found: List[Path] = []
    try:
        entries = sorted(os.scandir(folder), key=lambda entry: _natural(entry.name))
    except OSError:
        return found
    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.is_file() and entry.name.lower().endswith(VIDEO_SUFFIXES):
            # a sample or a trailer beside a film is not an episode of it
            if not re.search(r"\b(sample|trailer)\b", entry.name, re.I):
                found.append(Path(entry.path))
        elif entry.is_dir() and depth > 1:
            found.extend(_videos_in(Path(entry.path), depth - 1))
    return found


def _subtitles_of(video: Path) -> List[Tuple[str, Path]]:
    """The subtitle files beside a video that are named for it: (language, file)."""
    found: List[Tuple[str, Path]] = []
    try:
        names = sorted(os.listdir(video.parent))
    except OSError:
        return found
    seen = set()
    for name in names:
        if not name.lower().endswith(SUBTITLE_SUFFIXES) or not name.startswith(f"{video.stem}."):
            continue
        middle = name[len(video.stem) : name.rfind(".")]  # "", ".en", ".eng.forced"
        match = _RE_LANGUAGE.search(middle.split(".forced")[0])
        language = (match.group(1).lower() if match else "und")[:8]
        if language in seen:
            continue
        seen.add(language)
        found.append((language, video.parent / name))
    return found


def _cover_of(folder: Path) -> Optional[Path]:
    try:
        names = {name.lower(): name for name in os.listdir(folder)}
    except OSError:
        return None
    for stem in COVER_NAMES:
        for suffix in IMAGE_SUFFIXES:
            if f"{stem}{suffix}" in names:
                return folder / names[f"{stem}{suffix}"]
    return None


def _placed(file: Path, root: Path) -> Tuple[Optional[int], Optional[int], str]:
    """What a file's name and folder say of it: (season, episode, what is left of its name)."""
    stem = file.stem
    season: Optional[int] = None
    number: Optional[int] = None
    rest = ""
    match = _RE_SXXEYY.search(stem) or _RE_NXNN.search(stem)
    if match:
        season, number = int(match.group(1)), int(match.group(2))
        rest = stem[match.end() :]
    else:
        match = _RE_EPISODE.search(stem)
        if match:
            number = int(match.group(1))
            rest = stem[match.end() :]
    if season is None and file.parent != root:
        folder = _RE_SEASON_FOLDER.search(file.parent.name)
        if folder:
            season = int(folder.group(1))
        elif file.parent.name.lower() in ("specials", "extras"):
            season = 0
    return season, number, clean_title(rest).strip(" -:") if rest.strip(" ._-") else ""


def plan(path: Path, title: Optional[str] = None, kind: Optional[Kind] = None) -> OwnTitle:
    """What is at ``path``, as it would be added. ValueError says why it cannot be."""
    if path.is_file():
        if not path.name.lower().endswith(VIDEO_SUFFIXES):
            raise ValueError(f"{path.name} is not a video this app can add")
        files = [path]
        root = path.parent
        named = clean_title(path.stem)
        cover = None
    elif path.is_dir():
        files = _videos_in(path)
        if not files:
            raise ValueError(f"No videos were found in {path} or the folders in it")
        root = path
        named = clean_title(path.name)
        cover = _cover_of(path)
    else:
        raise ValueError(f"{path} cannot be found")

    found: Kind = kind or ("movie" if len(files) == 1 else "tv")
    if found == "movie":
        if len(files) > 1:
            # a film in parts, or a folder of films: the biggest is the film
            files = [max(files, key=lambda file: file.stat().st_size)]
        episode = OwnEpisode(files[0], 1, 1, title or named, _subtitles_of(files[0]))
        return OwnTitle("movie", title or named, [episode], cover)

    episodes: List[OwnEpisode] = []
    counted: Dict[int, int] = {}
    for file in files:
        season, number, rest = _placed(file, root)
        season = 1 if season is None else season
        counted[season] = counted.get(season, 0) + 1
        number = number if number is not None else counted[season]
        episodes.append(OwnEpisode(file, season, number, rest, _subtitles_of(file)))
    # the season is said where there are several: two called "Episode 1" told nothing apart
    several = len({episode.season for episode in episodes if episode.season}) > 1
    for episode in episodes:
        if episode.season == 0:
            name = f"Special {episode.number}"
        elif several:
            name = f"Season {episode.season} Episode {episode.number}"
        else:
            name = f"Episode {episode.number}"
        episode.title = name + (f": {episode.title}" if episode.title else "")
    episodes.sort(key=lambda e: (e.season == 0, e.season, e.number, _natural(e.file.name)))
    return OwnTitle("tv", title or named, episodes, cover)


# --------------------------------------------------------------------------- #
#                            Into the library                                  #
# --------------------------------------------------------------------------- #


def _vtt(file: Path) -> str:
    """A subtitle file as WebVTT, which is what a browser's player reads."""
    raw = file.read_bytes()
    for encoding in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.lstrip().startswith("WEBVTT"):
        return text
    # SubRip: the same cues, with a comma before the milliseconds
    text = re.sub(r"(\d{2}:\d{2}:\d{2}),(\d{3})", r"\1.\2", text)
    return "WEBVTT\n\n" + text.strip() + "\n"


def _copy(source: Path, target: Path, signal: Event, moved: Callable[[int], None]) -> None:
    with source.open("rb") as src, atomic_write(target) as dst:
        while True:
            if signal.is_set():
                raise AbortedException()
            chunk = src.read(4 * 1024 * 1024)
            if not chunk:
                break
            dst.write(chunk)
            moved(len(chunk))


def _into_mp4(source: Path, target: Path, signal: Event) -> None:
    """Put a video of another kind into an MP4, changing as little of it as will do."""
    from .hls import ffmpeg

    tool = ffmpeg()
    if not tool:
        raise ValueError(
            f"{source.suffix[1:].upper()} videos are put into MP4 with ffmpeg, which is not "
            "installed on this computer"
        )
    part = target.with_name(f"{target.name}.part.mp4")
    said = "no reason given"
    try:
        # as it is; with its sound made AAC; then, for a picture no MP4 or
        # browser takes (VP8, Xvid, WMV), made again as H.264: slow, and watched
        ways = (
            ["-c:v", "copy", "-c:a", "copy"],
            ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k"],
            ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p"]
            + ["-c:a", "aac", "-b:a", "192k"],
        )
        for way in ways:
            if signal.is_set():
                raise AbortedException()
            command = [
                tool,
                "-v",
                "error",
                "-y",
                "-i",
                str(source),
                "-map",
                "0:v:0",
                "-map",
                "0:a?",
            ]
            command += [*way, "-sn", "-movflags", "+faststart", str(part)]
            done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True)
            if done.returncode == 0 and part.is_file() and part.stat().st_size:
                os.replace(part, target)
                return
            said = ((done.stderr or "").strip().splitlines() or [said])[-1][:200]
        raise ValueError(f"{source.name} could not be put into an MP4: {said}")
    finally:
        part.unlink(missing_ok=True)


def _frame_of(video: Path) -> Optional[bytes]:
    """A picture from a video, for the cover of one that came with none."""
    from .hls import ffmpeg

    tool = ffmpeg()
    if not tool:
        return None
    shot = video.with_name(f"{video.name}.cover.jpg")
    try:
        # a little way in (past the titles and a black first frame); the start of a short one
        for at in ("120", "10", "0"):
            command = [tool, "-v", "error", "-y", "-ss", at, "-i", str(video), "-frames:v", "1"]
            command += ["-vf", "scale=-2:900,crop=600:900", "-q:v", "3", str(shot)]
            done = subprocess.run(
                command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120
            )
            if done.returncode == 0 and shot.is_file() and shot.stat().st_size:
                return shot.read_bytes()
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        shot.unlink(missing_ok=True)
    return None


def _place(source: Path, target: Path, signal: Event, moved: Callable[[int], None]) -> None:
    """Have ``source`` in the library as the MP4 ``target``."""
    size = source.stat().st_size
    target.parent.mkdir(parents=True, exist_ok=True)
    as_is = source.suffix.lower() in PLAYS_AS_IS
    if as_is and target.is_file() and target.stat().st_size == size:
        moved(size)
        return  # here already: added before
    if not as_is:
        if not target.is_file():
            _into_mp4(source, target, signal)
        moved(size)
        return
    target.unlink(missing_ok=True)
    try:
        os.link(source, target)  # the same drive: the library's name for the same file
        moved(size)
    except OSError:
        _copy(source, target, signal, moved)


def add(
    path: Path,
    title: Optional[str] = None,
    kind: Optional[Kind] = None,
    signal: Optional[Event] = None,
    on_progress: Optional[ProgressFn] = None,
) -> ImportStats:
    """Add the film or show at ``path`` to the library; added again, it is brought up to date."""
    signal = signal or Event()
    found = plan(path, title, kind)
    stats = ImportStats()
    stats.books = len(found.episodes)
    stats.size = found.size

    def report(name: str) -> None:
        if on_progress:
            try:
                on_progress(name, stats)
            except Exception as error:
                logger.warning(f"Could not report progress: {error}")

    slug = safe_filename(found.title).strip().replace(" ", "-").lower() or "video"
    book = ParsedBook(
        title=found.title,
        source_url=f"https://{OWN_HOST}/{found.kind}/{slug}",
        tags=[MOVIE_TAG if found.kind == "movie" else SHOW_TAG],
    )
    if found.kind == "tv":
        book.volumes = [
            (season, "Specials" if season == 0 else f"Season {season}") for season in found.seasons
        ]
    novel, created = _upsert_novel(book, path.name)
    if found.cover is not None:
        try:
            ctx.files.save(novel.cover_file, found.cover.read_bytes())
        except Exception as error:
            logger.warning(f"Could not store the cover for {novel.title}: {error}")
    ctx.tags.insert(book.tags)

    listed: List[ParsedChapter] = []
    for serial, episode in enumerate(found.episodes, start=1):
        if signal.is_set():
            raise AbortedException()
        report(episode.file.name)
        size = episode.file.stat().st_size

        def moved(count: int) -> None:
            stats.size_read += count
            report(episode.file.name)

        before = stats.size_read
        target = ctx.files.resolve(video_file(novel.id, serial))
        chapter = ParsedChapter(serial=serial, title=episode.title, body="")
        if found.kind == "tv":
            chapter.volume = episode.season
        listed.append(chapter)
        try:
            _place(episode.file, target, signal, moved)
        except AbortedException:
            raise
        except Exception as error:
            logger.warning(f"Could not add {episode.file}: {error}", exc_info=True)
            stats.fail(type(error).__name__, episode.file.name, str(error))
            stats.size_read = before + size
            stats.read += 1
            continue
        stats.size_read = before + size
        tracks = ""
        for language, file in episode.subtitles:
            try:
                name = f"{target.stem}.{language}.vtt"
                target.with_name(name).write_text(_vtt(file), encoding="utf-8")
            except Exception as error:
                logger.info(f"Subtitles {file.name} were not added: {error}")
                continue
            first = " default" if not tracks else ""
            label = "Subtitles" if language == "und" else language
            tracks += (
                f'<track kind="subtitles" srclang="{language}" label="{label}" '
                f'src="videos/{name}"{first}>'
            )
        chapter.body = (
            f'<p><video controls preload="metadata" src="videos/{target.name}">{tracks}</video></p>'
        )
        stats.read += 1
        report(episode.file.name)

    if found.cover is None and not ctx.files.exists(novel.cover_file):
        first = next((c for c in listed if c.body), None)
        frame = _frame_of(ctx.files.resolve(video_file(novel.id, first.serial))) if first else None
        if frame:
            try:
                ctx.files.save(novel.cover_file, frame)
            except Exception as error:
                logger.warning(f"Could not store the cover for {novel.title}: {error}")

    book.chapters = listed
    rows = _sync_structure(novel, book, created)
    # the player of an episode added before is written again: its subtitles may be new
    for chapter in listed:
        row = rows.get(chapter.serial)
        if chapter.body and row is not None and row.is_done:
            ctx.files.save_text(row.content_file, chapter.body)
    stats.chapters += _write_chapters(novel, book, rows, signal)
    stats.attached += 1
    if created:
        stats.novels += 1
    else:
        stats.updated += 1
    return stats
