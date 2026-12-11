"""Films and episodes to an iPhone over its cable, by way of iTunes.

An iPhone is not a drive over USB: what goes on it goes through iTunes (or
Apple Devices). A video put in iTunes' "Automatically Add" folder is taken in,
and with its show, season and episode written inside it, iTunes files it under
TV Shows or Movies; the next sync puts it in the iPhone's TV app, with its
subtitles. One that is not H.264 and AAC (what an iPhone plays) is converted.
"""

import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
from typing import Any, Dict, List, Optional, Tuple

import sqlmodel as sq

from ..context import ctx
from ..dao import Chapter, Volume
from .crawler import video_file
from .hls import ffmpeg
from .library_export import kind_of_tags

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_stop = threading.Event()
_state: Dict[str, Any] = {
    "running": False,
    "title": "",
    "done": 0,
    "total": 0,
    "converted": 0,
    "itunes": False,
    "folder": "",
    "error": "",
}


def status() -> Dict[str, Any]:
    with _lock:
        return dict(_state)


def stop() -> None:
    _stop.set()


def itunes_folder() -> Optional[Path]:
    """iTunes' (or the Apple Music app's) folder that adds whatever is put in it."""
    music = Path.home() / "Music"
    for folder in (
        music / "iTunes" / "iTunes Media" / "Automatically Add to iTunes",
        music / "Apple Music" / "Media" / "Automatically Add to Music",
    ):
        if folder.is_dir():
            return folder
    return None


def folder() -> Path:
    """Where they wait when iTunes is not installed, to add to it by hand."""
    return ctx.files.resolve("exports") / "iphone"


def hand_over(file: Path, name: str) -> Tuple[Path, bool]:
    """Move ``file`` where iTunes takes it in, else into ``folder()``: (where, to iTunes)."""
    itunes = itunes_folder()
    if not itunes:
        target = folder() / name
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(file, target)
        return target, False
    # brought next to it first, then renamed in whole: iTunes must not take in
    # a file still being copied
    staging = itunes.parent / f".{name}.part"
    shutil.move(str(file), str(staging))
    os.replace(staging, itunes / name)
    return itunes / name, True


