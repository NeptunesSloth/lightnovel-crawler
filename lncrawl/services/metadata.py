"""Details for films, shows and anime, as a Plex metadata agent gives them.

Each title is matched by its name (and year, when it ends with one) in a free
catalogue that needs no key: Cinemeta (IMDb's data, the catalogue Stremio
uses) for films and TV, Kitsu for anime. What is found is kept with the title,
so it shows with no signal: year, rating, runtime, age rating, genres, cast,
director and writers, a summary, a backdrop picture, and each episode's name
and description. What the title already has from its own site is kept; only
what is missing is filled in. Names are matched as Plex matches them, by how
alike they are and by year; a title matched wrongly (or not at all) is put
right by choosing from the catalogue's list, as in Plex's Fix match.
"""

from difflib import SequenceMatcher
import html
import io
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
GOOD_MATCH = 0.85  # a name this alike (with the year) is taken as the title, as Plex does
THUMB_WIDTH = 320  # episode pictures are kept this wide: small, as a list shows them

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


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower().replace("&", " and ")))


def _plain(text: str) -> str:
    """A name as compared: its words, without a leading "the" or "a"."""
    return re.sub(r"^(the|a|an) ", "", _words(text))


def score(title: str, name: str, year: str) -> float:
    """How well a catalogue's ``name`` (of ``year``) fits the library's ``title``, 0 to 1.

    As Plex matches: by how alike the names are, with the year, when the title
    ends with one, counting for or against.
    """
    wanted, wanted_year = posters._name_and_year(title)
    alike = SequenceMatcher(None, _plain(wanted), _plain(name)).ratio()
    if wanted_year and year[:4].isdigit():
        gap = abs(int(wanted_year) - int(year[:4]))
        alike += 0.1 if gap == 0 else 0.0 if gap == 1 else -0.3
    return max(0.0, min(1.0, alike))


def candidates(title: str, kind: str, signal: Optional[Event] = None) -> List[Dict[str, str]]:
    """What the catalogue for ``kind`` lists under ``title``, best fit first."""
    name, _year = posters._name_and_year(title)
    if not _words(name):
        return []
    found: List[Dict[str, str]] = []
    if kind == "anime":
        data = _json(f"{KITSU}/anime?filter%5Btext%5D={quote(name)}&page%5Blimit%5D=10", signal)
        for item in data.get("data") or []:
            at = item.get("attributes") or {}
            names = [at.get("canonicalTitle")] + list((at.get("titles") or {}).values())
            names += list(at.get("abbreviatedTitles") or [])
            year = str(at.get("startDate") or "")[:4]
            best = max(
                (n for n in names if n), key=lambda n: score(title, str(n), year), default=""
            )
            main = str(at.get("canonicalTitle") or best)
            # by any of its names, but its own name first when two fit as well
            fit = 0.9 * score(title, str(best), year) + 0.1 * score(title, main, year)
            found.append(
                {
                    "source": "Kitsu",
                    "id": str(item.get("id")),
                    "name": main,
                    "year": year,
                    "kind": str(at.get("subtype") or ""),
                    "poster": str((at.get("posterImage") or {}).get("small") or ""),
                    "score": f"{fit:.3f}",
                }
            )
    else:
        kinds = ["series", "movie"] if kind == "tv" else ["movie", "series"]
        for each in kinds:  # the other kind too: a film filed as a show is still found
            url = posters.CATALOG.format(kind=each, query=quote(name))
            for meta in (_json(url, signal) or {}).get("metas") or []:
                imdb = str(meta.get("imdb_id") or meta.get("id") or "")
                if not imdb.startswith("tt"):
                    continue
                year = str(meta.get("releaseInfo") or "")
                fit = score(title, str(meta.get("name") or ""), year)
                found.append(
                    {
                        "source": "IMDb",
                        "id": f"{each}/{imdb}",
                        "name": str(meta.get("name") or ""),
                        "year": year,
                        "kind": "TV" if each == "series" else "Film",
                        "poster": str(meta.get("poster") or ""),
                        # the kind the library says it is, ahead of the other
                        "score": f"{fit - (0.05 if each != kinds[0] else 0):.3f}",
                    }
                )
    found.sort(key=lambda c: -float(c["score"]))
    return found


