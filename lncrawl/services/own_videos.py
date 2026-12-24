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

import sqlmodel as sq

from ..context import ctx
from ..dao import Chapter
from ..exceptions import AbortedException
from ..utils.file_tools import atomic_write, link_into_place, natural_key, safe_filename
from . import episode_names, novel_fix, posters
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
# how deep a chosen folder is looked into: "Movies/Action/Heat (1995)/Disc 1/VIDEO"
DEPTH = 6
# folders of a film's bonus material, not the film; a show's "Specials" are its season 0
EXTRAS_FOLDERS = {
    "extras",
    "featurettes",
    "featurette",
    "behind the scenes",
    "deleted scenes",
    "interviews",
    "scenes",
    "shorts",
    "trailers",
    "trailer",
    "sample",
    "samples",
    "bonus",
    "other",
    "others",
}
# folders that say nothing of what is in them: a film is named by the folder above
PLAIN_FOLDERS = re.compile(
    r"^(video_ts|video|bdmv|stream|movie|(cd|dis[ck]|part)[ ._-]*\d+)$", re.I
)
SUBTITLE_FOLDERS = ("subs", "subtitles", "subtitle")
# subtitle files named for their language ("2_English.srt"), as releases put them in "Subs"
LANGUAGE_NAMES = {
    "english": "en",
    "spanish": "es",
    "french": "fr",
    "german": "de",
    "italian": "it",
    "portuguese": "pt",
    "brazilian": "pt",
    "japanese": "ja",
    "chinese": "zh",
    "korean": "ko",
    "russian": "ru",
    "arabic": "ar",
    "hindi": "hi",
    "dutch": "nl",
    "polish": "pl",
    "turkish": "tr",
    "swedish": "sv",
    "indonesian": "id",
    "vietnamese": "vi",
    "thai": "th",
}

Kind = Literal["movie", "tv"]

_RE_SEASON_FOLDER = re.compile(r"(?:season|series|staffel|saison|s)[ ._-]*0*(\d{1,3})\b", re.I)
# a season named anywhere in a folder's name: "Ben 10 Season 1", "Show.2005.S01.1080p"
_RE_SEASON_IN = re.compile(
    r"\b(?:season|series|staffel|saison)[ ._-]*0*(\d{1,3})\b|\bS0*(\d{1,2})(?![\dE])\b", re.I
)
# an episode numbered between dashes: "Ben 10 - 01 - Title", "Ben 10 - 101 - Title"
_RE_DASHED = re.compile(r"\s-\s*(\d{1,3})(?:\s*-\s|$)")
_RE_SXXEYY = re.compile(r"\bS(\d{1,2})[ ._-]*E(\d{1,3})\b", re.I)
_RE_NXNN = re.compile(r"\b(\d{1,2})x(\d{2,3})\b")
_RE_EPISODE = re.compile(r"\b(?:episode|ep|e)[ ._-]*(\d{1,3})\b", re.I)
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


def clean_title(name: str, keep: bool = True) -> str:
    """A title from a file or folder name: "The.Big.Sleep.1946.1080p.BluRay" -> "The Big Sleep 1946".

    ``keep``: a name that is all release tags is given back as it is; else as ""."""
    text = re.sub(r"[._]+", " ", name)
    text = re.sub(
        r"[\[\(][^\]\)]*[\]\)]",
        lambda m: m.group(0) if re.search(r"\d{4}", m.group(0)) else " ",
        text,
    )
    text = _RE_JUNK.sub("", text)
    return " ".join(text.split()).strip(" -") or (name if keep else "")


def _videos_in(folder: Path, depth: int = DEPTH) -> List[Path]:
    """Every video under ``folder``, in natural order, but a film's bonus material."""
    found: List[Path] = []
    try:
        entries = sorted(os.scandir(folder), key=lambda entry: natural_key(entry.name))
    except OSError:
        return found
    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.is_file() and entry.name.lower().endswith(VIDEO_SUFFIXES):
            # a sample or a trailer beside a film is not an episode of it
            if not re.search(r"\b(sample|trailer)\b", entry.name, re.I):
                found.append(Path(entry.path))
        elif entry.is_dir() and depth > 1 and entry.name.lower() not in EXTRAS_FOLDERS:
            found.extend(_videos_in(Path(entry.path), depth - 1))
    return found


def _subtitles_of(video: Path, alone: bool = True) -> List[Tuple[str, Path]]:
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
    for language, file in _subs_folder(video, alone):
        if language not in seen:
            seen.add(language)
            found.append((language, file))
    return found