def safe_name(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", name)
    return re.sub(r"\s+", " ", name).strip(" .")[:120] or "Video"


def _plays_on_iphone(exe: str, video: Path) -> bool:
    """H.264 or HEVC with AAC sound: copied as it is, not converted."""
    found = subprocess.run([exe, "-hide_banner", "-i", str(video)], capture_output=True, text=True)
    streams = re.findall(r"Stream #\S+: (Video|Audio): (\w+)", found.stderr)
    video_ok = any(kind == "Video" and codec in ("h264", "hevc") for kind, codec in streams)
    audio_ok = all(codec == "aac" for kind, codec in streams if kind == "Audio")
    return video_ok and audio_ok


def _episodes(novel_id: str, serials: Optional[List[int]]) -> List[Tuple[Chapter, int, int]]:
    """The episodes to send, each with its season and its number in that season."""
    with ctx.db.session() as sess:
        seasons = {
            v.id: v.serial
            for v in sess.exec(sq.select(Volume).where(Volume.novel_id == novel_id)).all()
        }
        chapters = sess.exec(
            sq.select(Chapter).where(Chapter.novel_id == novel_id).order_by(sq.col(Chapter.serial))
        ).all()
    numbered: List[Tuple[Chapter, int, int]] = []
    count: Dict[int, int] = {}
    for chapter in chapters:
        season = int(seasons.get(chapter.volume_id or "", 1) or 1)
        count[season] = count.get(season, 0) + 1
        if serials is None or chapter.serial in serials:
            has_video = ctx.files.resolve(video_file(novel_id, chapter.serial)).is_file()
            if has_video or _audio_of(novel_id, chapter.serial) is not None:
                numbered.append((chapter, season, count[season]))
    return numbered


def _convert(exe: str, video: Path, out: Path, tags: Dict[str, str], cover: Optional[Path]) -> bool:
    """Write ``out`` with ``tags``, its subtitles and cover; True when it had to be re-encoded."""
    copy = _plays_on_iphone(exe, video)
    command = [exe, "-y", "-loglevel", "error", "-i", str(video)]
    subtitles = sorted(video.parent.glob(f"{video.stem}.*.vtt"))
    for subtitle in subtitles:
        command += ["-i", str(subtitle)]
    if cover:
        command += ["-i", str(cover)]
    command += ["-map", "0:v:0", "-map", "0:a?"]
    for index, subtitle in enumerate(subtitles, start=1):
        language = subtitle.name.split(".")[-2]
        command += ["-map", f"{index}:s", f"-metadata:s:s:{index - 1}", f"language={language}"]
    if cover:
        command += ["-map", f"{len(subtitles) + 1}:v", "-c:v:1", "mjpeg"]
        command += ["-disposition:v:1", "attached_pic"]
    if copy:
        command += ["-c:v:0", "copy", "-c:a", "copy"]
    else:  # what every iPhone plays; slow on a laptop, so only when needed
        command += ["-c:v:0", "libx264", "-preset", "veryfast", "-crf", "22"]
        command += ["-pix_fmt:v:0", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-ac", "2"]
    command += ["-c:s", "mov_text", "-movflags", "+faststart"]
    for key, value in tags.items():
        command += ["-metadata", f"{key}={value}"]
    subprocess.run([*command, "-f", "mp4", str(out)], check=True, capture_output=True)
    return not copy


def _audio_of(novel_id: str, serial: int) -> Optional[Path]:
    """A track's (or an audiobook part's) file in the library, whatever its kind."""
    found = sorted(ctx.files.resolve(f"novels/{novel_id}/audio").glob(f"{serial:06}.*"))
    return next((f for f in found if not f.name.endswith(".part")), None)


def _send_audio(
    exe: str,
    novel: Any,
    episodes: List[Tuple[Chapter, int, int]],
    kind: str,
    cover: Optional[Path],
) -> None:
    """Each track as an AAC .m4a (an audiobook's parts as .m4b) with its album's tags."""
    work = folder()
    work.mkdir(parents=True, exist_ok=True)
    total = len(episodes)
    for index, (chapter, _, _) in enumerate(episodes, start=1):
        if _stop.is_set():
            break
        source = _audio_of(novel.id, chapter.serial)
        if source is None:
            continue
        book = kind == "audiobook"
        suffix = ".m4b" if book else ".m4a"
        name = safe_name(f"{novel.authors or ''} - {novel.title} - {index:02d} {chapter.title}")
        name = f"{name}{suffix}"
        command = [exe, "-y", "-loglevel", "error", "-i", str(source)]
        if cover:
            command += ["-i", str(cover), "-map", "1:v", "-c:v", "mjpeg"]
            command += ["-disposition:v", "attached_pic"]
        # AAC is copied; MP3 too (an iPhone plays it inside an MP4); others become AAC
        copy = source.suffix.lower() in (".m4a", ".m4b", ".aac", ".mp3")
        command += ["-map", "0:a:0", "-c:a", "copy" if copy else "aac", "-b:a", "192k"]
        tags = {
            "title": chapter.title or f"Track {index}",
            "album": novel.title,
            "artist": novel.authors or "",
            "album_artist": novel.authors or "",
            "track": f"{index}/{total}",
            # iTunes' kinds: 1 music, 2 audiobook, 21 podcast
            "media_type": {"music": "1", "audiobook": "2", "podcast": "21"}[kind],
        }
        for key, value in tags.items():
            command += ["-metadata", f"{key}={value}"]
        part = work / f".{name}.making"
        try:
            subprocess.run([*command, "-f", "mp4", str(part)], check=True, capture_output=True)
            where, itunes = hand_over(part, name)
        finally:
            part.unlink(missing_ok=True)
        with _lock:
            _state["done"] += 1
            _state["converted"] += int(not copy)
            _state.update(itunes=itunes, folder=str(where.parent))


def _run(novel_id: str, serials: Optional[List[int]]) -> None:
    novel = ctx.novels.get(novel_id)
    try:
        exe = ffmpeg()
        if not exe:
            raise ValueError("ffmpeg is missing: it is needed to get videos ready for the iPhone")
        film = kind_of_tags(list(novel.tags or [])) == "movie"
        episodes = _episodes(novel_id, serials)
        with _lock:
            _state["total"] = len(episodes)
        cover = ctx.files.resolve(novel.cover_file)
        heard = {str(tag).lower() for tag in novel.tags or []} & {"music", "audiobook", "podcast"}
        if heard:
            kind = (
                "audiobook"
                if "audiobook" in heard
                else "podcast"
                if "podcast" in heard
                else "music"
            )
            _send_audio(exe, novel, episodes, kind, cover if cover.is_file() else None)
            return
        work = folder()
        work.mkdir(parents=True, exist_ok=True)
        for chapter, season, number in episodes:
            if _stop.is_set():
                break
            video = ctx.files.resolve(video_file(novel_id, chapter.serial))
            if film:
                name = f"{safe_name(novel.title)}.mp4"
                tags = {"title": novel.title, "media_type": "9"}
            else:
                name = f"{safe_name(novel.title)} S{season:02d}E{number:02d}.mp4"
                tags = {
                    "title": chapter.title or f"Episode {number}",
                    "show": novel.title,
                    "album": f"{novel.title}, Season {season}",
                    "season_number": str(season),
                    "episode_sort": str(number),
                    "episode_id": f"S{season:02d}E{number:02d}",
                    "media_type": "10",
                }
            part = work / f".{name}.making"
            try:
                converted = _convert(exe, video, part, tags, cover if cover.is_file() else None)
                where, itunes = hand_over(part, name)
            finally:
                part.unlink(missing_ok=True)
            with _lock:
                _state["done"] += 1
                _state["converted"] += int(converted)
                _state.update(itunes=itunes, folder=str(where.parent))
    except Exception as error:
        logger.warning(f"Sending {novel.title} to the iPhone: {error}")
        with _lock:
            _state["error"] = str(error)[:300]
    finally:
        with _lock:
            _state["running"] = False


def start(novel_id: str, serials: Optional[List[int]] = None) -> Dict[str, Any]:
    """Get a film, or a show's episodes (all, or ``serials``), ready for the iPhone."""
    novel = ctx.novels.get(novel_id)
    with _lock:
        if _state["running"]:
            raise ValueError(f"Already getting {_state['title']} ready for the iPhone")
        _stop.clear()
        _state.update(
            running=True,
            title=novel.title,
            done=0,
            total=0,
            converted=0,
            itunes=False,
            folder="",
            error="",
        )
    threading.Thread(target=_run, args=(novel_id, serials), daemon=True, name="iphone").start()
    return status()
