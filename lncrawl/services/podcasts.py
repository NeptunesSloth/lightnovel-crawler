"""Podcasts: followed by their feed, the newest episodes kept in the library.

A podcast is a title whose chapters are its episodes, each an audio file once
downloaded. Following one lists every episode; the newest few are downloaded
then, and again by Grab everything whenever there is a connection.
"""

import logging
from pathlib import Path
import re
import threading
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

import requests
import sqlmodel as sq

from ..context import ctx
from ..dao import Chapter, Novel

logger = logging.getLogger(__name__)

TAG = "Podcast"
KEEP = 10  # the newest episodes downloaded of each podcast
_ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
_SUFFIXES = (".mp3", ".m4a", ".aac", ".ogg", ".opus")

_lock = threading.Lock()
_state: Dict[str, Any] = {
    "running": False,
    "current": "",
    "new": 0,
    "got": 0,
    "failed": 0,
    "error": "",
}


def status() -> Dict[str, Any]:
    with _lock:
        return dict(_state)


def parse(feed: bytes) -> Tuple[Dict[str, str], List[Dict[str, str]]]:
    """The podcast (title, author, about, image) and its episodes, oldest first."""
    channel = ET.fromstring(feed).find("channel")
    if channel is None:
        raise ValueError("That is not a podcast's feed")
    image = channel.find(f"{_ITUNES}image")
    show = {
        "title": (channel.findtext("title") or "Podcast").strip(),
        "author": (channel.findtext(f"{_ITUNES}author") or "").strip(),
        "about": (channel.findtext("description") or "").strip(),
        "image": (image.get("href", "") if image is not None else "")
        or (channel.findtext("image/url") or ""),
    }
    episodes: List[Dict[str, str]] = []
    for item in channel.findall("item"):
        enclosure = item.find("enclosure")
        url = enclosure.get("url", "") if enclosure is not None else ""
        if not url.startswith(("http://", "https://")):
            continue  # nothing to listen to
        episodes.append({"title": (item.findtext("title") or "Episode").strip(), "url": url})
    episodes.reverse()  # feeds list the newest first
    return show, episodes


def _suffix(url: str) -> str:
    suffix = Path(urlsplit(url).path).suffix.lower()
    return suffix if suffix in _SUFFIXES else ".mp3"


def _update(feed_url: str) -> Tuple[Novel, int]:
    """The podcast's title in the library, with any new episodes listed: (it, how many new)."""
    show, episodes = parse(ctx.http.get(feed_url))
    with ctx.db.session() as sess:
        novel = sess.exec(sq.select(Novel).where(Novel.url == feed_url)).first()
        if novel is None:
            novel = Novel(url=feed_url, title=show["title"], domain=urlsplit(feed_url).netloc)
        novel.title = show["title"]
        novel.authors = show["author"] or novel.authors
        novel.synopsis = re.sub(r"<[^>]+>", "", show["about"])[:2000] or novel.synopsis
        novel.tags = [TAG]
        sess.add(novel)
        sess.commit()
        sess.refresh(novel)
        known = {
            c.url: c.serial
            for c in sess.exec(sq.select(Chapter).where(Chapter.novel_id == novel.id)).all()
        }
        serial = max(known.values(), default=0)
        new = 0
        for episode in episodes:
            if episode["url"] in known:
                continue
            serial += 1
            new += 1
            sess.add(
                Chapter(
                    novel_id=novel.id,
                    serial=serial,
                    title=episode["title"][:500],
                    url=episode["url"],
                )
            )
        novel.chapter_count = len(known) + new
        sess.add(novel)
        sess.commit()
        sess.refresh(novel)
    if show["image"] and not ctx.files.exists(novel.cover_file):
        try:
            ctx.files.save(novel.cover_file, ctx.http.get(show["image"]))
        except Exception as error:
            logger.info(f"No cover for {novel.title}: {error}")
    ctx.tags.insert([TAG])
    return novel, new


def _download(novel: Novel, keep: int) -> Tuple[int, int]:
    """The newest ``keep`` episodes not here yet: (downloaded, failed)."""
    with ctx.db.session() as sess:
        chapters = sess.exec(
            sq.select(Chapter)
            .where(Chapter.novel_id == novel.id)
            .order_by(sq.col(Chapter.serial).desc())
            .limit(keep)
        ).all()
    got = failed = 0
    for chapter in chapters:
        if chapter.is_done:
            continue
        name = f"novels/{novel.id}/audio/{chapter.serial:06}{_suffix(chapter.url)}"
        target = ctx.files.resolve(name)
        part = target.with_name(f"{target.name}.part")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            # not the shared scraper: an hour-long episode would hold it for minutes
            with requests.get(chapter.url, stream=True, timeout=60) as response:
                response.raise_for_status()
                with open(part, "wb") as out:
                    for block in response.iter_content(1024 * 1024):
                        out.write(block)
            part.replace(target)
            body = f'<p><audio controls preload="metadata" src="audio/{target.name}"></audio></p>'
            ctx.files.save_text(chapter.content_file, body)
            with ctx.db.session() as sess:
                row = sess.get(Chapter, chapter.id)
                if row is not None:
                    row.is_done = True
                    sess.add(row)
                    sess.commit()
            got += 1
        except Exception as error:
            part.unlink(missing_ok=True)
            logger.warning(f"{novel.title}, {chapter.title}: {error}")
            failed += 1
    return got, failed


def _followed() -> List[str]:
    with ctx.db.session() as sess:
        novels = sess.exec(sq.select(Novel.url, Novel.tags)).all()
    return [url for url, tags in novels if TAG in (tags or [])]


def refresh(feeds: Optional[List[str]] = None, keep: int = KEEP) -> Dict[str, Any]:
    """Look for new episodes of each podcast followed and download the newest; in this thread."""
    with _lock:
        if _state["running"]:
            raise ValueError("Already getting podcasts")
        _state.update(running=True, current="", new=0, got=0, failed=0, error="")
    try:
        for feed in feeds if feeds is not None else _followed():
            with _lock:
                _state["current"] = feed
            try:
                novel, new = _update(feed)
                with _lock:
                    _state.update(current=novel.title, new=_state["new"] + new)
                got, failed = _download(novel, keep)
                with _lock:
                    _state["got"] += got
                    _state["failed"] += failed
            except Exception as error:
                logger.warning(f"Podcast {feed}: {error}")
                with _lock:
                    _state["failed"] += 1
                    _state["error"] = f"{feed}: {str(error)[:200]}"
    finally:
        with _lock:
            _state.update(running=False, current="")
    return status()


def follow(feed_url: str) -> Dict[str, Any]:
    """Follow a podcast by its feed's address, downloading its newest episodes meanwhile."""
    if not feed_url.startswith(("http://", "https://")):
        raise ValueError("Give the podcast's feed address (it starts with https://)")
    with _lock:
        if _state["running"]:
            raise ValueError("Already getting podcasts: wait for it to finish")
    threading.Thread(target=refresh, args=([feed_url],), daemon=True, name="podcast").start()
    return status()