def _subs_folder(video: Path, alone: bool) -> List[Tuple[str, Path]]:
    """Subtitles in a "Subs" folder beside a video, named for their language ("2_English.srt").

    "Subs/<the video's name>/" is the video's own. "Subs/" itself is only when the
    video is the one video in its folder: beside several, it is not known whose.
    """
    found: List[Tuple[str, Path]] = []
    try:
        named = [
            p for p in video.parent.iterdir() if p.is_dir() and p.name.lower() in SUBTITLE_FOLDERS
        ]
    except OSError:
        named = []
    for subs in named:
        for folder in (subs / video.stem, subs):
            if folder == subs and not alone:
                continue
            try:
                files = sorted(p for p in folder.iterdir() if p.suffix.lower() in SUBTITLE_SUFFIXES)
            except OSError:
                continue
            for file in files:
                words = re.findall(r"[a-z]+", file.stem.lower())
                language = next((LANGUAGE_NAMES[w] for w in words if w in LANGUAGE_NAMES), "und")
                found.append((language, file))
            if found:
                return found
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


def _placed(
    file: Path, root: Path, encoded: bool = True
) -> Tuple[Optional[int], Optional[int], str]:
    """What a file's name and folder say of it: (season, episode, what is left of its name).

    ``encoded``: a dashed "101" is season 1 episode 1, not episode 101.
    """
    stem = file.stem
    season: Optional[int] = None
    number: Optional[int] = None
    rest = ""
    match = _RE_SXXEYY.search(stem) or _RE_NXNN.search(stem)
    if match:
        season, number = int(match.group(1)), int(match.group(2))
        rest = stem[match.end() :]
    else:
        match = _RE_EPISODE.search(stem) or _RE_DASHED.search(stem)
        if match:
            number = int(match.group(1))
            rest = stem[match.end() :]
            if encoded and match.re is _RE_DASHED and number >= 100:
                season, number = divmod(number, 100)  # "101": season 1, episode 1
    if season is None and file.parent != root:
        folder = _season_of(file.parent.name)
        if folder is not None:
            season = folder
        elif file.parent.name.lower() in ("specials", "extras"):
            season = 0
    # what follows "S01E02": an episode's own name, or only release tags ("1080p.x264")
    return season, number, clean_title(rest, keep=False).strip(" -:")


def _season_of(name: str) -> Optional[int]:
    """The season a folder's name gives: "Season 2", "Ben 10 Season 2", "Show.S02.1080p"."""
    match = _RE_SEASON_IN.search(name)
    if match:
        return int(match.group(1) or match.group(2))
    match = _RE_SEASON_FOLDER.fullmatch(name.strip())
    return int(match.group(1)) if match else None


def _is_episode(file: Path, root: Path) -> bool:
    """Whether a video's name or folder says it is an episode of a show."""
    stem = file.stem
    if _RE_SXXEYY.search(stem) or _RE_NXNN.search(stem) or _RE_EPISODE.search(stem):
        return True
    if _RE_DASHED.search(stem) and not _RE_YEAR.search(stem):
        return True
    return any(
        _season_of(folder.name) is not None or folder.name.lower() == "specials"
        for folder in file.parents
        if folder != root and root in folder.parents
    )


def _film_folder(file: Path, root: Path) -> Path:
    """The folder a film is named by: its own, past "Disc 1", "VIDEO_TS" and the like."""
    folder = file.parent
    while folder != root and PLAIN_FOLDERS.match(folder.name.strip()) and root in folder.parents:
        folder = folder.parent
    return folder


def _show_folder(file: Path, root: Path) -> Path:
    """The folder a show is in: past its season folders, "Specials" and the like."""
    folder = file.parent
    while (
        folder != root
        and root in folder.parents
        and (
            _season_of(folder.name) is not None
            or folder.name.lower() in ("specials", *SUBTITLE_FOLDERS)
            or PLAIN_FOLDERS.match(folder.name.strip())
        )
    ):
        folder = folder.parent
    return folder


def _named_in_files(files: List[Path]) -> Optional[str]:
    """A show's name as its episode files all give it ("Bleach.TYBW.S01E01" -> "Bleach TYBW")."""
    names = set()
    for file in files:
        match = _RE_SXXEYY.search(file.stem) or _RE_NXNN.search(file.stem)
        if not match:
            return None
        names.add(clean_title(file.stem[: match.start()]).strip(" -._").casefold())
    if len(names) != 1:
        return None
    first = files[0].stem
    match = _RE_SXXEYY.search(first) or _RE_NXNN.search(first)
    named = clean_title(first[: match.start()]).strip(" -._") if match else ""
    return named or None


