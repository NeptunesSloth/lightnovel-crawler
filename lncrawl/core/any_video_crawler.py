"""A crawler for any page that plays a video, used when no source knows the site."""

import logging
from typing import Optional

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
        for index, video in enumerate(videos, start=1):
            title = video["title"] or f"Episode {index}"
            if len(videos) == 1 and not found.get("channel"):
                title = self.novel_title
            self.chapters.append(Chapter(id=index, volume=1, title=title, url=video["url"]))

    def download_chapter_body(self, chapter):
        # the engine fetches what this page plays into the library (see _save_video)
        chapter["video"] = {"kind": "page", "url": str(chapter["url"])}
        return "<p>Episode</p>"
