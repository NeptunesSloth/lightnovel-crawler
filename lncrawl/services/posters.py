"""Real posters for films and shows, looked up by name.

A film or show added from disk with no poster beside it gets a still from the
video, and one fetched from a page gets the site's thumbnail. Their posters are
found here in Cinemeta, the free catalogue Stremio uses (no key needed): by
name, and by year when the name ends with one, as "Ben 10 (2005)".
"""

import json
import logging
import re
from threading import Event
from typing import Any, Optional, Tuple
from urllib.parse import quote

from ..context import ctx

logger = logging.getLogger(__name__)

CATALOG = "https://v3-cinemeta.strem.io/catalog/{kind}/top/search={query}.json"
POSTER = "https://images.metahub.space/poster/large/{id}/img"
MOVIE_TAG = "Movie"
SHOW_TAG = "TV Show"

_RE_YEAR = re.compile(r"\s*[(\[]((?:19|20)\d{2})[)\]]\s*$")


def _words(name: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", name.lower().replace("&", " and ")))


def _name_and_year(title: str) -> Tuple[str, str]:
    match = _RE_YEAR.search(title)
    return (title[: match.start()], match.group(1)) if match else (title, "")


def poster_url(title: str, show: bool, signal: Optional[Event] = None) -> Optional[str]:
    """The address of the poster of the film (or show) named ``title``, if one is known."""
    found = imdb_id(title, show, signal)
    return POSTER.format(id=found) if found else None


def imdb_id(title: str, show: bool, signal: Optional[Event] = None) -> Optional[str]:
    """The IMDb id of the film (or show) named ``title``, as Cinemeta knows it."""
    name, year = _name_and_year(title)
    if not _words(name):
        return None
    kind = "series" if show else "movie"
    try:
        data: Any = json.loads(ctx.http.get(CATALOG.format(kind=kind, query=quote(name)), signal))
    except Exception as error:
        logger.info(f"No poster was looked up for {title}: {str(error)[:200]}")
        return None
    for meta in (data or {}).get("metas") or []:
        if not isinstance(meta, dict) or _words(str(meta.get("name") or "")) != _words(name):
            continue
        released = re.match(r"\d{4}", str(meta.get("releaseInfo") or ""))
        if year and released and released.group() != year:
            continue
        imdb = str(meta.get("imdb_id") or meta.get("id") or "")
        if imdb.startswith("tt"):
            return imdb
    return None


def fetch(title: str, show: bool, signal: Optional[Event] = None) -> Optional[bytes]:
    """The poster of the film (or show) named ``title``, or None."""
    url = poster_url(title, show, signal)
    if not url:
        return None
    try:
        return ctx.http.get(url, signal) or None
    except Exception as error:
        logger.info(f"The poster of {title} could not be fetched: {str(error)[:200]}")
        return None


def wants_poster(tags: Any, cover_file: Any) -> Optional[bool]:
    """Whether this film (False) or show (True) has a cover that is not a poster.

    None for any other title, and for an adult video (no catalogue has it). Not a
    poster: none, a drawn stand-in, a still the app took from the video (600x900)
    or a site's thumbnail (as wide as it is tall, or wider).
    """
    names = {str(tag) for tag in tags or []}
    if "Adult" in names or not names & {MOVIE_TAG, SHOW_TAG}:
        return None
    show = SHOW_TAG in names
    from ..core.crawler import is_stand_in_cover

    try:
        if not cover_file.is_file() or is_stand_in_cover(cover_file):
            return show
        from PIL import Image

        with Image.open(cover_file) as img:
            width, height = img.size
    except Exception:
        return show
    return show if (width, height) == (600, 900) or width >= height else None
