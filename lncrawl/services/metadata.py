"""Details for films, shows and anime, as a Plex metadata agent gives them.

Each title is matched by its name (and year, when it ends with one) in a free
catalogue that needs no key: Cinemeta (IMDb's data, the catalogue Stremio
uses) for films and TV, Kitsu for anime. What is found is kept with the title,
so it shows with no signal: year, rating, runtime, age rating, genres, cast,
director and writers, a summary, a backdrop picture, and each episode's name
and description. What the title already has from its own site is kept; only
what is missing is filled in. A title matched wrongly is renamed in Fix
details, and looked up again under its new name.
"""

import html
import json
import logging
import re
from threading import Event
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import sqlmodel as sq

from ..context import ctx
from ..dao import Chapter, Novel, Volume
from . import posters
from .deploy_plan import kind_of
from .episode_names import _RE_UNNAMED

logger = logging.getLogger(__name__)

CINEMETA = "https://v3-cinemeta.strem.io/meta/{kind}/{id}.json"
KITSU = "https://kitsu.io/api/edge"
RETRY_DAYS = 30  # a title not found is looked for again after this long
BACKDROP = "backdrop.jpg"

Episodes = Dict[Tuple[int, int], Dict[str, str]]


def _json(url: str, signal: Optional[Event]) -> Any:
    return json.loads(ctx.http.get(url, signal))


def _text(value: Any) -> str:
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(value or ""))).strip()
    return html.unescape(
        re.sub(r" ([,.;:!?])", r"\1", text)
    )  # "<b>Boats</b>, ..." is not "Boats , ..."


def _list(value: Any) -> List[str]:
    return [html.unescape(str(v)) for v in value if v] if isinstance(value, list) else []


def from_cinemeta(
    title: str, show: bool, signal: Optional[Event] = None
) -> Optional[Dict[str, Any]]:
    """A film's or show's details from Cinemeta, or None if it does not know it."""
    found = posters.imdb_id(title, show, signal)
    if not found:
        return None
    kind = "series" if show else "movie"
    meta = (_json(CINEMETA.format(kind=kind, id=found), signal) or {}).get("meta") or {}
    episodes: Episodes = {}
    for video in meta.get("videos") or []:
        season, number = video.get("season"), video.get("episode") or video.get("number")
        if not isinstance(season, int) or not isinstance(number, int) or season < 1:
            continue  # specials (season 0) are not numbered as the library numbers episodes
        episodes[(season, number)] = {
            "name": _text(video.get("name") or video.get("title")),
            "overview": _text(video.get("overview") or video.get("description")),
        }
    rating = str(meta.get("imdbRating") or "")
    return {
        "source": "IMDb",
        "id": found,
        "link": f"https://www.imdb.com/title/{found}/",
        "year": str(meta.get("releaseInfo") or meta.get("year") or ""),
        "rating": f"{rating}/10" if rating and rating != "0" else "",
        "runtime": str(meta.get("runtime") or ""),
        "genres": _list(meta.get("genres") or meta.get("genre")),
        "cast": _list(meta.get("cast"))[:8],
        "director": ", ".join(_list(meta.get("director"))),
        "writer": ", ".join(_list(meta.get("writer"))),
        "summary": _text(meta.get("description")),
        "backdrop": str(meta.get("background") or ""),
        "episodes": episodes,
    }


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower().replace("&", " and ")))


def from_kitsu(title: str, signal: Optional[Event] = None) -> Optional[Dict[str, Any]]:
    """An anime's details from Kitsu, or None if it does not know it."""
    name, year = posters._name_and_year(title)
    wanted = _words(name)
    if not wanted:
        return None
    found = _json(
        f"{KITSU}/anime?filter%5Btext%5D={quote(name)}&page%5Blimit%5D=10&include=genres", signal
    )
    genres = {
        g.get("id"): (g.get("attributes") or {}).get("name")
        for g in found.get("included") or []
        if g.get("type") == "genres"
    }
    for item in found.get("data") or []:
        at = item.get("attributes") or {}
        names = [at.get("canonicalTitle")] + list((at.get("titles") or {}).values())
        names += list(at.get("abbreviatedTitles") or [])
        if wanted not in {_words(str(n)) for n in names if n}:
            continue
        if year and not str(at.get("startDate") or "").startswith(year):
            continue
        ids = ((item.get("relationships") or {}).get("genres") or {}).get("data") or []
        rating = at.get("averageRating")
        length = at.get("episodeLength")
        return {
            "source": "Kitsu",
            "id": str(item.get("id")),
            "link": f"https://kitsu.app/anime/{at.get('slug') or item.get('id')}",
            "year": str(at.get("startDate") or "")[:4],
            "rating": f"{float(rating) / 10:.1f}/10" if rating else "",
            "runtime": f"{length} min" if length else "",
            "age": str(at.get("ageRatingGuide") or at.get("ageRating") or ""),
            "genres": [genres[g["id"]] for g in ids if genres.get(g.get("id"))],
            "summary": _text(at.get("synopsis") or at.get("description")),
            "backdrop": str((at.get("coverImage") or {}).get("original") or ""),
            "episodes": _kitsu_episodes(str(item.get("id")), signal),
        }
    return None


