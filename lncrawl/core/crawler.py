from __future__ import annotations

from abc import ABC, abstractmethod
import base64
from contextlib import nullcontext
import hashlib
from io import BytesIO
import math
import os
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Union
from urllib.parse import urlsplit

from pydantic.networks import HttpUrl

from ..context import ctx
from ..exceptions import EmptyChapterError, LNException
from ..utils.chapter_content import has_chapter_content
from ..utils.file_tools import atomic_write
from ..utils.text_tools import format_title, normalize
from ..utils.url_tools import extract_base
from .models import Chapter, Novel, SearchResult, Volume

# Download workers a crawler gets when its caller does not ask for a number.
# Throughput is set by the per-host pacer in core/scraping.py, not by this: the
# workers only overlap each other's network latency, so a slow response no longer
# holds up the next chapter. A source that must stay sequential calls
# `self.taskman.init_executor(workers=1)` in `initialize()`.
DEFAULT_WORKERS: int = 4


def _is_whole_plain_jpeg(img: Any, data: bytes) -> bool:
    """A JPEG in a colour mode kept as is, and not cut short (ends with its end marker)."""
    return (
        img.format == "JPEG"
        and img.mode in ("L", "RGB")
        and data.rstrip(b"\0\r\n ")[-2:] == b"\xff\xd9"
    )


def _bare_host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def is_own_host(crawler: Any, url: str) -> bool:
    """Whether ``url`` is on one of the site's own hosts or their subdomains.

    The site's hosts are those in the crawler's ``base_url``. An address with
    no host counts as the site's own, so it is never treated more loosely.
    """
    host = _bare_host(url)
    if not host:
        return True
    bases = getattr(crawler, "base_url", None) or []
    if isinstance(bases, str):
        bases = [bases]
    for base in bases:
        own = _bare_host(str(base))
        if own and (host == own or host.endswith("." + own)):
            return True
    return False


def stand_in_marker(cover_file: Path) -> Path:
    """The file that says a novel's cover was drawn by the app, not downloaded."""
    return cover_file.with_name("cover.generated")


def is_stand_in_cover(cover_file: Path) -> bool:
    """Whether this cover is one the app drew because the real one failed.

    Marked since covers were drawn with a marker beside them; one drawn before
    that is told by its look: the app's size, and nothing but a few flat colours.
    A real cover taken for one is only downloaded again, and kept if that fails.
    """
    if stand_in_marker(cover_file).is_file():
        return True
    try:
        if not cover_file.is_file() or cover_file.stat().st_size > 120_000:
            return False
        from PIL import Image

        with Image.open(cover_file) as img:
            if img.size != (800, 1032):
                return False
            small = img.convert("RGB").resize((80, 103))
        flat = small.quantize(colors=64).convert("RGB")
        diff = sum(abs(a - b) for a, b in zip(small.tobytes(), flat.tobytes())) / (80 * 103 * 3)
        # Drawn ones measure up to about 4.3: at 3.0, one in forty was not
        # recognised (and a test of it failed now and then). The exact size
        # above does most of the telling; this only rules out a busy picture.
        return diff < 6.0
    except Exception:
        return False


