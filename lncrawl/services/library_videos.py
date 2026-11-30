"""The library's anime and films, for the library ZIP.

An episode is a video file (``novels/<id>/videos/000001.mp4``) and a chapter
whose text is the player for it. No e-book can hold that: one made of a series
was its players with nothing to play, and that is what a library ZIP carried
to another machine. A series goes in the ZIP as its files instead, with what
the import needs to file it as the series it is (`VideoSeries`).
"""

import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import sqlmodel as sq

from ..context import ctx
from ..dao import Novel
from .library_export import VideoSeries
from .series_format import RE_VIDEO_FILE, SERIES_FORMAT, VIDEO_DIR

logger = logging.getLogger(__name__)


def _video_files(novel_id: str) -> List[Path]:
    """A novel's episode videos and subtitles, wherever its files are kept."""
    folder = ctx.files.resolve(f"novels/{novel_id}/{VIDEO_DIR}")
    try:
        with os.scandir(folder) as entries:
            found = [Path(e.path) for e in entries if RE_VIDEO_FILE.match(e.name) and e.is_file()]
    except OSError:
        return []
    return sorted(found)


def has_videos(novel_id: str) -> bool:
    """Whether this novel is watched, not read: it has an episode's video."""
    return any(file.suffix == ".mp4" for file in _video_files(novel_id))


def video_novel_ids(novel_ids: List[str]) -> Set[str]:
    return {novel_id for novel_id in novel_ids if has_videos(novel_id)}


def _series_of(novel: Novel) -> Optional[VideoSeries]:
    files = _video_files(novel.id)
    videos = {file.name for file in files if file.suffix == ".mp4"}
    if not videos:
        return None
    volumes = {volume.id: volume for volume in ctx.volumes.list(novel.id)}
    chapters = sorted(ctx.chapters.list(novel_id=novel.id), key=lambda chapter: chapter.serial)
    episodes: List[Dict[str, Any]] = []
    kept: Set[str] = set()
    for chapter in chapters:
        volume = volumes.get(chapter.volume_id or "")
        # every episode is listed; one whose video is here carries its player
        episode: Dict[str, Any] = {
            "serial": chapter.serial,
            "title": chapter.title,
            "url": chapter.url,
            "volume": volume.serial if volume is not None else None,
            "body": None,
        }
        episodes.append(episode)
        if not chapter.is_done or f"{chapter.serial:06}.mp4" not in videos:
            continue
        try:
            episode["body"] = ctx.files.load_text(chapter.content_file)
        except Exception as error:
            logger.warning(f"{novel.title}: episode {chapter.serial} could not be read: {error}")
            continue
        kept.add(f"{chapter.serial:06}")
    if not kept:
        return None
    # the episodes going, and their subtitles ("000001.en.vtt")
    files = [file for file in files if file.name.split(".", 1)[0] in kept]
    cover = ctx.files.resolve(novel.cover_file)
    manifest: Dict[str, Any] = {
        "format": SERIES_FORMAT,
        "version": 1,
        "title": novel.title,
        "url": novel.url,
        "authors": novel.authors,
        "synopsis": novel.synopsis,
        "language": novel.language,
        "tags": list(novel.tags or []),
        "volumes": [
            {"serial": volume.serial, "title": volume.title} for volume in volumes.values()
        ],
        "episodes": episodes,
    }
    return VideoSeries(
        novel_id=novel.id,
        title=novel.title,
        manifest=manifest,
        files=files,
        size=sum(file.stat().st_size for file in files),
        tags=list(novel.tags or []),
        complete=len(kept) == len(chapters),
        cover=cover if cover.is_file() else None,
    )


def collect_series() -> List[VideoSeries]:
    """Every anime and film in the library with an episode to take."""
    books = getattr(ctx, "books", None)
    with ctx.db.session() as sess:
        novels = list(sess.exec(sq.select(Novel)).all())
    found: List[VideoSeries] = []
    for novel in novels:
        if books is not None and books.unavailable(novel.id):
            continue  # its files are on a drive that is not plugged in
        try:
            series = _series_of(novel)
        except Exception as error:
            logger.warning(f"{novel.title} could not be looked at for its videos: {error}")
            continue
        if series is not None:
            found.append(series)
    return found