def _kitsu_episodes(anime_id: str, signal: Optional[Event]) -> Episodes:
    episodes: Episodes = {}
    url: Optional[str] = f"{KITSU}/anime/{anime_id}/episodes?page%5Blimit%5D=20&sort=number"
    for _page in range(100):  # 2000 episodes: more than any anime has
        if not url:
            break
        page = _json(url, signal)
        for item in page.get("data") or []:
            at = item.get("attributes") or {}
            if isinstance(at.get("number"), int):
                episodes[(1, at["number"])] = {
                    "name": _text(at.get("canonicalTitle")),
                    "overview": _text(at.get("synopsis") or at.get("description")),
                }
        url = (page.get("links") or {}).get("next")
    return episodes


def lookup(novel: Novel, signal: Optional[Event] = None) -> Optional[Dict[str, Any]]:
    """The title's details from the catalogue that knows its kind, or None."""
    kind = kind_of(novel)
    if kind == "anime":
        return from_kitsu(novel.title, signal)
    if kind in ("movie", "tv"):
        return from_cinemeta(novel.title, kind == "tv", signal)
    return None


def wanted(novel: Novel, now: Optional[float] = None) -> bool:
    """Whether the title is a film, show or anime whose details should be looked up."""
    if kind_of(novel) not in ("movie", "tv", "anime"):
        return False
    meta = (novel.extra or {}).get("meta") or {}
    if not meta:
        return True
    return (
        bool(meta.get("none"))
        and (now or time.time()) - meta.get("checked", 0) > RETRY_DAYS * 86400
    )


def _numbered(novel_id: str, by_season: bool) -> List[Tuple[Chapter, Tuple[int, int]]]:
    """Each episode with its (season, number), as the catalogues number them."""
    with ctx.db.session() as sess:
        seasons = {
            v.id: v.serial
            for v in sess.exec(sq.select(Volume).where(Volume.novel_id == novel_id)).all()
        }
        chapters = sess.exec(
            sq.select(Chapter).where(Chapter.novel_id == novel_id).order_by(sq.col(Chapter.serial))
        ).all()
    count: Dict[int, int] = {}
    numbered: List[Tuple[Chapter, Tuple[int, int]]] = []
    for chapter in chapters:
        season = int(seasons.get(chapter.volume_id or "", 1) or 1) if by_season else 1
        count[season] = count.get(season, 0) + 1
        numbered.append((chapter, (season, count[season])))
    return numbered


def apply(novel_id: str, signal: Optional[Event] = None) -> Dict[str, Any]:
    """Look up the title's details and keep them with it: what was found."""
    novel = ctx.novels.get(novel_id)
    found = lookup(novel, signal)
    now = time.time()
    if not found:
        with ctx.db.session() as sess:
            row = sess.get(Novel, novel_id)
            if row is not None:
                row.extra = {**(row.extra or {}), "meta": {"none": True, "checked": now}}
                sess.add(row)
                sess.commit()
        return {"found": False, "episodes": 0}

    episodes: Episodes = found.pop("episodes")
    backdrop = found.pop("backdrop")
    if backdrop:
        try:
            ctx.files.save(f"novels/{novel_id}/{BACKDROP}", ctx.http.get(backdrop, signal))
            found["backdrop"] = True
        except Exception as error:
            logger.info(f"No backdrop for {novel.title}: {error}")

    # a library of one season, a catalogue of several: numbered straight through
    one_season = len({v[0] for v in episodes}) > 1 and novel.volume_count <= 1
    if one_season:
        ordered = sorted(episodes)
        episodes = {(1, n): episodes[key] for n, key in enumerate(ordered, start=1)}
    named = described = 0
    with ctx.db.session() as sess:
        for chapter, key in _numbered(novel_id, by_season=not one_season):
            episode = episodes.get(key)
            if not episode:
                continue
            row = sess.get(Chapter, chapter.id)
            if row is None:
                continue
            if episode["name"] and _RE_UNNAMED.match(row.title or ""):
                row.title = f"{row.title}: {episode['name']}"[:500]
                named += 1
            if episode["overview"] and not (row.extra or {}).get("overview"):
                row.extra = {**(row.extra or {}), "overview": episode["overview"][:2000]}
                described += 1
            sess.add(row)
        row_novel = sess.get(Novel, novel_id)
        if row_novel is not None:
            found["checked"] = now
            row_novel.extra = {**(row_novel.extra or {}), "meta": found}
            if not (row_novel.synopsis or "").strip() and found.get("summary"):
                row_novel.synopsis = found["summary"]
            sess.add(row_novel)
        sess.commit()
    logger.info(f"{novel.title}: details from {found['source']}, {named} episode name(s)")
    return {"found": True, "source": found["source"], "named": named, "described": described}


def titles_wanting() -> List[str]:
    """The films, shows and anime whose details have not been looked up yet."""
    now = time.time()
    with ctx.db.session() as sess:
        novels = sess.exec(sq.select(Novel)).all()
    return [n.id for n in novels if wanted(n, now)]
