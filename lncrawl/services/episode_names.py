"""Episode names and season posters for a show, from TVmaze (no key needed).

A show added from disk has episodes called "Episode 3" or "Season 2 Episode 3"
when its files did not name them. TVmaze knows each show's episodes by season
and number: those names are added ("Episode 3: The Big One"), and each season's
poster is kept as ``novels/<id>/seasons/<season>.jpg``. Names already there are
left as they are.
"""

import json
import logging
import re
from threading import Event
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote

import sqlmodel as sq

from ..context import ctx
from ..dao import Chapter, Novel, Volume

logger = logging.getLogger(__name__)

API = "https://api.tvmaze.com"
_RE_UNNAMED = re.compile(r"^(?:Season (\d+) )?Episode (\d+)$")
_RE_YEAR = re.compile(r"\s*\((\d{4})\)\s*$")


def _words(text: str) -> str:
    return re.sub(r"[^0-9a-z]+", " ", text.lower()).strip()


def season_poster(novel_id: str, season: int) -> str:
    return f"novels/{novel_id}/seasons/{season}.jpg"


def _get_json(url: str, signal: Optional[Event]) -> Any:
    return json.loads(ctx.http.get(url, signal))


def _show(title: str, signal: Optional[Event]) -> Optional[Dict[str, Any]]:
    """The show on TVmaze, with its episodes: by name, and year when the title has one."""
    match = _RE_YEAR.search(title)
    name, year = _RE_YEAR.sub("", title).strip(), match.group(1) if match else ""
    found = _get_json(f"{API}/search/shows?q={quote(name)}", signal) or []
    shows = [hit.get("show") or {} for hit in found]
    same = [s for s in shows if _words(str(s.get("name") or "")) == _words(name)]
    shows = same  # a different show by a like name would name every episode wrongly
    if year:
        dated = [s for s in shows if str(s.get("premiered") or "").startswith(year)]
        shows = dated or shows
    if not shows:
        return None
    show = shows[0]
    show["episodes"] = _get_json(f"{API}/shows/{show['id']}/episodes", signal) or []
    show["seasons"] = _get_json(f"{API}/shows/{show['id']}/seasons", signal) or []
    return show


def add(novel_id: str, signal: Optional[Event] = None) -> Dict[str, int]:
    """Name the show's unnamed episodes and keep its season posters."""
    novel = ctx.novels.get(novel_id)
    show = _show(novel.title, signal)
    if not show:
        raise ValueError(f"TVmaze does not know a show called {novel.title}")
    names: Dict[Tuple[int, int], str] = {
        (int(e["season"]), int(e["number"])): str(e["name"]).strip()
        for e in show["episodes"]
        if e.get("season") is not None and e.get("number") is not None and e.get("name")
    }
    named = 0
    with ctx.db.session() as sess:
        seasons = {
            v.id: v.serial
            for v in sess.exec(sq.select(Volume).where(Volume.novel_id == novel_id)).all()
        }
        chapters = sess.exec(sq.select(Chapter).where(Chapter.novel_id == novel_id)).all()
        for chapter in chapters:
            unnamed = _RE_UNNAMED.match(chapter.title or "")
            if not unnamed:
                continue  # named already (or a special): left as it is
            season = int(unnamed.group(1) or seasons.get(chapter.volume_id or "", 1) or 1)
            name = names.get((season, int(unnamed.group(2))))
            if name:
                chapter.title = f"{chapter.title}: {name}"
                sess.add(chapter)
                named += 1
        sess.commit()
    posters = 0
    for season in show["seasons"]:
        image = (season.get("image") or {}).get("original")
        if not image or season.get("number") is None:
            continue
        try:
            picture = ctx.http.get(image, signal)
            ctx.files.save(season_poster(novel_id, int(season["number"])), picture)
            posters += 1
        except Exception as error:
            logger.info(f"Season {season['number']} poster of {novel.title}: {error}")
    logger.info(f"{novel.title}: {named} episode name(s), {posters} season poster(s) from TVmaze")
    return {"named": named, "posters": posters}


def is_show(novel: Novel) -> bool:
    return any(str(tag).lower() in ("tv show", "anime") for tag in novel.tags or [])