def from_cinemeta(ref: str, signal: Optional[Event] = None) -> Dict[str, Any]:
    """A film's or show's details from Cinemeta; ``ref`` is "movie/tt…" or "series/tt…"."""
    kind, imdb = ref.split("/", 1) if "/" in ref else ("movie", ref)  # kept before kinds were
    meta = (_json(CINEMETA.format(kind=kind, id=imdb), signal) or {}).get("meta") or {}
    episodes: Episodes = {}
    for video in meta.get("videos") or []:
        season, number = video.get("season"), video.get("episode") or video.get("number")
        if not isinstance(season, int) or not isinstance(number, int) or season < 1:
            continue  # specials (season 0) are not numbered as the library numbers episodes
        episodes[(season, number)] = {
            "name": _text(video.get("name") or video.get("title")),
            "overview": _text(video.get("overview") or video.get("description")),
            "thumb": str(video.get("thumbnail") or ""),
        }
    rating = str(meta.get("imdbRating") or "")
    return {
        "source": "IMDb",
        "id": ref,
        "link": f"https://www.imdb.com/title/{imdb}/",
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


def from_kitsu(anime_id: str, signal: Optional[Event] = None) -> Dict[str, Any]:
    """An anime's details from Kitsu, its later seasons' episodes with them."""
    data = _json(f"{KITSU}/anime/{anime_id}?include=genres", signal)
    item = data.get("data") or {}
    at = item.get("attributes") or {}
    genres = [
        str((g.get("attributes") or {}).get("name"))
        for g in data.get("included") or []
        if g.get("type") == "genres"
    ]
    rating = at.get("averageRating")
    length = at.get("episodeLength")
    episodes: Episodes = {}
    for season, each in enumerate(_seasons(anime_id, signal), start=1):
        for number, episode in _kitsu_episodes(each, signal).items():
            episodes[(season, number)] = episode
    return {
        "source": "Kitsu",
        "id": anime_id,
        "link": f"https://kitsu.app/anime/{at.get('slug') or anime_id}",
        "year": str(at.get("startDate") or "")[:4],
        "rating": f"{float(rating) / 10:.1f}/10" if rating else "",
        "runtime": f"{length} min" if length else "",
        "age": str(at.get("ageRatingGuide") or at.get("ageRating") or ""),
        "genres": genres,
        "summary": _text(at.get("synopsis") or at.get("description")),
        "backdrop": str((at.get("coverImage") or {}).get("original") or ""),
        "episodes": episodes,
    }


def _seasons(anime_id: str, signal: Optional[Event]) -> List[str]:
    """The anime and its sequels in order: Kitsu lists each season on its own."""
    chain = [anime_id]
    for _ in range(12):
        url = (
            f"{KITSU}/anime/{chain[-1]}/media-relationships"
            "?filter%5Brole%5D=sequel&include=destination"
        )
        try:
            data = _json(url, signal)
        except Exception as error:
            logger.info(f"No sequel looked up after {chain[-1]}: {error}")
            break
        nexts = [
            str(d.get("id"))
            for d in data.get("included") or []
            if d.get("type") == "anime"
            and (d.get("attributes") or {}).get("subtype") in ("TV", "ONA")
            and str(d.get("id")) not in chain
        ]
        if not nexts:
            break
        chain.append(nexts[0])
    return chain


def _kitsu_episodes(anime_id: str, signal: Optional[Event]) -> Dict[int, Dict[str, str]]:
    episodes: Dict[int, Dict[str, str]] = {}
    url: Optional[str] = f"{KITSU}/anime/{anime_id}/episodes?page%5Blimit%5D=20&sort=number"
    for _page in range(100):  # 2000 episodes: more than any anime has
        if not url:
            break
        page = _json(url, signal)
        for item in page.get("data") or []:
            at = item.get("attributes") or {}
            if isinstance(at.get("number"), int):
                episodes[at["number"]] = {
                    "name": _text(at.get("canonicalTitle")),
                    "overview": _text(at.get("synopsis") or at.get("description")),
                    "thumb": str((at.get("thumbnail") or {}).get("original") or ""),
                }
        url = (page.get("links") or {}).get("next")
    return episodes


def details(source: str, ref: str, signal: Optional[Event] = None) -> Dict[str, Any]:
    if source == "Kitsu":
        return from_kitsu(ref, signal)
    if source == "IMDb":
        return from_cinemeta(ref, signal)
    raise ValueError(f"Not a catalogue this app knows: {source}")


def lookup(novel: Novel, signal: Optional[Event] = None) -> Optional[Dict[str, Any]]:
    """The title's details: from the match it was given, else the best fit by name."""
    kind = kind_of(novel)
    if kind not in ("anime", "movie", "tv"):
        return None
    kept = (novel.extra or {}).get("meta") or {}
    if kept.get("source") and kept.get("id") and not kept.get("none"):
        return details(kept["source"], kept["id"], signal)
    found = candidates(novel.title, kind, signal)
    if not found or float(found[0]["score"]) < GOOD_MATCH:
        return None
    return details(found[0]["source"], found[0]["id"], signal)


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


# an episode named as its file was: "Show.Name.S01E03.1080p", "S01E03", "03"
_RE_FILE_NAMED = re.compile(r"(?i)^(?:.*?[\s._-])?S\d{1,2}\s?E\d{1,4}\b.*$|^\d{1,4}$")


def thumb_file(novel_id: str, serial: int) -> str:
    return f"novels/{novel_id}/thumbs/{serial:06}.jpg"


def _small(picture: bytes) -> bytes:
    """The picture THUMB_WIDTH wide, as a JPEG: a tenth of the catalogue's size."""
    from PIL import Image

    image = Image.open(io.BytesIO(picture)).convert("RGB")
    if image.width > THUMB_WIDTH:
        image = image.resize((THUMB_WIDTH, round(image.height * THUMB_WIDTH / image.width)))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=80)
    return out.getvalue()