_RE_YEAR = re.compile(r"(?<!\d)(19[0-9]{2}|20[0-9]{2})(?!\d)")
_RE_PART = re.compile(r"\b(cd|dis[ck]|part|pt)[ ._-]*(\d{1,2})\b", re.I)


def _part_number(file: Path, root: Path) -> Optional[int]:
    """Which part of a film a video is: "CD2", "Disc 2", "Part 2", in its name or folder."""
    for name in (file.stem, *(f.name for f in file.parents if f != root and root in f.parents)):
        match = _RE_PART.search(name)
        if match:
            return int(match.group(2))
    return None


def plans(path: Path, title: Optional[str] = None, kind: Optional[Kind] = None) -> List[OwnTitle]:
    """What is at ``path``, as it would be added: a film, a show, or a folder of them.

    A video whose name or folder says it is an episode (S01E02, 1x02, "Season 2")
    is one of a show, and each folder of episodes (past its season folders) is a
    show of its own. The other videos are films, one per folder, named by it; a
    film on two discs is one film in parts. Several videos loose in one folder,
    with nothing to say what they are, are a show of them. ``title`` is used only
    when there is one title. ValueError says why it cannot be added.
    """
    if path.is_file():
        if not path.name.lower().endswith(VIDEO_SUFFIXES):
            raise ValueError(f"{path.name} is not a video this app can add")
        named = title or clean_title(path.stem)
        film = OwnEpisode(path, 1, 1, named, _subtitles_of(path))
        return [OwnTitle("movie", named, [film], None)]
    if not path.is_dir():
        raise ValueError(f"{path} cannot be found")
    files = _videos_in(path)
    if not files:
        raise ValueError(f"No videos were found in {path} or the folders in it")

    loose = len({file.parent for file in files}) == 1 and files[0].parent == path
    # loose files named with their year ("Fight.Club.1999…") are films, not episodes
    dated = sum(1 for file in files if _RE_YEAR.search(file.stem)) * 2 >= len(files)
    if kind == "tv" or (kind is None and loose and len(files) > 1 and not dated):
        episodes, films = files, []
    elif kind == "movie":
        episodes, films = [], files
    else:
        episodes = [file for file in files if _is_episode(file, path)]
        films = [file for file in files if file not in episodes]

    found: List[OwnTitle] = []
    shows: Dict[Path, List[Path]] = {}
    for file in episodes:
        shows.setdefault(path if kind == "tv" else _show_folder(file, path), []).append(file)
    for folder, videos in shows.items():
        named = clean_title(folder.name)
        in_files = _named_in_files(videos) if folder == path else None
        # the files' name only where the folder's says nothing of the show ("Anime")
        words = set(re.findall(r"\w+", named.casefold()))
        if in_files and not words & set(re.findall(r"\w+", in_files.casefold())):
            named = in_files
        found.append(_show(folder, videos, named))

    groups: Dict[Path, List[Path]] = {}
    for file in films:
        groups.setdefault(_film_folder(file, path), []).append(file)
    loose = groups.pop(path, []) if len(groups) > 1 or shows else []
    # a film loose in the chosen folder, beside folders of others: named by its file,
    # not by the folder ("Movies") that holds them all
    for file in loose:
        groups[file] = [file]
    for folder, videos in groups.items():
        named = clean_title(folder.stem if folder.is_file() else folder.name)
        parts = sorted(
            (v for v in videos if _part_number(v, path) is not None),
            key=lambda v: _part_number(v, path) or 0,
        )
        if len(parts) < 2:
            # clips beside a film (a sample, a trailer) are a fraction of its size
            biggest = max(file.stat().st_size for file in videos)
            full = [v for v in videos if v.stat().st_size * 4 >= biggest]
            if len(full) > 1:
                # a folder of films ("Star wars"): each is a film of its own, named by its file
                for video in full:
                    named_by_file = clean_title(video.stem)
                    episode = OwnEpisode(video, 1, 1, named_by_file, _subtitles_of(video, False))
                    found.append(OwnTitle("movie", named_by_file, [episode], None))
                continue
            parts = full
        alone = len(videos) == 1
        pieces = [
            OwnEpisode(v, 1, n, named if len(parts) == 1 else f"Part {n}", _subtitles_of(v, alone))
            for n, v in enumerate(parts, start=1)
        ]
        cover = None if folder.is_file() else _cover_of(folder)
        found.append(OwnTitle("movie", named, pieces, cover or _cover_of(path)))
    if len(found) == 1 and title:
        found[0].title = title
        if found[0].kind == "movie" and len(found[0].episodes) == 1:
            found[0].episodes[0].title = title
    return found


