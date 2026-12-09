# -*- coding: utf-8 -*-
"""Crawler for https://nhentai.net/ — built on its public JSON API (/api/v2).

A gallery is one comic of one chapter. Galleries tagged lolicon, shotacon or
toddlercon (sexual content showing characters drawn as children) are refused,
and left out of search results.
"""

import logging
import re
from typing import Any, Dict, List
from urllib.parse import parse_qs, quote, urlsplit

from lncrawl.core import Chapter, LegacyCrawler, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

HOME = "https://nhentai.net"
API = f"{HOME}/api/v2"
THUMBS = "https://t1.nhentai.net"
IMAGES = "https://i1.nhentai.net"
# never downloaded: by name in a gallery, by id in search results
REFUSED = {"lolicon": 19440, "shotacon": 32341, "toddlercon": 159421}
_RE_GALLERY = re.compile(r"nhentai\.net/g/(\d+)")
_RE_LIST = re.compile(
    r"nhentai\.net/(artist|group|tag|parody|character|language|category)/([^/?#]+)"
)
HIDDEN = " ".join(f"-tag:{name}" for name in REFUSED)
LIST_PAGES_MOST = 40  # 25 a page: 1,000 galleries from one pasted link at most


def refused(tags: List[Dict[str, Any]]) -> str:
    """The refused tag a gallery carries, or ""."""
    for tag in tags:
        if tag.get("type") == "tag" and str(tag.get("slug") or tag.get("name")) in REFUSED:
            return str(tag.get("name") or tag.get("slug"))
    return ""


def _found(item: Dict[str, Any]) -> Dict[str, str]:
    return {
        "title": item.get("english_title") or item.get("japanese_title") or str(item["id"]),
        "url": f"{HOME}/g/{item['id']}/",
        "info": f"{item.get('num_pages') or '?'} pages",
        "cover": f"{THUMBS}/{item['thumbnail']}" if item.get("thumbnail") else "",
    }


def _query_of(url: str) -> str:
    """What an artist's, a tag's or a search's page lists, as a search ("" for others)."""
    match = _RE_LIST.search(url)
    if match:
        return f'{match.group(1)}:"{match.group(2).replace("-", " ")}"'
    if "nhentai.net/search" in url:
        return (parse_qs(urlsplit(url).query).get("q") or [""])[0].strip()
    return ""


class NHentaiCrawler(LegacyCrawler):
    has_manga = True
    can_search = True
    can_browse = True
    browse_label = "popular"
    base_url = ["https://nhentai.net/"]

    def initialize(self) -> None:
        self.init_executor(ratelimit=2)

    def _search(self, query: str, page: int = 1, sort: str = "date") -> Dict[str, Any]:
        """One page of galleries; those refused are left out."""
        asked = quote(f"{query} {HIDDEN}".strip())
        data = self.get_json(f"{API}/search?query={asked}&sort={sort}&page={page}")
        data["result"] = [
            item
            for item in data.get("result") or []
            if not set(item.get("tag_ids") or []) & set(REFUSED.values())
        ]
        return data

    def search_novel(self, query: str):
        # an artist's, a tag's or a search's link pasted in finds what it lists
        query = _query_of(query) or query
        return [_found(item) for item in self._search(query)["result"]]

    def browse(self, page: int = 1):
        return [_found(item) for item in self._search("", max(1, int(page)), "popular")["result"]]

    @classmethod
    def is_list(cls, url: str) -> bool:
        """Whether this link lists galleries (an artist, a tag, a search) rather than is one."""
        return bool(_query_of(url))

    def list_of(self, url: str) -> List[str]:
        """Every gallery an artist's, a tag's or a search's link lists, oldest first."""
        found: List[str] = []
        page, pages = 1, 1
        while page <= min(pages, LIST_PAGES_MOST):
            data = self._search(_query_of(url), page)
            pages = int(data.get("num_pages") or 1)
            found += [f"{HOME}/g/{item['id']}/" for item in data["result"]]
            page += 1
        return list(reversed(list(dict.fromkeys(found))))

    def read_novel_info(self):
        match = _RE_GALLERY.search(self.novel_url)
        if not match:
            raise LNException("That is not an nhentai gallery's page (nhentai.net/g/…)")
        data = self.get_json(f"{API}/galleries/{match.group(1)}")
        tags: List[Dict[str, Any]] = data.get("tags") or []
        why = refused(tags)
        if why:
            raise LNException(f"Not downloaded: this gallery is tagged {why}")

        names = data.get("title") or {}
        self.novel_title = names.get("pretty") or names.get("english") or match.group(1)
        self.novel_alt_titles = [
            name
            for name in dict.fromkeys([names.get("english"), names.get("japanese")])
            if name and name != self.novel_title
        ]
        cover = (data.get("cover") or data.get("thumbnail") or {}).get("path")
        if cover:
            self.novel_cover = f"{THUMBS}/{cover}"
        artists = [
            t["name"] for t in tags if t.get("type") in ("artist", "group") and t.get("name")
        ]
        self.novel_author = ", ".join(dict.fromkeys(artists))
        kinds = [str(t["name"]).title() for t in tags if t.get("type") == "category"]
        others = [
            str(t["name"]).title()
            for t in tags
            if t.get("type") in ("tag", "parody", "character") and t.get("name")
        ]
        # Adult first: hidden by Hide NSFW, sorted by the library ZIP's NSFW choice
        self.novel_tags = list(dict.fromkeys(["Adult"] + (kinds or ["Doujinshi"]) + others))
        self.novel_status = "Completed"

        self.volumes.append(Volume(id=1))
        self.chapters.append(
            Chapter(id=1, volume=1, title=self.novel_title, url=f"{HOME}/g/{match.group(1)}/")
        )

    def download_chapter_body(self, chapter):
        match = _RE_GALLERY.search(chapter["url"])
        if not match:
            return ""
        data = self.get_json(f"{API}/galleries/{match.group(1)}")
        why = refused(data.get("tags") or [])
        if why:
            raise LNException(f"Not downloaded: this gallery is tagged {why}")
        pages = sorted(data.get("pages") or [], key=lambda page: page.get("number") or 0)
        images = [f'<img src="{IMAGES}/{page["path"]}">' for page in pages if page.get("path")]
        return "<p>" + "</p><p>".join(images) + "</p>" if images else ""
