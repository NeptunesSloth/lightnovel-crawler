# -*- coding: utf-8 -*-
"""Crawler for https://archive.org/ — films and television the Internet Archive
hosts: public-domain features, silent films, classic TV. An item with one
video is a film; one with several is a show, each file an episode. The video
is saved to the library so it plays with no connection.

Searching and the list of what is popular stay inside the Archive's curated
film and television collections. A link to any item's page can be downloaded.
"""

import logging
import re
from typing import Any, Dict, List
from urllib.parse import quote, urlencode

from lncrawl.core import Chapter, LegacyCrawler, Volume

logger = logging.getLogger(__name__)

HOME = "https://archive.org"
# the Archive's own collections of films and television, not everything uploaded
COLLECTIONS = (
    "feature_films",
    "classic_tv",
    "silent_films",
    "film_noir",
    "SciFi_Horror",
    "Comedy_Films",
    "classic_cartoons",
)
_RE_ITEM = re.compile(r"archive\.org/(?:details|download|embed)/([^/?#]+)", re.I)
_RE_NUMBER = re.compile(r"(\d+)")
_RE_TAGS = re.compile(r"<[^>]+>")
ROWS = 40
# an upload this long is a film or an episode of its own, not a menu or a trailer
SHOW_PART_SECONDS = 20 * 60


def _natural(name: str) -> List[Any]:
    return [int(part) if part.isdigit() else part.casefold() for part in _RE_NUMBER.split(name)]


def _rank(file: Dict[str, Any]) -> int:
    """How good a copy of a video this file is to keep: lower is better."""
    made = str(file.get("format") or "").lower()
    if made.startswith("h.264"):
        return 0  # the Archive's own MP4: plays everywhere, a sensible size
    if file.get("source") == "original":
        return 1  # an MP4 as it was uploaded
    return 2  # the small "512Kb" copy


