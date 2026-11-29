# -*- coding: utf-8 -*-
"""Crawler for https://mangapill.com/ — a manga reader. Pages are emitted as
<img> tags so the engine downloads and embeds them."""

import logging
import re
from typing import Dict
from urllib.parse import quote_plus

from lncrawl.core import Chapter, LegacyCrawler, Volume

logger = logging.getLogger(__name__)


class MangaPillCrawler(LegacyCrawler):
    has_manga = True
    can_search = True
    base_url = ["https://mangapill.com/"]

    def image_headers(self, url: str) -> Dict[str, str]:
        # the image host answers 403 to a request that does not come from the site
        headers = super().image_headers(url)
        headers["referer"] = "https://mangapill.com/"
        return headers

    def search_novel(self, query):
        soup = self.get_soup(f"https://mangapill.com/search?q={quote_plus(query)}")
        results = []
        for a in soup.select('a.mb-2[href^="/manga/"]'):
            facts = [div.get_text(strip=True) for div in a.parent.select("div.text-xs")]
            picture = a.parent.parent.select_one("img[data-src]") if a.parent.parent else None
            results.append(
                {
                    "title": a.get_text(" ", strip=True),
                    "url": self.absolute_url(a["href"]),
                    "info": " · ".join(facts[:3]),
                    "cover": picture["data-src"] if picture else "",
                }
            )
        return results

    def read_novel_info(self):
        soup = self.get_soup(self.novel_url)

        heading = soup.select_one("h1")
        self.novel_title = heading.get_text(strip=True) if heading else ""
        logger.info("Novel title: %s", self.novel_title)

        cover = soup.select_one("img[data-src]")
        if cover:
            self.novel_cover = self.absolute_url(cover["data-src"])

        tags = [a.get_text(strip=True) for a in soup.select('a[href*="genre="]')]
        for label in soup.select("label"):
            name = label.get_text(strip=True)
            value = label.find_next_sibling()
            text = value.get_text(strip=True) if value else ""
            if name == "Type" and text:
                tags.append(text.capitalize())  # Manga / Manhwa / Manhua
            elif name == "Status" and text:
                self.novel_status = "Ongoing" if text == "publishing" else text.capitalize()
        self.novel_tags = list(dict.fromkeys(tag for tag in tags if tag))

        synopsis = soup.select_one("p.text-sm")
        if synopsis:
            self.novel_synopsis = synopsis.get_text(" ", strip=True)

        # Chapters are listed newest-first; reverse to read oldest-first.
        links = soup.select('#chapters a[href^="/chapters/"]')
        for a in reversed(links):
            chap_id = 1 + len(self.chapters)
            vol_id = 1 + (chap_id - 1) // 100
            if len(self.volumes) < vol_id:
                self.volumes.append(Volume(id=vol_id))
            self.chapters.append(
                Chapter(
                    id=chap_id,
                    volume=vol_id,
                    title=re.sub(r"\s+", " ", a.get_text(" ", strip=True)) or f"Chapter {chap_id}",
                    url=self.absolute_url(a["href"]),
                )
            )

    def download_chapter_body(self, chapter):
        soup = self.get_soup(chapter["url"])
        urls = [img["data-src"] for img in soup.select("img.js-page[data-src]")]
        return "<p>" + "</p><p>".join(f'<img src="{u}">' for u in urls) + "</p>"
