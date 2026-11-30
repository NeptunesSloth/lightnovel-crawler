# -*- coding: utf-8 -*-
"""Crawler for https://animeheaven.me/ — anime. Each episode is one video file,
saved to the library so it plays with no connection; the chapter is its player."""

import logging
import re
import threading
from urllib.parse import quote_plus, urljoin

from lncrawl.core import Chapter, LegacyCrawler, Volume

logger = logging.getLogger(__name__)

HOME = "https://animeheaven.me"
_RE_ID = re.compile(r"^[0-9a-f]{32}$")
# The site says which episode is wanted with a cookie, and a crawler's requests
# share its cookies: one episode is asked for at a time.
_gate = threading.Lock()


class AnimeHeavenCrawler(LegacyCrawler):
    has_video = True
    can_search = True
    can_browse = True
    browse_label = "popular today"
    base_url = [f"{HOME}/"]

    def initialize(self) -> None:
        # an episode is hundreds of megabytes: two at a time is plenty
        self.init_executor(workers=2)

    def search_novel(self, query):
        soup = self.get_soup(f"{HOME}/search.php?s={quote_plus(query)}")
        results = []
        for item in soup.select("div.similarimg"):
            a = item.select_one('.similarname a[href^="anime.php?"]')
            if not a:
                continue
            picture = item.select_one("img.coverimg")
            results.append(
                {
                    "title": a.get_text(" ", strip=True),
                    "url": f"{HOME}/{a['href']}",
                    "info": "Anime",
                    "cover": urljoin(f"{HOME}/", picture["src"])
                    if picture and picture.get("src")
                    else "",
                }
            )
        return results

    def browse(self, page: int = 1):
        if page > 1:
            return []  # the chart is one page
        soup = self.get_soup(f"{HOME}/popular.php")
        found = []
        for chart in soup.select("div.chart"):
            a = chart.select_one('.charttitle a[href^="anime.php?"]')
            if not a:
                continue
            picture = chart.select_one("img.coverimg")
            episodes = chart.select_one(".chartep")
            found.append(
                {
                    "title": a.get_text(" ", strip=True),
                    "url": urljoin(f"{HOME}/", a["href"]),
                    "info": f"Episode {episodes.get_text(strip=True)} out" if episodes else "Anime",
                    "cover": urljoin(f"{HOME}/", picture["src"])
                    if picture and picture.get("src")
                    else "",
                }
            )
        return found

    def read_novel_info(self):
        soup = self.get_soup(self.novel_url)

        title = soup.select_one(".infotitle")
        self.novel_title = title.get_text(" ", strip=True) if title else ""
        logger.info("Anime title: %s", self.novel_title)

        cover = soup.select_one("img.posterimg")
        if cover and cover.get("src"):
            self.novel_cover = urljoin(f"{HOME}/", cover["src"])

        synopsis = soup.select_one(".infodes")
        if synopsis:
            self.novel_synopsis = synopsis.get_text(" ", strip=True)

        tags = [a.get_text(strip=True) for a in soup.select(".infotags a")]
        self.novel_tags = list(dict.fromkeys(["Anime"] + [tag for tag in tags if tag]))

        # "Episodes: 220 Year: 2002-2007": a range of years is a finished series,
        # an episode count with a + after it one still coming out
        facts = soup.select_one(".infoyear")
        text = facts.get_text(" ", strip=True) if facts else ""
        if re.search(r"Episodes:\s*\d+\+", text):
            self.novel_status = "Ongoing"
        elif re.search(r"Year:\s*\d{4}\s*-\s*\d{4}", text):
            self.novel_status = "Completed"

        # Episodes are listed newest first; each carries its own id and number.
        listed = []
        for a in soup.select('a[onclick^="gatea"]'):
            episode_id = (a.get("id") or "").strip()
            number = a.select_one(".watch2")
            if not _RE_ID.match(episode_id) or not number:
                continue
            listed.append((number.get_text(strip=True), episode_id))
        for number, episode_id in reversed(listed):
            chap_id = 1 + len(self.chapters)
            vol_id = 1 + (chap_id - 1) // 100
            if len(self.volumes) < vol_id:
                self.volumes.append(Volume(id=vol_id))
            self.chapters.append(
                Chapter(
                    id=chap_id,
                    volume=vol_id,
                    title=f"Episode {number}",
                    # the page is the same for every episode; its id tells them apart
                    url=f"{HOME}/gate.php#{episode_id}",
                )
            )

    def download_chapter_body(self, chapter):
        episode_id = str(chapter["url"]).rsplit("#", 1)[-1]
        if not _RE_ID.match(episode_id):
            return "<p>Episode</p>"
        with _gate:
            self.scraper.set_cookie("key", episode_id, domain="animeheaven.me")
            soup = self.get_soup(f"{HOME}/gate.php")
        # the player's own source: a comment in the page holds a short decoy clip
        source = soup.select_one("video#vid source[src]")
        if source:
            # the engine downloads this file into the library (see _save_video)
            chapter["video"] = {"url": urljoin(f"{HOME}/", source["src"])}
        # stands in until the video is saved; with no video the episode fails
        return "<p>Episode</p>"