class Crawler(ABC):
    base_url: Union[str, List[str]]

    language = ""
    has_mtl = False
    has_manga = False

    can_login = False
    can_search = False
    # lists its novels most popular first (see `popular`)
    can_rank = False
    # shows a page of what is popular on the site, with titles and covers (see `browse`)
    can_browse = False
    # what that list is, in a few words ("all-time popular", "popular today")
    browse_label = "popular"
    # the kinds `popular` and `browse` can be narrowed to, as the site names them
    # ("Manga", "Manhwa", "Manhua"), and the one they are narrowed to now ("": all)
    browse_kinds: List[str] = []
    only_kind = ""

    chapters_per_volume = 100
    auto_generate_cover = True

    is_disabled = False
    disable_reason = ""
    version = 0

    # ------------------------------------------------------------------------- #
    # Constructor & Destructors
    # ------------------------------------------------------------------------- #
    def __init__(
        self,
        workers: Optional[int] = None,
        parser: Optional[str] = None,
        origin: Optional[str] = None,
        requests_per_sec: Optional[float] = None,
    ) -> None:
        """
        Creates a standalone Crawler instance.

        Args:
        - origin (str): The origin URL of the source.
        - workers (int, optional): Number of concurrent workers to expect.
            Default: `DEFAULT_WORKERS`.
        - parser (Optional[str], optional): Desirable features of the parser. This can be the name of a specific parser
            ("lxml", "lxml-xml", "html.parser", or "html5lib") or it may be the type of markup to be used ("html", "html5", "xml").
        - requests_per_sec (float, optional): Cap on requests per second to any one
            host. 0 means uncapped; None takes the configured default. This, not the
            worker count, is what sets download speed — the scraper spaces requests
            per host, so an extra worker cannot send sooner.
        """
        if isinstance(self.base_url, str):
            self.base_url = [self.base_url]
        if not origin or origin not in self.base_url:
            origin = self.base_url[0]

        from .cleaner import TextCleaner
        from .scraping import new_scraper
        from .taskman import TaskManager

        self.cleaner = TextCleaner()
        self.taskman = TaskManager(workers=workers or DEFAULT_WORKERS)

        # Built from the process-wide configuration and state, so this crawler
        # shares one exit pool, one pacing record per origin, and one on-disk
        # memory with every other scraper here. A previously solved challenge
        # clearance for this host comes back through that memory, which is why a
        # restarted export no longer re-solves it — see core/scraping.py.
        self.scraper = new_scraper(
            origin=origin,
            parser=parser,
            requests_per_sec=requests_per_sec,
        )

    def close(self) -> None:
        self.scraper.close()
        self.taskman.close()

    # ------------------------------------------------------------------------- #
    # Methods to implement in crawler
    # ------------------------------------------------------------------------- #

    def initialize(self) -> None:
        pass

    def login(self, username_or_email: str, password_or_token: str) -> None:
        pass

    def search(self, query: str) -> Iterable[SearchResult]:
        """Search the source with the given query and yield SearchResult objects"""
        raise NotImplementedError()

    @abstractmethod
    def read_novel(self, novel: Novel) -> None:
        """Scrape the novel details from the source using novel.url"""
        raise NotImplementedError()

    @abstractmethod
    def download_chapter(self, chapter: Chapter) -> None:
        """Download the chapter from the source and set the body of chapter object."""
        raise NotImplementedError()

    # ------------------------------------------------------------------------- #
    # Utility methods that can be overriden
    # ------------------------------------------------------------------------- #

    @property
    def last_soup_url(self) -> str:
        """The last URL fetched. 1.x renamed this to ``Scraper.last_url``.

        Kept because source crawlers read and assign it, including user sources
        loaded from outside this repository, which a rename here would break.
        """
        return self.scraper.last_url

    @last_soup_url.setter
    def last_soup_url(self, url: str) -> None:
        self.scraper.last_url = url

    def absolute_url(self, any_url: Any, page_url: Optional[str] = None) -> str:
        url = str(any_url or "").strip().rstrip("/")
        if not url:
            return url

        scheme = url.split(":")[0]
        if scheme in ("http", "https"):
            return url

        base_url = extract_base(self.scraper.last_url).strip("/")
        if url.startswith("//"):
            scheme = base_url.split(":")[0]
            return f"{scheme}:{url}"

        if url.startswith("/"):
            return base_url + url

        if not page_url:
            page_url = self.scraper.last_url

        page_url = page_url.rstrip("/")

        if url.startswith("."):
            paths = page_url.split("/")
            parts = url.split("/")
            while parts and (parts[0] == ".." or parts[0] == "."):
                parts = parts[1:]
                if parts[0] == "..":
                    paths = paths[:-1]
            return "/".join(paths + parts)

        return f"{page_url}/{url}"

    def download_image(self, url: str, output_file: Path) -> None:
        """Download an image from the source and save it to the target file."""
        if not url:
            raise LNException("URL is missing")

        try:
            if output_file.stat().st_size > 0:
                os.utime(output_file)
                return
        except OSError:
            pass  # not there (or an empty one left by a pulled cable): fetched

        from PIL import Image

        data = self._image_bytes(url)
        img = Image.open(BytesIO(data))  # reads the header only
        if output_file.parent.name == "images":  # a page, not a cover
            from ..services import webp_pages

            smaller = webp_pages.to_webp(data) if webp_pages.wanted() else None
            if smaller is not None:
                # from the site's own picture, so compressed the once
                with atomic_write(output_file, "wb") as tmp:
                    tmp.write(smaller)
                return
        if _is_whole_plain_jpeg(img, data):
            # Already what would be written: keep the site's bytes as they are.
            # Decoding and re-encoding cost CPU on every page of a manga and
            # lost a little quality each time.
            with atomic_write(output_file, "wb") as tmp:
                tmp.write(data)
            return

        if img.mode not in ("L", "RGB", "YCbCr", "RGBX"):
            if img.mode == "RGBa":
                img = img.convert("RGBA").convert("RGB")
            else:
                img = img.convert("RGB")

        with atomic_write(output_file) as tmp:
            img.save(tmp, "JPEG")

    def _image_bytes(self, url: str) -> bytes:
        """The image at ``url`` as fetched, the way ``scraper.get_image`` fetches it."""
        if url.startswith("data:"):
            return base64.b64decode(url.split("base64,")[-1])
        from .scraping import fetching_image

        headers = self.image_headers(url)
        # An image host of its own may get a few more connections; the site's
        # own host keeps the two every request to it gets.
        marked = nullcontext() if is_own_host(self, url) else fetching_image()
        with marked:
            response = self.scraper.fetch("GET", url, headers=headers, navigation=False)
        return response.content

    def browse(self, page: int = 1) -> List[Dict[str, Any]]:
        """A page of what is popular on the site, for choosing without a title in mind.

        Each item as a search result is, with a cover where the site shows one:
        ``{"title", "url", "info", "cover"}``. An empty page is the end.
        """
        return []

    def popular(self) -> Iterator[str]:
        """The site's novels, most popular first, as the site itself ranks them.

        A source that can list them sets ``can_rank`` and gives their addresses
        here, page by page, as the site's own ranking pages show them.
        """
        return iter(())

    def image_headers(self, url: str) -> Dict[str, str]:
        """The headers an image (a cover or a manga page) is asked for with.

        A source whose image host wants something else sent overrides this.
        """
        return {"accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"}

    def download_cover(self, cover_url: str, cover_file: Path) -> None:
        # A stand-in cover (drawn when the real one could not be had) is replaced
        # as soon as the real one downloads. It used to count as "already there",
        # so a novel kept its stand-in for good, however often it was refreshed.
        stand_in = is_stand_in_cover(cover_file)
        try:
            if stand_in and cover_url:
                fresh = cover_file.with_name("cover.download.jpg")
                fresh.unlink(missing_ok=True)
                self.download_image(cover_url, fresh)
                os.replace(fresh, cover_file)
                stand_in_marker(cover_file).unlink(missing_ok=True)
            else:
                self.download_image(cover_url, cover_file)
            ctx.logger.debug(f"Cover saved: {cover_url} -> {cover_file}")
            return
        except Exception as e:
            # the reason in the line itself: 163 failures in one log said nothing
            # of why without debug logging on
            reason = str(e).strip().splitlines()[0][:200] if str(e).strip() else ""
            ctx.logger.warn(
                f"Cover download failed: {cover_url} ({type(e).__name__}"
                f"{': ' + reason if reason else ''})",
                exc_info=ctx.logger.is_debug,
            )
            if not self.auto_generate_cover:
                raise LNException("Failed to download cover") from e

        if cover_file.is_file():
            os.utime(cover_file)
            return

        from ..utils.imgen import generate_cover_image

        img = generate_cover_image()
        with atomic_write(cover_file) as tmp:
            img.save(tmp, "JPEG", optimized=True)
        stand_in_marker(cover_file).touch()
        ctx.logger.debug(f"Cover generated: {cover_file}")

    def format_novel(self, novel: Novel) -> None:
        if not novel.title:
            raise LNException("Novel title is missing")

        crawler_version = getattr(self, "version", None)
        novel.crawler_version = crawler_version

        novel.title = format_title(novel.title)
        novel.author = ", ".join(filter(None, map(format_title, novel.author.split(","))))
        novel.tags = list(filter(None, map(normalize, set(novel.tags or []))))

        total_volumes = len(novel.volumes)
        total_chapters = len(novel.chapters)

        novel.volumes.sort(key=lambda x: x.id)
        novel.chapters.sort(key=lambda x: x.id)

        if total_volumes == 0 and total_chapters > 0:
            total_volumes = math.ceil(total_chapters / self.chapters_per_volume)
            novel.volumes = [Volume(id=i + 1) for i in range(total_volumes)]

        vol_id_map: Dict[int, int] = {}
        for index, volume in enumerate(novel.volumes):
            volume.crawler_version = crawler_version
            vol_id_map[volume.id] = index
            volume.id = index + 1
            volume.chapters = 0
            volume.title = format_title(volume.title) or f"Volume {volume.id}"

        unknown_volume = Volume(
            id=total_volumes + 1,
            title="Unknown",
            crawler_version=crawler_version,
            chapters=0,
        )

        for index, chapter in enumerate(novel.chapters):
            chapter.crawler_version = crawler_version
            chapter.id = index + 1
            chapter.url = HttpUrl(chapter.url).encoded_string()
            chapter.title = format_title(chapter.title) or f"Chapter {chapter.id}"

            if chapter.volume not in vol_id_map:
                chapter.volume = 1 + (index // self.chapters_per_volume)

            vol_index = vol_id_map.get(chapter.volume, -1)
            if vol_index == -1 and novel.volumes[-1] != unknown_volume:
                novel.volumes.append(unknown_volume)

            volume = novel.volumes[vol_index]
            chapter.volume = volume.id
            volume.chapters += 1

    def format_chapter(self, chapter: Chapter) -> None:
        if not chapter.title:
            raise LNException("Chapter title is missing")

        crawler_version = getattr(self, "version", None)
        chapter.crawler_version = crawler_version

        chapter.title = format_title(chapter.title)
        chapter.body = (chapter.body or "").strip()
        chapter.success = has_chapter_content(chapter.body)
        if not chapter.success:
            raise EmptyChapterError(f"No chapter content: {chapter.url}")
        self._extract_images(chapter)

    def _extract_images(self, chapter: Chapter) -> None:
        chapter.setdefault("images", {})
        if ctx.config.crawler.ignore_images or not chapter.body:
            return

        soup = self.scraper.make_soup(chapter.body)
        for img in soup.select("img[src]"):
            src_url = img.get_attr("src")
            if not src_url:
                continue

            full_url = self.absolute_url(src_url, page_url=chapter.url)
            if not full_url.startswith("http"):
                continue

            id_text = str([chapter.url, full_url])
            image_id = hashlib.md5(id_text.encode()).hexdigest()
            img.attrs = {"src": f"images/{image_id}.jpg", "alt": image_id}
            chapter.images[image_id] = full_url

        if chapter.images:
            chapter.body = soup.body.inner_html