def plan(path: Path, title: Optional[str] = None, kind: Optional[Kind] = None) -> OwnTitle:
    """The one title at ``path`` (see `plans`)."""
    found = plans(path, title, kind)
    if len(found) > 1:
        raise ValueError(f"{path} holds {len(found)} films, not one")
    return found[0]


def _season_encoded(files: List[Path]) -> bool:
    """Whether "Show - 101" numbers here mean season 1 episode 1: only if none says otherwise.

    "Naruto - 099" then "- 100", "- 101" is one long run; an "- 100" is no season's episode.
    """
    dashed: List[int] = []
    for file in files:
        stem = file.stem
        if _RE_SXXEYY.search(stem) or _RE_NXNN.search(stem) or _RE_EPISODE.search(stem):
            continue
        match = _RE_DASHED.search(stem)
        if match:
            dashed.append(int(match.group(1)))
    return all(number >= 100 and number % 100 for number in dashed)


def _show(root: Path, files: List[Path], named: str) -> OwnTitle:
    episodes: List[OwnEpisode] = []
    counted: Dict[int, int] = {}
    in_folder: Dict[Path, int] = {}
    for file in files:
        in_folder[file.parent] = in_folder.get(file.parent, 0) + 1
    encoded = _season_encoded(files)
    for file in files:
        season, number, rest = _placed(file, root, encoded)
        season = 1 if season is None else season
        counted[season] = counted.get(season, 0) + 1
        number = number if number is not None else counted[season]
        subtitles = _subtitles_of(file, in_folder[file.parent] == 1)
        episodes.append(OwnEpisode(file, season, number, rest, subtitles))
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
    episodes.sort(key=lambda e: (e.season == 0, e.season, e.number, natural_key(e.file.name)))
    return OwnTitle("tv", named, episodes, _cover_of(root))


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


def _mark(source: Path, target: Path) -> str:
    """Which file was made into which: a run stopped halfway may have replaced ``target`` since."""
    both = (source.stat(), target.stat())
    return " ".join(f"{info.st_size}:{int(info.st_mtime)}" for info in both)


def _made_from(source: Path, target: Path, mark: Optional[str], certain: bool) -> bool:
    """Whether ``target`` is ``source`` put into an MP4 earlier, by the ``mark`` kept then.

    One made before marks were kept is taken for this file's when it was made after the
    file came here, or every show added again would be converted again; but not when the
    original is to be deleted (``certain``).
    """
    if not target.is_file():
        return False
    if mark is not None:
        return mark == _mark(source, target)
    info = source.stat()
    return not certain and target.stat().st_mtime >= max(info.st_mtime, info.st_ctime)


def _place(
    source: Path,
    target: Path,
    signal: Event,
    moved: Callable[[int], None],
    here: bool = False,
) -> None:
    """Have ``source`` in the library as the MP4 ``target``; ``here``: it is already."""
    size = source.stat().st_size
    target.parent.mkdir(parents=True, exist_ok=True)
    as_is = source.suffix.lower() in PLAYS_AS_IS
    if as_is and target.is_file() and target.stat().st_size == size:
        moved(size)
        return  # here already: added before
    if not as_is:
        if not here:
            _into_mp4(source, target, signal)
        moved(size)
        return
    # the one there before stays until this one is whole
    if not link_into_place(source, target):
        _copy(source, target, signal, moved)
    else:
        moved(size)


def add(
    path: Path,
    title: Optional[str] = None,
    kind: Optional[Kind] = None,
    signal: Optional[Event] = None,
    on_progress: Optional[ProgressFn] = None,
    delete_originals: bool = False,
) -> ImportStats:
    """Add the film, show or films at ``path`` to the library; added again, brought up to date.

    With ``delete_originals``, each video file is deleted once the library has its copy.
    """
    signal = signal or Event()
    titles = plans(path, title, kind)
    stats = ImportStats()
    stats.books = sum(len(found.episodes) for found in titles)
    stats.size = sum(found.size for found in titles)

    def report(name: str) -> None:
        if on_progress:
            try:
                on_progress(name, stats)
            except Exception as error:
                logger.warning(f"Could not report progress: {error}")

    for found in titles:
        if signal.is_set():
            raise AbortedException()
        _add_title(found, signal, stats, report, delete_originals)
    return stats


