"""A crawler for any page that plays a video, used when no source knows the site."""

import logging
from typing import List, Optional, Set

from .legacy import LegacyCrawler
from .models import Chapter, Volume

logger = logging.getLogger(__name__)


class AnyVideoCrawler(LegacyCrawler):
    """A film or a show from a link: what the page plays, fetched into the library.

    One video is a film ("Movie"), several a show ("TV Show"): the tags the
    Reader files them by.
    """

    has_video = True

    def __init__(self, origin: Optional[str] = None, **kwargs) -> None:
        self.base_url = [origin] if origin else [""]
        super().__init__(origin=origin, **kwargs)

    def initialize(self) -> None:
        # a film is hundreds of megabytes: two at a time is plenty
        self.init_executor(workers=2)

    def search_novel(self, query):
        return []

    def read_novel_info(self):
        from ..services import any_video

        found = any_video.probe(self.novel_url)
        if not found:
            raise ValueError(f"No video was found at {self.novel_url}")
        videos = found["videos"]
        self.novel_title = found["title"]
        if found.get("cover"):
            self.novel_cover = found["cover"]
        if found.get("synopsis"):
            self.novel_synopsis = found["synopsis"]
        self.novel_tags = ["Movie"] if len(videos) == 1 else ["TV Show"]
        if found.get("channel"):
            # followed: Grab everything looks for its new uploads
            self.novel_tags = ["TV Show", "Channel"]
        if found.get("adult"):
            self.novel_tags.append("Adult")  # hidden by Hide NSFW, sorted by the ZIP's NSFW choice
        elif not found.get("channel"):  # a channel is no show a poster site knows
            from ..services import posters

            poster = posters.poster_url(self.novel_title, len(videos) > 1)
            if poster:
                self.novel_cover = poster
        self.volumes.append(Volume(id=1))
        serials = list(range(1, len(videos) + 1))
        if found.get("channel"):
            serials = self._channel_serials([v["url"] for v in videos])
        listed: Set[int] = set()
        for index, video in zip(serials, videos):
            if index in listed:
                continue  # listed twice
            listed.add(index)
            title = video["title"] or f"Episode {index}"
            if len(videos) == 1 and not found.get("channel"):
                title = self.novel_title
            self.chapters.append(Chapter(id=index, volume=1, title=title, url=video["url"]))

    def _channel_serials(self, urls: List[str]) -> List[int]:
        """Each upload's number: the one it already has, else the next after the last.

        A channel's videos are numbered by URL, not by place in its list: one
        taken down would otherwise move every later one along, and an episode
        already downloaded would be given the next one's name.
        """
        try:
            from ..context import ctx

            novel = ctx.novels.find_by_url(self.novel_url)
            kept = {c.url: c.serial for c in ctx.chapters.list(novel_id=novel.id)} if novel else {}
        except Exception as error:  # no library to look in: numbered afresh
            logger.debug(f"No numbers kept for {self.novel_url}: {error}")
            kept = {}
        last = max(kept.values(), default=0)
        serials: List[int] = []
        for url in urls:
            if url not in kept:
                last += 1
                kept[url] = last
            serials.append(kept[url])
        return serials

    def download_chapter_body(self, chapter):
        # the engine fetches what this page plays into the library (see _save_video)
        chapter["video"] = {"kind": "page", "url": str(chapter["url"])}
        return "<p>Episode</p>"
