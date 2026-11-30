# -*- coding: utf-8 -*-
"""Crawler for https://mangadex.org/ — built on the public MangaDex JSON API
(https://api.mangadex.org). Manga pages are emitted as <img> tags so the engine
downloads and embeds them like any other manga source."""

import logging
import re
from typing import Dict
from urllib.parse import quote_plus

from lncrawl.core import Chapter, LegacyCrawler, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

API = "https://api.mangadex.org"
UPLOADS = "https://uploads.mangadex.org"
UUID_RE = re.compile(
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    re.IGNORECASE,
)
LANG = "en"
# The kind of comic by the language it was first published in.
ORIGIN_KIND = {"ja": "Manga", "ko": "Manhwa", "zh": "Manhua"}
RATINGS = "contentRating[]=safe&contentRating[]=suggestive&contentRating[]=erotica&contentRating[]=pornographic"
# MangaDex's API rejects browser User-Agents (HTTP 400); send a plain client UA.
API_HEADERS = {"User-Agent": "lightnovel-crawler (+https://github.com/dipu-bd/lightnovel-crawler)"}


def _pick_title(attributes: dict) -> str:
    title = attributes.get("title") or {}
    if title.get("en"):
        return title["en"]
    for alt in attributes.get("altTitles") or []:
        if alt.get("en"):
            return alt["en"]
    if title:
        return next(iter(title.values()))
    return ""


