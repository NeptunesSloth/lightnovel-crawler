# -*- coding: utf-8 -*-
"""Crawler for https://www.natomanga.com/ and its sister sites (the successors
of Manganato and Mangakakalot). Pages are emitted as <img> tags so the engine
downloads and embeds them."""

import logging
import re
from typing import Dict
from urllib.parse import urlsplit

from lncrawl.core import Chapter, LegacyCrawler, Volume

logger = logging.getLogger(__name__)

# Pages of the "hot" list looked at for a ranking at most (24 series a page).
_POPULAR_PAGES = 2000


class NatoMangaCrawler(LegacyCrawler):
    has_manga = True
    can_search = True
    can_rank = True
    can_browse = True
    browse_label = "hot right now"
    base_url = [
        "https://www.natomanga.com/",
        "https://www.mangakakalot.gg/",
        "https://www.nelomanga.net/",
        "https://www.manganato.gg/",
    ]

    def _home(self, url: str = "") -> str:
        parts = urlsplit(
            url
            or getattr(self, "novel_url", "")
            or getattr(self, "home_url", "")
            or self.base_url[0]
        )
        return f"{parts.scheme}://{parts.netloc}" if parts.netloc else self.base_url[0].rstrip("/")

    def image_headers(self, url: str) -> Dict[str, str]:
        headers = super().image_headers(url)
        headers["referer"] = self._home() + "/"
        return headers

    def popular(self):
        """Every series, most read first, from the site's own "hot manga" list."""
        home = self._home(getattr(self, "home_url", "") or self.base_url[0])
        seen = set()
        for page in range(1, _POPULAR_PAGES):
            soup = self.get_soup(f"{home}/manga-list/hot-manga?page={page}")
            fresh = []
            for a in soup.select(".list-comic-item-wrap > a[href*='/manga/']"):
                url = a["href"].split("?")[0]
                if not re.search(r"/manga/[^/]+/?$", url):
                    continue  # a link to its newest chapter, on a reader site
                if url not in seen:
                    seen.add(url)
                    fresh.append(url)
            if not fresh:
                return  # past the last page
            yield from fresh

    def browse(self, page: int = 1):
        home = self._home(getattr(self, "home_url", "") or self.base_url[0])
        soup = self.get_soup(f"{home}/manga-list/hot-manga?page={max(1, int(page))}")
        found = []
        for item in soup.select(".list-comic-item-wrap"):
            a = item.select_one("h3 a[href*='/manga/']") or item.select_one("a[href*='/manga/']")
            if not a:
                continue
            picture = item.select_one("img")
            source = (picture.get("data-src") or picture.get("src") or "") if picture else ""
            latest = item.select_one(".list-story-item-wrap-chapter")
            found.append(
                {
                    "title": a.get("title") or a.get_text(" ", strip=True),
                    "url": a["href"].split("?")[0],
                    "info": latest.get_text(" ", strip=True) if latest else "",
                    "cover": source if source.startswith("http") else "",
                }
            )
        return found

    def search_novel(self, query):
        words = re.sub(r"[^a-z0-9]+", "_", query.lower()).strip("_")
        soup = self.get_soup(
            f"{self._home(getattr(self, 'home_url', '') or self.base_url[0])}/search/story/{words}"
        )
        results = []
        for item in soup.select(".story_item"):
            a = item.select_one(".story_name a[href]")
            if not a:
                continue
            latest = item.select_one(".story_chapter a")
            picture = item.select_one("img[src]")
            results.append(
                {
                    "title": a.get_text(" ", strip=True),
                    "url": a["href"],
                    "info": latest.get_text(" ", strip=True) if latest else "",
                    "cover": picture["src"]
                    if picture and picture["src"].startswith("http")
                    else "",
                }
            )
        return results

    def read_novel_info(self):
        soup = self.get_soup(self.novel_url)

        heading = soup.select_one(".manga-info-text h1") or soup.select_one("h1")
        self.novel_title = heading.get_text(strip=True) if heading else ""
        logger.info("Novel title: %s", self.novel_title)

        cover = soup.select_one(".manga-info-pic img[src]")
        if cover:
            self.novel_cover = self.absolute_url(cover["src"])

        for row in soup.select(".manga-info-text li"):
            text = row.get_text(" ", strip=True)
            if text.startswith("Author"):
                self.novel_author = text.split(":", 1)[-1].strip()
            elif text.startswith("Status"):
                self.novel_status = text.split(":", 1)[-1].strip()
        self.novel_tags = [
            a.get_text(strip=True)
            for a in soup.select(".manga-info-text li.genres a")
            if a.get_text(strip=True)
        ]
        synopsis = soup.select_one("#contentBox")
        if synopsis:
            text = synopsis.get_text(" ", strip=True)
            self.novel_synopsis = re.sub(r"^.{0,200}? summary:\s*", "", text)

        # The chapter list is not in the page: the site's own API gives it, newest first.
        match = re.search(r"/manga/([^/?#]+)", self.novel_url)
        if not match:
            return
        slug = match.group(1)
        home = self._home()
        listed = []
        for offset in range(0, 100000, 1000):
            data = self.get_json(
                f"{home}/api/manga/{slug}/chapters?limit=1000&offset={offset}",
                headers={"referer": self.novel_url},
            )
            data = (data or {}).get("data") or {}
            listed.extend(data.get("chapters") or [])
            if not (data.get("pagination") or {}).get("has_more"):
                break
        for item in reversed(listed):
            chap_id = 1 + len(self.chapters)
            vol_id = 1 + (chap_id - 1) // 100
            if len(self.volumes) < vol_id:
                self.volumes.append(Volume(id=vol_id))
            self.chapters.append(
                Chapter(
                    id=chap_id,
                    volume=vol_id,
                    title=item.get("chapter_name") or f"Chapter {chap_id}",
                    url=f"{home}/manga/{slug}/{item['chapter_slug']}",
                )
            )

    def download_chapter_body(self, chapter):
        soup = self.get_soup(chapter["url"])
        urls = [
            img["src"]
            for img in soup.select(".container-chapter-reader img[src]")
            if img["src"].startswith("http")
        ]
        return "<p>" + "</p><p>".join(f'<img src="{u}">' for u in urls) + "</p>"