def apply(
    novel_id: str,
    signal: Optional[Event] = None,
    source: Optional[str] = None,
    ref: Optional[str] = None,
) -> Dict[str, Any]:
    """Look up the title's details (or those of the match chosen) and keep them with it."""
    novel = ctx.novels.get(novel_id)
    found = details(source, ref, signal) if source and ref else lookup(novel, signal)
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
    named = described = pictured = 0
    with ctx.db.session() as sess:
        for chapter, key in _numbered(novel_id, by_season=not one_season):
            episode = episodes.get(key)
            if not episode:
                continue
            row = sess.get(Chapter, chapter.id)
            if row is None:
                continue
            title = row.title or ""
            if episode["name"] and _RE_UNNAMED.match(title):
                row.title = f"{title}: {episode['name']}"[:500]
                named += 1
            elif episode["name"] and _RE_FILE_NAMED.match(title):
                row.title = f"Episode {key[1]}: {episode['name']}"[:500]
                named += 1
            extra = dict(row.extra or {})
            if episode["overview"] and not extra.get("overview"):
                extra["overview"] = episode["overview"][:2000]
                described += 1
            if episode.get("thumb") and not ctx.files.exists(thumb_file(novel_id, row.serial)):
                if signal is None or not signal.is_set():
                    try:
                        picture = _small(ctx.http.get(episode["thumb"], signal))
                        ctx.files.save(thumb_file(novel_id, row.serial), picture)
                        extra["thumb"] = True
                        pictured += 1
                    except Exception as error:
                        logger.debug(f"No picture for {title}: {error}")
            row.extra = extra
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
    return {
        "found": True,
        "source": found["source"],
        "named": named,
        "described": described,
        "pictured": pictured,
    }


def matches(novel_id: str, name: Optional[str] = None) -> List[Dict[str, str]]:
    """What the catalogues list for the title (or ``name``), to choose the right one from."""
    novel = ctx.novels.get(novel_id)
    kind = kind_of(novel)
    if kind not in ("anime", "movie", "tv"):
        raise ValueError("Details are looked up for films, shows and anime")
    return candidates((name or "").strip() or novel.title, kind)[:12]


def titles_wanting() -> List[str]:
    """The films, shows and anime whose details have not been looked up yet."""
    now = time.time()
    with ctx.db.session() as sess:
        novels = sess.exec(sq.select(Novel)).all()
    return [n.id for n in novels if wanted(n, now)]