class MangaDexCrawler(LegacyCrawler):
    has_manga = True
    can_search = True
    base_url = ["https://mangadex.org/"]

    def initialize(self) -> None:
        # MangaDex enforces a global rate limit; keep requests modest
        self.init_executor(ratelimit=3)

    can_rank = True
    can_browse = True
    browse_label = "most followed"

    def browse(self, page: int = 1):
        offset = (max(1, int(page)) - 1) * 30
        data = self.get_json(
            f"{API}/manga?limit=30&offset={offset}&order[followedCount]=desc&{RATINGS}"
            "&includes[]=cover_art",
            headers=API_HEADERS,
        )
        found = []
        for manga in data.get("data") or []:
            attrs = manga.get("attributes") or {}
            cover = next(
                (
                    (rel.get("attributes") or {}).get("fileName")
                    for rel in manga.get("relationships") or []
                    if rel.get("type") == "cover_art"
                ),
                None,
            )
            found.append(
                {
                    "title": _pick_title(attrs) or manga["id"],
                    "url": f"https://mangadex.org/title/{manga['id']}",
                    "info": " · ".join(
                        str(x) for x in [attrs.get("year"), attrs.get("status")] if x
                    ),
                    "cover": f"{UPLOADS}/covers/{manga['id']}/{cover}.256.jpg" if cover else "",
                }
            )
        return found

    def popular(self):
        """Manga by how many follow them on MangaDex, most first (the API stops at 10,000)."""
        for offset in range(0, 10000, 100):
            data = self.get_json(
                f"{API}/manga?limit=100&offset={offset}&order[followedCount]=desc&{RATINGS}",
                headers=API_HEADERS,
            )
            found = data.get("data") or []
            if not found:
                return
            for manga in found:
                yield f"https://mangadex.org/title/{manga['id']}"

    def image_headers(self, url: str) -> Dict[str, str]:
        headers = super().image_headers(url)
        # Covers live on uploads.mangadex.org, which answers a browser's
        # User-Agent with a 302 to a challenge page instead of the image, so
        # every MangaDex cover failed and was drawn instead. The pages
        # themselves come from MangaDex@Home servers, which take either.
        if url.startswith(UPLOADS + "/"):
            headers.update(API_HEADERS)
        return headers

    def search_novel(self, query):
        url = f"{API}/manga?title={quote_plus(query)}&limit=20&{RATINGS}&includes[]=cover_art"
        data = self.get_json(url, headers=API_HEADERS)

        results = []
        for manga in data.get("data", []):
            attrs = manga.get("attributes", {})
            title = _pick_title(attrs)
            if not title:
                continue
            year = attrs.get("year") or ""
            status = attrs.get("status") or ""
            info = " | ".join(str(x) for x in [year, status] if x)
            results.append(
                {
                    "title": title,
                    "url": f"https://mangadex.org/title/{manga['id']}",
                    "info": info,
                }
            )
        return results

    def read_novel_info(self):
        match = UUID_RE.search(self.novel_url)
        if not match:
            raise LookupError("Could not find a MangaDex manga id in the URL")
        manga_id = match.group(1)

        data = self.get_json(
            f"{API}/manga/{manga_id}?includes[]=cover_art&includes[]=author",
            headers=API_HEADERS,
        ).get("data", {})
        attrs = data.get("attributes", {})

        self.novel_title = _pick_title(attrs) or manga_id
        logger.info("Novel title: %s", self.novel_title)

        for rel in data.get("relationships", []):
            rel_attrs = rel.get("attributes") or {}
            if rel.get("type") == "cover_art" and rel_attrs.get("fileName"):
                self.novel_cover = f"{UPLOADS}/covers/{manga_id}/{rel_attrs['fileName']}"
            elif rel.get("type") == "author" and rel_attrs.get("name") and not self.novel_author:
                self.novel_author = rel_attrs["name"]
        logger.info("Novel cover: %s", self.novel_cover)

        synopsis = (attrs.get("description") or {}).get("en")
        if synopsis:
            self.novel_synopsis = synopsis

        # Genres and themes, plus what the library filters on: where the comic
        # comes from (its kind), whether it is adult, and whether it is finished.
        tags = [
            ((t.get("attributes") or {}).get("name") or {}).get("en") or ""
            for t in attrs.get("tags") or []
        ]
        kind = ORIGIN_KIND.get((attrs.get("originalLanguage") or "").split("-")[0])
        if kind:
            tags.insert(0, kind)
        rating = attrs.get("contentRating") or ""
        if rating in ("erotica", "pornographic"):
            tags.append(rating.title())
        self.novel_tags = list(dict.fromkeys(t for t in tags if t))
        self.novel_status = attrs.get("status") or None
        # every other name it goes by (romanized, original script, translations),
        # so a search by any of them finds it
        alt_titles = [v for alt in attrs.get("altTitles") or [] for v in alt.values() if v]
        self.novel_alt_titles = [t for t in dict.fromkeys(alt_titles) if t != self.novel_title]

        # Fetch the chapter list (paginated), keeping one entry per chapter number
        seen: dict = {}  # chapter number -> (its entry, whether it has pages here)
        volume_map: dict = {}
        offset = 0
        while True:
            feed = self.get_json(
                f"{API}/manga/{manga_id}/feed?translatedLanguage[]={LANG}"
                f"&order[volume]=asc&order[chapter]=asc&limit=500&offset={offset}&{RATINGS}",
                headers=API_HEADERS,
            )
            chapters = feed.get("data", [])
            for ch in chapters:
                a = ch.get("attributes", {})
                number = a.get("chapter")
                key = number if number is not None else ch["id"]
                # An upload hosted on another site, or without pages, has no
                # images here: every download of it came back empty.
                readable = not a.get("externalUrl") and a.get("pages") != 0
                if key in seen:
                    # skip duplicate uploads of the same chapter, but read one
                    # that has pages here in place of a first one that has not
                    entry, had_pages = seen[key]
                    if readable and not had_pages:
                        entry.url = f"https://mangadex.org/chapter/{ch['id']}"
                        seen[key] = (entry, True)
                    continue

                vol = a.get("volume")
                if vol not in volume_map:
                    volume_map[vol] = len(volume_map) + 1
                    self.volumes.append(Volume(id=volume_map[vol]))

                label = f"Chapter {number}" if number is not None else "Oneshot"
                if a.get("title"):
                    label += f": {a['title']}"

                entry = Chapter(
                    id=1 + len(self.chapters),
                    volume=volume_map[vol],
                    title=label,
                    url=f"https://mangadex.org/chapter/{ch['id']}",
                )
                if not readable:
                    # Kept with the chapter, so its download fails at once with
                    # the reason instead of asking for pages there are none of
                    # (three requests and two sleeps a chapter, on every run).
                    # Tied to this upload: one with pages that takes its place
                    # later has another address, and is asked for as usual.
                    entry["not_here"] = {"upload": ch["id"], "at": a.get("externalUrl") or ""}
                seen[key] = (entry, readable)
                self.chapters.append(entry)

            total = feed.get("total", 0)
            offset += 500
            if offset >= total or not chapters:
                break

        logger.info("%d chapters found", len(self.chapters))

    def download_chapter_body(self, chapter):
        match = UUID_RE.search(chapter["url"])
        if not match:
            return ""
        not_here = chapter.get("not_here") or {}
        if not_here.get("upload") == match.group(1):
            where = not_here.get("at")
            raise LNException(
                f"Not readable on MangaDex: {'only at ' + where if where else 'no pages uploaded'}"
            )
        data = self.get_json(f"{API}/at-home/server/{match.group(1)}", headers=API_HEADERS)
        base = (data.get("baseUrl") or "").rstrip("/")
        info = data.get("chapter") or {}
        digest = info.get("hash")
        files = info.get("data") or info.get("dataSaver") or []
        if not base or not digest or not files:
            return ""
        images = [f'<img src="{base}/data/{digest}/{name}">' for name in files]
        return "<p>" + "</p><p>".join(images) + "</p>"
