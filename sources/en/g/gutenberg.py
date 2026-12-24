# -*- coding: utf-8 -*-
"""Crawler for https://www.gutenberg.org/ — Project Gutenberg's public-domain
books. A book is read from its one-page HTML edition and cut into chapters
where the page itself marks them.
"""

import logging
import re
from typing import Any, Dict, List, Tuple
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup

from lncrawl.core import Chapter, LegacyCrawler

logger = logging.getLogger(__name__)

HOME = "https://www.gutenberg.org"


def chapters_of(soup: BeautifulSoup) -> List[Tuple[str, str]]:
    """The book cut into chapters: (title, html), Gutenberg's own notices left out.

    Newer editions wrap each chapter in ``div.chapter``; older ones only head
    them with an ``h2``, so the page is cut at those. A page marking neither is
    one chapter.

    shortcut: older editions that head chapters with h3 or bold text come out
    as one long chapter; cut on those too if such books are wanted.
    """
    for notice in soup.select(".pg-boilerplate, #pg-header, #pg-footer, #pg-machine-header"):
        notice.decompose()
    body = soup.body or soup
    blocks: List[List[Any]] = [[part] for part in body.select("div.chapter")]
    if len(blocks) < 2:
        blocks = [[]]
        for part in body.find_all(recursive=False):
            if (part.name == "h2" or part.find("h2")) and blocks[-1]:
                blocks.append([])
            blocks[-1].append(part)
    found: List[Tuple[str, str]] = []
    for block in blocks:
        text = " ".join(" ".join(part.get_text(" ", strip=True) for part in block).split())
        heading = block[0] if block[0].name == "h2" else None
        heading = heading or next((h for part in block for h in [part.find("h2")] if h), None)
        title = " ".join(heading.get_text(" ", strip=True).split()) if heading else ""
        # a title page, a list of contents, a publisher's line: not something to read
        if len(text) < 200 or title.lower() in (
            "contents",
            "illustrations",
            "list of illustrations",
        ):
            continue
        if len(title) > 80:  # a heading with a picture's caption in it
            title = ""
        found.append((title or f"Part {len(found) + 1}", "".join(str(part) for part in block)))
    return found


class GutenbergCrawler(LegacyCrawler):
    can_search = True
    can_browse = True
    browse_label = "most downloaded"
    base_url = ["https://www.gutenberg.org/", "https://gutenberg.org/"]

    def _listed(self, address: str) -> List[Dict[str, Any]]:
        found = []
        for item in self.get_soup(address).select("li.booklink"):
            link = item.select_one("a[href^='/ebooks/']")
            title, author, cover = (item.select_one(css) for css in (".title", ".subtitle", "img"))
            if not link or not title or not re.fullmatch(r"/ebooks/\d+", link["href"]):
                continue
            found.append(
                {
                    "title": title.get_text(strip=True),
                    "url": HOME + link["href"],
                    "info": author.get_text(strip=True) if author else "",
                    "cover": urljoin(HOME, cover["src"]) if cover and cover.get("src") else "",
                }
            )
        return found

    def search_novel(self, query: str) -> List[Dict[str, Any]]:
        return self._listed(f"{HOME}/ebooks/search/?query={quote_plus(query)}")

    def browse(self, page: int = 1) -> List[Dict[str, Any]]:
        start = (max(1, int(page)) - 1) * 25 + 1
        return self._listed(f"{HOME}/ebooks/search/?sort_order=downloads&start_index={start}")

    def _text_url(self) -> str:
        match = re.search(r"/(?:ebooks|epub)/(\d+)", self.novel_url)
        if not match:
            raise ValueError(
                "Not a Project Gutenberg book: its address is gutenberg.org/ebooks/<number>"
            )
        return f"{HOME}/cache/epub/{match.group(1)}/pg{match.group(1)}-images.html"

    # The book read last, by its page's address: one page holds all its chapters.
    # One crawler reads many books, and a chapter is also asked for with no book
    # read first, so what is wanted is told by the address and nothing else.
    # Named here, as what read_novel_info adds to a crawler is saved with the novel.
    _book: Tuple[str, List[Tuple[str, str]]] = ("", [])

    def _chapters(self, address: str) -> List[Tuple[str, str]]:
        book = self._book
        if book[0] != address:
            book = self._book = (address, chapters_of(self.get_soup(address)))
        return book[1]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        facts: Dict[str, List[str]] = {}
        for row in soup.select("table.bibrec tr"):
            if row.th and row.td:
                facts.setdefault(row.th.get_text(strip=True), []).append(
                    " ".join(row.td.get_text(" ", strip=True).split())
                )
        heading = soup.select_one("h1")
        self.novel_title = (
            facts.get("Title") or [heading.get_text(strip=True) if heading else ""]
        )[0]
        # "Shelley, Mary Wollstonecraft, 1797-1851" is Mary Wollstonecraft Shelley
        names = [
            re.sub(r",\s*\d{3,4}\??-(\d{3,4}\??)?$", "", name) for name in facts.get("Author", [])
        ]
        self.novel_author = ", ".join(" ".join(reversed(name.split(", ", 1))) for name in names)
        cover = soup.select_one("img.cover-art")
        self.novel_cover = urljoin(HOME, cover["src"]) if cover else None
        self.novel_synopsis = (facts.get("Summary") or [""])[0]
        self.novel_tags = list(dict.fromkeys(["Book"] + facts.get("Subject", [])))
        self.novel_status = "Completed"

        text = self._text_url()
        for number, (title, _) in enumerate(self._chapters(text), start=1):
            self.chapters.append(Chapter(id=number, title=title, url=f"{text}#{number}"))

    def download_chapter_body(self, chapter: Chapter) -> str:
        address, _, place = str(chapter["url"]).partition("#")
        parts = self._chapters(address)
        number = int(place)
        if not 1 <= number <= len(parts):
            return ""
        part = BeautifulSoup(parts[number - 1][1], "html.parser")
        for picture in part.select("img[src]"):  # pictures are addressed from the book's page
            picture["src"] = urljoin(address, picture["src"])
        return self.cleaner.extract_contents(part)