def videos_of(files: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One MP4 for each video of an item, in order: the best copy the Archive has of it."""
    best: Dict[str, Dict[str, Any]] = {}
    for file in files:
        name = str(file.get("name") or "")
        if not name.lower().endswith(".mp4"):
            continue
        # a copy the Archive made names the upload it was made from
        work = str(file.get("original") or name)
        kept = best.get(work)
        if kept is None or _rank(file) < _rank(kept):
            best[work] = file
    return [best[work] for work in sorted(best, key=_natural)]


def _length(file: Dict[str, Any]) -> float:
    try:
        return float(file.get("length") or 0)
    except ValueError:
        return 0.0


def the_film(files: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The one video of a film's item: the longest, in its best copy.

    A film's item often holds more than the film: a DVD rip's menus and
    extras, a trailer, an upscaled copy. Listed as episodes, they made it a
    "show". Of the copies near the longest, the best to keep wins.
    """
    videos = [f for f in files if str(f.get("name") or "").lower().endswith(".mp4")]
    if not videos:
        return []
    longest = max(_length(f) for f in videos)
    if not longest:
        return [max(videos, key=lambda f: int(f.get("size") or 0))]
    near = [f for f in videos if _length(f) >= 0.95 * longest]
    return [min(near, key=lambda f: (_rank(f), int(f.get("size") or 0)))]


def is_show(about: Dict[str, Any], files: List[Dict[str, Any]]) -> bool:
    """Whether this item is television (a show of episodes), not a film.

    Subjects are the uploader's free text: "made for tv" or "film series 1 of 6"
    describe a film, so a bare "tv" or "series" there does not make a show.
    """
    collections = about.get("collection") or []
    if isinstance(collections, str):
        collections = [collections]
    if any(set(re.split(r"[_\-\s]+", str(c).lower())) & {"tv", "television"} for c in collections):
        return True
    subjects = _text(about.get("subject")).lower()
    if re.search(
        r"\b(tv|television) (series|shows?)\b|\bepisodes?\b|\b(complete|mini)[- ]?series\b",
        subjects,
    ):
        return True
    # several feature-length uploads of their own (a set of a series' films) are its episodes
    long_ones = [f for f in videos_of(files) if _length(f) >= SHOW_PART_SECONDS]
    return len(long_ones) >= 3


def _text(value: Any) -> str:
    if isinstance(value, list):
        value = " ".join(str(item) for item in value)
    return _RE_TAGS.sub(" ", str(value or "")).strip()


class InternetArchiveCrawler(LegacyCrawler):
    has_video = True
    video_kind = "movies"  # films and shows, not anime: where Browse and pick lists it
    can_search = True
    can_browse = True
    browse_label = "most downloaded"
    base_url = [f"{HOME}/"]

    def initialize(self) -> None:
        # a film is hundreds of megabytes: two at a time is plenty
        self.init_executor(workers=2)

    def _find(self, query: str, page: int = 1) -> List[Dict[str, Any]]:
        within = " OR ".join(COLLECTIONS)
        params = [
            (
                "q",
                f"mediatype:movies AND collection:({within})"
                + (f" AND ({query})" if query else ""),
            ),
            ("fl[]", "identifier"),
            ("fl[]", "title"),
            ("fl[]", "year"),
            ("sort[]", "downloads desc"),
            ("rows", str(ROWS)),
            ("page", str(page)),
            ("output", "json"),
        ]
        data = self.get_json(f"{HOME}/advancedsearch.php?{urlencode(params)}")
        found = []
        for item in (data.get("response") or {}).get("docs") or []:
            identifier = str(item.get("identifier") or "")
            if not identifier:
                continue
            year = str(item.get("year") or "").strip()
            found.append(
                {
                    "title": _text(item.get("title")) or identifier,
                    "url": f"{HOME}/details/{identifier}",
                    "info": year or "Film",
                    "cover": f"{HOME}/services/img/{identifier}",
                }
            )
        return found

    def search_novel(self, query):
        words = re.sub(r"[^\w\s\'-]", " ", query).strip()
        return self._find(f'title:("{words}")' if words else "")

    def browse(self, page: int = 1):
        return self._find("", page)

    def read_novel_info(self):
        match = _RE_ITEM.search(self.novel_url)
        if not match:
            raise ValueError("That is not an Internet Archive item's page (archive.org/details/…)")
        identifier = match.group(1)
        data = self.get_json(f"{HOME}/metadata/{quote(identifier)}")
        about = data.get("metadata") or {}
        files = data.get("files") or []
        show = is_show(about, files)
        videos = videos_of(files) if show else the_film(files)
        if not videos:
            raise ValueError("This Internet Archive item has no video to download")

        self.novel_title = _text(about.get("title")) or identifier
        logger.info("Title: %s", self.novel_title)
        self.novel_cover = f"{HOME}/services/img/{identifier}"
        from lncrawl.services import posters

        year = re.match(r"(?:19|20)\d{2}", _text(about.get("year") or about.get("date")))
        named = f"{self.novel_title} ({year.group()})" if year else self.novel_title
        poster = posters.poster_url(named, show)
        if poster:
            self.novel_cover = poster  # the item's own picture is most often a still
        synopsis = _text(about.get("description"))
        if synopsis:
            self.novel_synopsis = synopsis
        creator = _text(about.get("creator") or about.get("director"))
        if creator:
            self.novel_author = creator
        subjects = about.get("subject") or []
        if isinstance(subjects, str):
            subjects = re.split(r"[;,]", subjects)
        kind = "TV Show" if show else "Movie"
        tags = [kind] + [str(tag).strip().title() for tag in subjects if str(tag).strip()]
        self.novel_tags = list(dict.fromkeys(tags))[:20]
        self.novel_status = "Completed"

        self.volumes.append(Volume(id=1))
        for index, file in enumerate(videos, start=1):
            name = str(file["name"])
            title = (
                _text(file.get("title")) or re.sub(r"[._]+", " ", name.rsplit(".", 1)[0]).strip()
            )
            if len(videos) == 1:
                title = self.novel_title
            self.chapters.append(
                Chapter(
                    id=index,
                    volume=1,
                    title=title,
                    url=f"{HOME}/download/{quote(identifier)}/{quote(name)}",
                )
            )

    def download_chapter_body(self, chapter):
        # the engine downloads this file into the library (see _save_video)
        chapter["video"] = {"url": str(chapter["url"])}
        return "<p>Episode</p>"
