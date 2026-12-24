# -*- coding: utf-8 -*-
"""Crawler for https://standardebooks.org/ — public-domain books, carefully
proofread and typeset. A book is read from the site's one-page edition: each
of its sections (a chapter, a story, a poem) is a chapter here.
"""

import logging
import re
from typing import Any, Dict, List, Tuple
from urllib.parse import quote_plus

from bs4 import BeautifulSoup, Tag

from lncrawl.core import Chapter, LegacyCrawler

logger = logging.getLogger(__name__)

HOME = "https://standardebooks.org"
# pages every edition has that are about the edition, not the book
NOT_THE_BOOK = {"titlepage", "imprint", "colophon", "uncopyright", "halftitlepage", "loi"}


def sections_of(soup: BeautifulSoup) -> List[Tuple[str, Tag]]:
    """The book's parts in reading order, each with a name: (title, element).

    shortcut: the innermost sections are taken, so the title page of a "Part"
    that holds chapters is left out; keep those when someone misses them.
    """
    found: List[Tuple[str, Tag]] = []
    for part in soup.select("section[id], article[id]"):
        if part["id"] in NOT_THE_BOOK or part.select_one("section[id], article[id]"):
            continue
        heading = part.find(["hgroup", "h1", "h2", "h3", "h4", "h5", "h6"])
        title = " ".join(heading.get_text(" ", strip=True).split()) if heading else ""
        if len(title) < 5:  # a bare number ("IV"): the section's own name says what it is
            named = str(part["id"]).replace("-", " ").capitalize()
            title = f"{named}: {title}" if title and not named.split()[-1].isdigit() else named
        found.append((title, part))
    return found


class StandardEbooksCrawler(LegacyCrawler):
    can_search = True
    can_browse = True
    browse_label = "most popular"
    base_url = ["https://standardebooks.org/"]

    def _listed(self, address: str) -> List[Dict[str, Any]]:
        found = []
        for item in self.get_soup(address).select("ol.ebooks-list li[about]"):
            name = item.select_one("[property='schema:name']")
            author = item.select_one("[property='schema:author']")
            cover = re.search(r"(\S+/cover\.jpg)", str(item))
            found.append(
                {
                    "title": name.get_text(strip=True) if name else item["about"],
                    "url": HOME + item["about"],
                    "info": author.get_text(" ", strip=True) if author else "",
                    "cover": HOME + cover.group(1) if cover else "",
                }
            )
        return found

    def search_novel(self, query: str) -> List[Dict[str, Any]]:
        return self._listed(f"{HOME}/ebooks?query={quote_plus(query)}&per-page=48")

    def browse(self, page: int = 1) -> List[Dict[str, Any]]:
        return self._listed(f"{HOME}/ebooks?sort=popularity&per-page=48&page={max(1, int(page))}")

    def _text_url(self) -> str:
        return self.novel_url.split("?")[0].split("#")[0].rstrip("/") + "/text/single-page"

    # The book read last, by its page's address: one page holds all its chapters.
    # One crawler reads many books, and a chapter is also asked for with no book
    # read first, so what is wanted is told by the address and nothing else.
    # Named here, as what read_novel_info adds to a crawler is saved with the novel.
    _book: Tuple[str, Any] = ("", None)

    def _page(self, address: str) -> Any:
        book = self._book
        if book[0] != address:
            book = self._book = (address, self.get_soup(address))
        return book[1]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        heading = soup.select_one("h1")
        self.novel_title = heading.get_text(strip=True) if heading else ""
        authors = [
            a.get_text(strip=True)
            for a in soup.select("[property='schema:author'] [property='schema:name']")
        ]
        self.novel_author = ", ".join(dict.fromkeys(a for a in authors if a))
        cover = soup.select_one("meta[property='og:image']")
        self.novel_cover = cover["content"] if cover else None
        about = [p.get_text(" ", strip=True) for p in soup.select("section#description > div p")]
        self.novel_synopsis = "\n\n".join(about)
        subjects = [a.get_text(strip=True) for a in soup.select("ul.tags a")]
        self.novel_tags = list(dict.fromkeys(["Book"] + subjects))
        self.novel_status = "Completed"

        text = self._text_url()
        for number, (title, part) in enumerate(sections_of(self._page(text)), start=1):
            self.chapters.append(Chapter(id=number, title=title, url=f"{text}#{part['id']}"))

    def download_chapter_body(self, chapter: Chapter) -> str:
        address, _, place = str(chapter["url"]).partition("#")
        part = self._page(address).find(id=place)
        return self.cleaner.extract_contents(part) if part else ""