def _drop_original(source: Path, target: Path) -> None:
    """Delete ``source`` now that the library has ``target`` from it: never if that looks wrong."""
    try:
        kept = target.stat().st_size
        # as it is (linked or copied): the same size; put into an MP4: something there
        whole = kept == source.stat().st_size if source.suffix.lower() in PLAYS_AS_IS else kept > 0
        if whole:
            source.unlink()
            logger.info(f"Deleted {source}: the library has it")
        else:
            logger.warning(f"Kept {source}: the library's copy of it does not look whole")
    except OSError as error:
        logger.warning(f"Could not delete {source}: {error}")


def _serials(
    novel_id: str, episodes: List[OwnEpisode], created: bool
) -> Dict[int, Tuple[int, str]]:
    """Each episode's serial and title: one added before keeps its own, a new one goes after.

    Matched by name, not by place: with the originals deleted, a folder added again may hold
    only the new episodes, and the first of them must not take episode 1's place.
    """
    known: Dict[str, List[Tuple[int, str]]] = {}
    if not created:
        with ctx.db.session() as sess:
            rows = sess.exec(
                sq.select(Chapter.serial, Chapter.title)
                .where(Chapter.novel_id == novel_id)
                .order_by(Chapter.serial)  # type: ignore[arg-type]
            ).all()
        for serial, title in rows:
            # "Season 1 Episode 3: Its name" was "Season 1 Episode 3" when added
            known.setdefault((title or "").split(": ")[0], []).append((serial, title))
    after = max((s for kept in known.values() for s, _ in kept), default=0)
    out: Dict[int, Tuple[int, str]] = {}
    for episode in episodes:
        kept = known.get(episode.title)
        if kept:
            out[id(episode)] = kept.pop(0)  # its name from TVmaze stays
        else:
            after += 1
            out[id(episode)] = (after, episode.title)
    return out


def _add_title(
    found: OwnTitle,
    signal: Event,
    stats: ImportStats,
    report: Callable[[str], None],
    delete_originals: bool = False,
) -> None:
    """Add one film or show to the library, counting it in ``stats``."""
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
    novel, created = _upsert_novel(book, found.title)
    if not novel_fix.has_own_cover(novel):  # one picked by hand is never replaced
        try:
            cover = found.cover.read_bytes() if found.cover is not None else None
            # no poster beside it: the catalogue's, unless it has one already (a still is replaced)
            wanted = posters.wants_poster(book.tags, ctx.files.resolve(novel.cover_file))
            if cover is None and wanted is not None:
                cover = posters.fetch(found.title, wanted, signal)
            if cover is not None:
                ctx.files.save(novel.cover_file, cover)
        except Exception as error:
            logger.warning(f"Could not store the cover for {novel.title}: {error}")
    ctx.tags.insert(book.tags)

    listed: List[ParsedChapter] = []
    marks: Dict[str, str] = dict(novel.extra.get("video_from") or {})
    serials = _serials(novel.id, found.episodes, created)
    for episode in found.episodes:
        serial, title = serials[id(episode)]
        if signal.is_set():
            raise AbortedException()
        report(episode.file.name)
        size = episode.file.stat().st_size

        def moved(count: int) -> None:
            stats.size_read += count
            report(episode.file.name)

        before = stats.size_read
        target = ctx.files.resolve(video_file(novel.id, serial))
        chapter = ParsedChapter(serial=serial, title=title, body="")
        if found.kind == "tv":
            chapter.volume = episode.season
        listed.append(chapter)
        try:
            here = _made_from(episode.file, target, marks.get(str(serial)), delete_originals)
            _place(episode.file, target, signal, moved, here)
            marks[str(serial)] = _mark(episode.file, target)
        except AbortedException:
            raise
        except Exception as error:
            logger.warning(f"Could not add {episode.file}: {error}", exc_info=True)
            stats.fail(type(error).__name__, episode.file.name, str(error))
            stats.size_read = before + size
            stats.read += 1
            continue
        stats.size_read = before + size
        if delete_originals:
            _drop_original(episode.file, target)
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
    novel.extra = {**novel.extra, "video_from": marks}  # saved with the novel just below
    rows = _sync_structure(novel, book, created)
    # the player of an episode added before is written again: its subtitles may be new
    for chapter in listed:
        row = rows.get(chapter.serial)
        if chapter.body and row is not None and row.is_done:
            ctx.files.save_text(row.content_file, chapter.body)
    stats.chapters += _write_chapters(novel, book, rows, signal)
    if found.kind == "tv":
        try:  # names for "Episode 3" and the season posters, when TVmaze knows the show
            episode_names.add(novel.id, signal)
        except Exception as error:
            logger.info(f"No episode names for {novel.title}: {str(error)[:200]}")
    stats.attached += 1
    if created:
        stats.novels += 1
    else:
        stats.updated += 1
