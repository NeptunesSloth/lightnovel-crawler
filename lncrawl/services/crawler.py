from contextlib import contextmanager
from difflib import SequenceMatcher
import logging
from pathlib import Path
import re
from threading import Event, Lock
from time import monotonic, sleep
from typing import Callable, Dict, Iterator, List, Optional, Set, Tuple, Union

from pydantic import HttpUrl
import sqlmodel as sq

from ..context import ctx
from ..core import Chapter as CrawlerChapter, Crawler, Novel as CrawlerNovel, SearchResult, transfer
from ..core.request_budget import request_budget, waiting_turn
from ..dao import Chapter, ChapterImage, Novel
from ..exceptions import AbortedException, EmptyChapterError, ServerErrors
from ..utils import novel_status
from ..utils.chapter_content import has_chapter_content
from ..utils.sitemap import collect_sitemap_urls, learn_shapes, title_from_url
from ..utils.time_utils import current_timestamp
from ..utils.url_tools import extract_host
from . import novel_fix

logger = logging.getLogger(__name__)

# An episode's video smaller than this is an error page or a cut download.
VIDEO_LEAST = 200_000


_RE_ADDRESS = re.compile(r"\s*(?:<[^>]+>\s*)*[\w-]+(?:\.[\w-]+)+(?:/\S*)?\s*(?:<[^>]+>\s*)*")


def without_site_stamps(vtt: str) -> str:
    """Subtitles without the lines that are only a web address (a site's stamp)."""
    kept = []
    for block in re.split(r"\n[ \t]*\n", vtt.replace("\r\n", "\n")):
        lines = block.strip("\n").split("\n")
        timing = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if timing is not None and _RE_ADDRESS.fullmatch(" ".join(lines[timing + 1 :]) or "x x"):
            continue
        kept.append(block.strip("\n"))
    return "\n\n".join(kept) + "\n"


def video_file(novel_id: str, serial: int) -> str:
    """Where an episode's video is kept, relative to the library."""
    return f"novels/{novel_id}/videos/{serial:06}.mp4"


# Time allowed for a novel's details page and its whole chapter list.
NOVEL_DETAILS_SECONDS: float = 600
# However much of it was spent waiting for turns behind other downloads, a
# novel's details and chapter list are given up on after this long (and tried
# again in a later pass), so one cannot hold a download slot for hours.
NOVEL_DETAILS_WALL: float = 30 * 60

# How long an idle pooled crawler is kept for the next chapter or image job.
POOL_IDLE_SECONDS: float = 300
# Idle crawlers kept per (user, site). Busy ones are not counted, so this only
# bounds how many sit around once a burst of jobs has finished.
POOL_MAX_IDLE: int = 8

_PoolKey = Tuple[str, str]


def _reachable(novel_id: str) -> None:
    """Stop (BookDriveUnplugged) when the novel's books are on a drive that is not plugged in."""
    books = getattr(ctx, "books", None)
    if books is not None:
        books.require(novel_id)


class CrawlerService:
    """Fetches novels, chapters and images through source crawlers.

    The server runs every chapter and every image as a job of its own. Building a
    crawler for each one meant running the source's `initialize()` and, for a
    source that needs an account, logging in again: once per chapter. Chapter
    and image fetches therefore borrow a crawler from a small pool keyed by user
    and site instead. A borrowed crawler serves one job at a time, so the per-job
    cancellation signal swapped onto its scraper is never shared.
    """

    def __init__(self) -> None:
        self._pool_lock: Lock = Lock()
        self._pool: Dict[_PoolKey, List[Tuple[float, Crawler]]] = {}

    def close(self) -> None:
        """Close every idle pooled crawler."""
        with self._pool_lock:
            idle = [crawler for entries in self._pool.values() for _, crawler in entries]
            self._pool.clear()
        for crawler in idle:
            self._close_quietly(crawler)

    @staticmethod
    def _close_quietly(crawler: Crawler) -> None:
        try:
            crawler.close()
        except Exception:
            logger.debug("Failed to close pooled crawler", exc_info=True)

    @staticmethod
    def _pool_key(user_id: str, url: str) -> _PoolKey:
        return (user_id, extract_host(url) or url)

    def _borrow(self, key: _PoolKey) -> Optional[Crawler]:
        expired: List[Crawler] = []
        crawler: Optional[Crawler] = None
        cutoff: float = monotonic() - POOL_IDLE_SECONDS
        with self._pool_lock:
            for pool_key, entries in list(self._pool.items()):
                expired.extend(c for at, c in entries if at < cutoff)
                fresh = [(at, c) for at, c in entries if at >= cutoff]
                if fresh:
                    self._pool[pool_key] = fresh
                else:
                    del self._pool[pool_key]
            entries = self._pool.get(key)
            if entries:
                crawler = entries.pop()[1]
        for old in expired:
            self._close_quietly(old)
        return crawler

    def _give_back(self, key: _PoolKey, crawler: Crawler) -> None:
        with self._pool_lock:
            entries = self._pool.setdefault(key, [])
            if len(entries) < POOL_MAX_IDLE:
                entries.append((monotonic(), crawler))
                return
        self._close_quietly(crawler)

    def _record_chapter_failure(self, chapter: Chapter, error: Exception) -> None:
        chapter.extra = {
            **chapter.extra,
            "download_status": "empty" if isinstance(error, EmptyChapterError) else "failed",
            "download_error": str(error)[:1000],
        }
        with ctx.db.session() as sess:
            sess.merge(chapter)
            sess.commit()

    def pending_chapter_ids(self, chapter_ids: List[str]) -> List[str]:
        """Keep cache hits out of the rate-limited download queue."""
        selected = list(dict.fromkeys(chapter_ids))
        pending: List[str] = []
        for offset in range(0, len(selected), 500):
            batch = selected[offset : offset + 500]
            chapters = {chapter.id: chapter for chapter in ctx.chapters.get_many(batch)}
            by_novel: Dict[str, List[int]] = {}
            for chapter in chapters.values():
                by_novel.setdefault(chapter.novel_id, []).append(chapter.serial)
            saved = {
                novel_id: ctx.files.chapters_with_content(novel_id, serials)
                for novel_id, serials in by_novel.items()
            }
            for chapter_id in batch:
                chapter = chapters.get(chapter_id)
                if chapter is None or chapter.serial not in saved.get(chapter.novel_id, ()):
                    pending.append(chapter_id)
        return pending

    def pending_image_ids(self, image_ids: List[str]) -> List[str]:
        selected = list(dict.fromkeys(image_ids))
        pending: List[str] = []
        stored: Dict[str, Set[str]] = {}
        for offset in range(0, len(selected), 500):
            batch = selected[offset : offset + 500]
            images = {image.id: image for image in ctx.images.get_many(batch)}
            # One listing of each novel's images folder. A stat of each page
            # was 30,000 of them for a long manga, before its first request;
            # an empty file (a pulled cable) does not count as downloaded.
            for novel_id in {image.novel_id for image in images.values()}:
                if novel_id not in stored:
                    stored[novel_id] = ctx.files.stored_images(novel_id)
            pending.extend(
                image_id
                for image_id in batch
                if image_id not in images
                or image_id not in stored.get(images[image_id].novel_id, ())
            )
        return pending

    @contextmanager
    def prepare_crawler(
        self,
        user_id: str,
        url: str,
        signal: Optional[Event] = None,
        custom_crawler: Optional[Crawler] = None,
        pooled: bool = False,
    ) -> Iterator[Crawler]:
        """Yield a crawler for ``url``, logged in as the user if the source allows.

        ``pooled`` borrows an idle crawler for the same user and site and returns
        it afterwards instead of closing it. Only for chapter and image fetches:
        `read_novel` leaves per-novel state on the instance that must not leak
        into another novel's details.
        """
        key: Optional[_PoolKey] = None
        crawler = custom_crawler
        if crawler is None and pooled:
            key = self._pool_key(user_id, url)
            crawler = self._borrow(key)
        if crawler is None:
            crawler = ctx.sources.init_crawler(url)

        prev_signal = crawler.scraper.signal
        if signal:
            crawler.scraper.signal = signal

        try:
            # login
            can_login = getattr(crawler, "can_login", False)
            logged_in = getattr(crawler, "__logged_in__", False)
            if can_login and not logged_in:
                login = ctx.secrets.get_login(user_id, url)
                if login:
                    crawler.login(login.username, login.password)
                    setattr(crawler, "__logged_in__", True)

            yield crawler

        finally:
            crawler.scraper.signal = prev_signal
            if custom_crawler is None:
                if key is not None:
                    self._give_back(key, crawler)
                else:
                    crawler.close()

    def fetch_novel(
        self,
        user_id: str,
        url: Union[str, HttpUrl],
        signal: Optional[Event] = None,
        custom: Optional[Crawler] = None,
    ) -> Novel:
        cancellation = signal or (custom.scraper.signal if custom is not None else None)
        # A big novel on a slow site lists its chapters over many pages; three
        # minutes was not enough for some, and the timeout then read as the site
        # throttling the export, which slowed it right down for nothing.
        with request_budget(
            cancellation,
            seconds=NOVEL_DETAILS_SECONDS,
            label="Novel details request",
            wall=NOVEL_DETAILS_WALL,
        ):
            return self._fetch_novel(user_id, url, signal, custom)

    def _fetch_novel(
        self,
        user_id: str,
        url: Union[str, HttpUrl],
        signal: Optional[Event] = None,
        custom: Optional[Crawler] = None,
    ) -> Novel:
        # validate url
        if isinstance(url, str):
            url = HttpUrl(url)
        if not url.host:
            raise ServerErrors.invalid_url.with_extra(url)
        novel_url = str(url)

        with self.prepare_crawler(user_id, novel_url, signal, custom) as crawler:
            # fetch novel metadata
            model = CrawlerNovel(url=novel_url)
            crawler.read_novel(model)
            if not model.title:
                raise ServerErrors.no_novel_title
            crawler.format_novel(model)
            assert model.volumes is not None
            assert model.chapters is not None

            # get or create novel object
            novel = ctx.novels.find_by_url(novel_url)
            if novel and not model.chapters and ctx.chapters.list_ids(novel_id=novel.id):
                # the page read was not the novel's (a block page, a changed
                # site): nothing of what the library has is touched
                raise ServerErrors.no_chapters.with_extra(
                    "The site gave no chapter list; the novel is left as it is"
                )
            if not novel:
                with ctx.db.session() as sess:
                    novel = Novel(
                        url=novel_url,
                        title=model.title,
                        cover_url=model.cover_url,
                        domain=extract_host(novel_url),
                    )
                    sess.add(novel)
                    sess.commit()

            # update novel info
            novel.title = model.title
            novel.authors = model.author
            novel.cover_url = model.cover_url
            novel.domain = extract_host(novel_url)
            novel.manga = model.is_manga or crawler.has_manga
            novel.mtl = model.is_mtl or crawler.has_mtl
            novel.synopsis = model.synopsis
            novel.tags = model.tags or []
            novel.rtl = model.is_rtl or False
            novel.language = model.language
            novel.volume_count = len(model.volumes)
            novel.chapter_count = len(model.chapters)

            # update novel extra
            extra = dict(**novel.extra)
            extra.update(model.get_extras())
            extra["crawler_version"] = crawler.version
            # completed / ongoing / hiatus / cancelled, from whatever the source
            # gave; a fetch that finds nothing keeps what an earlier one found
            status = novel_status.detect(
                model.get("status") or model.get("novel_status"),
                model.tags or [],
                model.chapters[-1].title if model.chapters else "",
            )
            if status:
                extra["status"] = status
            # other names the novel goes by, for searching the library
            alt_titles = model.get("alt_titles") or model.get("novel_alt_titles")
            if isinstance(alt_titles, list) and alt_titles:
                extra["alt_titles"] = [str(t) for t in alt_titles if t][:50]
            novel.extra = extra
            # a title, kind or poster put right by hand stays right
            novel_fix.keep_fixes(novel)

            # save updates
            with ctx.db.session() as sess:
                sess.merge(novel)
                sess.commit()

            # add or update tags
            ctx.tags.insert(novel.tags)

            # add or update volumes
            ctx.volumes.sync(novel.id, model.volumes)

            # add or update chapters
            ctx.chapters.sync(novel.id, model.chapters)
            kept = len(ctx.chapters.list_ids(novel_id=novel.id))
            if kept != novel.chapter_count:
                # downloaded chapters the site no longer lists are kept
                novel.chapter_count = kept
                with ctx.db.session() as sess:
                    sess.merge(novel)
                    sess.commit()

            # download cover (unless one was chosen by hand)
            if not novel_fix.has_own_cover(novel):
                crawler.download_cover(
                    novel.cover_url or "",
                    ctx.files.resolve(novel.cover_file),
                )

            # update output path time (prevents cleaner to delete it)
            ctx.files.utime(f"novels/{novel.id}")

        logger.debug(
            f"Fetched novel: {novel.title} - {novel.chapter_count} chapters | {novel.volume_count} volumes | {novel.url}"
        )
        return novel

    def fetch_chapter(
        self,
        user_id: str,
        chapter_id: str,
        signal: Optional[Event] = None,
        custom: Optional[Crawler] = None,
        refresh: bool = False,
    ) -> Chapter:
        cancellation = signal or (custom.scraper.signal if custom is not None else None)
        with request_budget(cancellation):
            return self._fetch_chapter(user_id, chapter_id, signal, custom, refresh)

    def _fetch_chapter(
        self,
        user_id: str,
        chapter_id: str,
        signal: Optional[Event] = None,
        custom: Optional[Crawler] = None,
        refresh: bool = False,
    ) -> Chapter:
        chapter = ctx.chapters.get(chapter_id)
        novel = ctx.novels.get(chapter.novel_id)
        _reachable(chapter.novel_id)
        try:
            url = HttpUrl(chapter.url)
        except Exception:
            raise ServerErrors.invalid_url
        if not url.host:
            raise ServerErrors.invalid_url

        with self.prepare_crawler(user_id, novel.url, signal, custom, pooled=True) as crawler:
            # check if download is necessary
            available = chapter.is_available
            if not refresh and available:
                if not chapter.is_done:
                    # The text was saved but the row never said so: the process
                    # stopped in between. Without this the chapter stays counted
                    # as missing, since every later run skips it as downloaded.
                    chapter.is_done = True
                    with ctx.db.session() as sess:
                        sess.exec(
                            sq.update(Chapter)
                            .where(sq.col(Chapter.id) == chapter.id)
                            .values(is_done=True, updated_at=current_timestamp())
                        )
                        sess.commit()
                logger.debug(f"Skipped: {novel.title}] - Chapter {chapter.serial}")
                return chapter

            # Old versions marked empty cached chapters complete. Clear that
            # status so a failed repair is still counted as missing by exports.
            if chapter.is_done and not available:
                chapter.is_done = False
                with ctx.db.session() as sess:
                    sess.merge(chapter)
                    sess.commit()

            # get chapter content
            # A chapter the site already answered empty on an earlier pass gets
            # one try now, not three: in a real library some 3,600 such chapters
            # cost three paced requests and two sleeps each, on every run.
            attempts = 1 if chapter.extra.get("download_status") == "empty" else 3
            model: Optional[CrawlerChapter] = None
            for attempt in range(attempts):
                if crawler.scraper.signal.is_set():
                    raise AbortedException()
                model = CrawlerChapter(
                    url=str(url),
                    id=chapter.serial,
                    title=chapter.title,
                )
                model.update(chapter.extra)
                try:
                    crawler.download_chapter(model)
                    crawler.format_chapter(model)
                    # an episode: its video is saved to the library, and the
                    # chapter is a player for that file (set after formatting,
                    # which strips video tags from a chapter's text)
                    self._save_video(crawler, chapter, model)
                    # Source plugins may override format_chapter, so enforce
                    # the same invariant at the persistence boundary too.
                    if not model.body or not has_chapter_content(model.body):
                        raise EmptyChapterError(f"No chapter content: {model.url}")
                    break
                except EmptyChapterError as error:
                    if attempt == attempts - 1:
                        self._record_chapter_failure(chapter, error)
                        raise
                    logger.warning(f"Empty chapter response; retrying {chapter.url}")
                    if crawler.scraper.signal.wait(attempt + 1):
                        raise AbortedException()
                except AbortedException:
                    raise
                except Exception as error:
                    self._record_chapter_failure(chapter, error)
                    raise

            assert model is not None and model.body is not None

            # save chapter content
            ctx.files.save_text(chapter.content_file, model.body)

            # save chapter images
            ctx.images.sync(chapter, model.images)

            # set extras
            extra = dict(**chapter.extra)
            extra.update(model.get_extras())
            extra.pop("download_status", None)
            extra.pop("download_error", None)
            extra["crawler_version"] = crawler.version
            # Lets the chapter job skip looking for images to fetch when there are none.
            extra["image_count"] = len(model.images)
            chapter.extra = extra

            # update title and status
            chapter.is_done = True
            chapter.title = model.title
            chapter.updated_at = current_timestamp()

            # update db: a plain UPDATE, where merge() would read the row back first
            with ctx.db.session() as sess:
                sess.exec(
                    sq.update(Chapter)
                    .where(sq.col(Chapter.id) == chapter.id)
                    .values(
                        extra=chapter.extra,
                        is_done=chapter.is_done,
                        title=chapter.title,
                        updated_at=chapter.updated_at,
                    )
                )
                sess.commit()

            logger.debug(f"Downloaded chapter: {novel.title}] - Chapter {chapter.serial}")
            return chapter

    def _save_video(self, crawler: Crawler, chapter: Chapter, model: CrawlerChapter) -> None:
        """Download the video a source named for this episode; the chapter becomes its player.

        The source's ``download_chapter`` leaves ``video`` on the chapter: the
        file's address and the headers its host wants. Nothing is streamed
        later: the Reader plays the file kept in the library.
        """
        video = model.pop("video", None) if "video" in model else None
        if not isinstance(video, dict) or not video.get("url"):
            if getattr(crawler, "has_video", False):
                # an episode with no video found is not a chapter of a few words
                raise EmptyChapterError(f"The site gave no video for this episode: {model.url}")
            return
        relative = video_file(chapter.novel_id, chapter.serial)
        target = ctx.files.resolve(relative)
        if not (target.is_file() and target.stat().st_size >= VIDEO_LEAST):
            target.parent.mkdir(parents=True, exist_ok=True)
            # The chapter's time limit is for a page of text; while a file of
            # hundreds of megabytes arrives its clock stands still. A transfer
            # that stops is caught by the read timeout instead.
            with waiting_turn():
                if video.get("kind") == "page":
                    # whatever the page plays, found and fetched by yt-dlp
                    from . import any_video

                    any_video.save(str(video["url"]), target, crawler.scraper.signal)
                elif video.get("kind") == "hls":
                    # a stream of short pieces, joined into one file here
                    from . import hls

                    hls.save(crawler, video, target, crawler.scraper.signal)
                else:
                    crawler.scraper.get_file(
                        str(video["url"]),
                        target,
                        headers=dict(video.get("headers") or {}),
                        signal=transfer.Beat(crawler.scraper.signal),
                    )
            if not target.is_file() or target.stat().st_size < VIDEO_LEAST:
                target.unlink(missing_ok=True)
                raise EmptyChapterError(f"The episode's video did not download: {model.url}")
            with open(target, "rb") as file:
                if file.read(12)[4:8] != b"ftyp":
                    target.unlink(missing_ok=True)
                    raise EmptyChapterError(f"What came was not a video file: {model.url}")
        name = target.name
        if video.get("kind") == "page":
            from .any_video import tracks_beside

            tracks = tracks_beside(target)
        else:
            tracks = self._save_subtitles(crawler, video, target)
        model.body = (
            f'<p><video controls preload="metadata" src="videos/{name}">{tracks}</video></p>'
        )

    def _save_subtitles(self, crawler: Crawler, video: dict, target: Path) -> str:
        """Keep the episode's subtitles beside it; the player's <track> lines for them.

        Subtitles that will not come are done without: the episode still plays.
        """
        tracks = ""
        for index, subtitle in enumerate(video.get("subtitles") or []):
            language = re.sub(r"[^a-z-]", "", str(subtitle.get("language") or "").lower())[:8]
            url = str(subtitle.get("url") or "")
            if not language or not url:
                continue
            file = target.with_name(f"{target.stem}.{language}.vtt")
            try:
                if not (file.is_file() and file.stat().st_size):
                    # their host asks for what the video's pieces are asked with
                    headers = dict(video.get("piece_headers") or video.get("headers") or {})
                    text = crawler.scraper.fetch("GET", url, headers=headers, navigation=False).text
                    if not text.lstrip("\ufeff").startswith("WEBVTT"):
                        continue
                    file.write_text(without_site_stamps(text), encoding="utf-8")
            except Exception as error:
                logger.info(f"Subtitles ({language}) did not come: {error}")
                continue
            label = re.sub(r'[<>"&]', "", str(subtitle.get("label") or language))
            first = " default" if not tracks else ""
            tracks += (
                f'<track kind="subtitles" srclang="{language}" label="{label}" '
                f'src="videos/{file.name}"{first}>'
            )
        return tracks

    def fetch_image(
        self,
        user_id: str,
        image_id: str,
        signal: Optional[Event] = None,
        custom: Optional[Crawler] = None,
        refresh: bool = False,
    ) -> ChapterImage:
        cancellation = signal or (custom.scraper.signal if custom is not None else None)
        with request_budget(cancellation):
            return self._fetch_image(user_id, image_id, signal, custom, refresh)

    def _fetch_image(
        self,
        user_id: str,
        image_id: str,
        signal: Optional[Event] = None,
        custom: Optional[Crawler] = None,
        refresh: bool = False,
    ) -> ChapterImage:
        image = ctx.images.get(image_id)
        novel = ctx.novels.get(image.novel_id)
        _reachable(image.novel_id)
        try:
            url = HttpUrl(image.url)
        except Exception:
            raise ServerErrors.invalid_url
        if not url.host:
            raise ServerErrors.invalid_url

        with self.prepare_crawler(user_id, novel.url, signal, custom, pooled=True) as crawler:
            # check if download is necessary
            if not refresh and image.is_available:
                logger.debug(f"Skipped: {novel.title}] - Image {image.id}")
                return image

            # download image
            file = ctx.files.resolve(image.image_file)
            crawler.download_image(str(url), file)

            image.is_done = file.is_file()
            extra = dict(**image.extra)
            extra["crawler_version"] = crawler.version
            image.extra = extra

            # update db
            with ctx.db.session() as sess:
                sess.merge(image)
                sess.commit()

            logger.debug(f"Downloaded image: {novel.title}] - Image {image.id}")
            return image

    def search_novel(
        self,
        user_id: str,
        query: str,
        domain: str,
        signal: Optional[Event] = None,
        custom: Optional[Crawler] = None,
    ) -> List[SearchResult]:
        # get crawler
        source = ctx.sources.get_source(domain)
        with self.prepare_crawler(user_id, source.url, signal, custom) as crawler:
            results = list(crawler.search(query))
            results.sort(key=lambda x: -SequenceMatcher(a=x.title, b=query).ratio())
            return list(results)

    # The default seed queries used to enumerate a source. The crawler base only
    # exposes ``search(query)`` (no universal "list every novel"), so discovery
    # runs the source's own search across these seeds and merges the results.
    DISCOVER_SEEDS: str = "abcdefghijklmnopqrstuvwxyz0123456789"

    # A seed search returns one page of the site's results, so on a big source
    # the seeds alone top out at a few dozen novels. Seeds that came back full
    # are widened with these characters ("a" -> "aa", "ab", ...) to dig past that
    # page — the fallback for sources that publish no usable sitemap.
    DISCOVER_EXPAND_CHARS: str = "abcdefghijklmnopqrstuvwxyz"

    # A seed looks truncated when its search returned at least this many results
    # and matched the biggest page the source handed back.
    DISCOVER_PAGE_HINT: int = 5

    # Skip the (slow) seed expansion when the sitemap already found this many.
    DISCOVER_EXPAND_THRESHOLD: int = 50

    # Bounds for the sitemap walk (see utils/sitemap.py).
    DISCOVER_MAX_SITEMAPS: int = 300
    DISCOVER_MAX_URLS: int = 50000

    def discover_search_results(
        self,
        user_id: str,
        domain: str,
        signal: Optional[Event] = None,
        seeds: Optional[str] = None,
        custom: Optional[Crawler] = None,
        on_progress: Optional[Callable[[int, int, int], None]] = None,
        time_budget: Optional[float] = None,
        delay: float = 0,
        use_sitemap: bool = True,
        expand_seeds: bool = True,
    ) -> List[SearchResult]:
        """Discover every novel a source exposes, in up to three passes.

        1. Run the source's own search across the seed queries and merge the
           results, de-duplicating by URL.
        2. Walk the site's sitemaps for every page whose URL has the same shape
           as the novels found in step 1. A search only ever returns one page of
           results, so this is what turns a few dozen novels into the source's
           actual catalogue.
        3. If the sitemap turned up (almost) nothing, widen the seeds that came
           back full ("a" -> "aa", "ab", ...) to page past the search cap.

        Stops early (returning what was found) if ``signal`` is set, so callers
        can abort cleanly. ``on_progress(done, total, found)`` is called as work
        completes; the total grows as later passes queue more work.
        ``time_budget`` (seconds) caps the whole discovery — useful for a
        throttled source that would otherwise grind for hours. ``delay``
        (seconds) paces the requests to avoid tripping a source's anti-bot.
        """
        source = ctx.sources.get_source(domain)
        seed_list: List[str] = list(seeds or self.DISCOVER_SEEDS)
        found: Dict[str, SearchResult] = {}
        start = monotonic()

        # Progress is driven by a moving total: the seeds are known up front, the
        # sitemap documents and expanded seeds are only known once queued.
        done_count = 0
        total_count = len(seed_list)

        def report(step: int = 1, new_work: int = 0, pending_found: int = 0) -> None:
            nonlocal done_count, total_count
            done_count += step
            total_count = max(total_count + new_work, done_count)
            if on_progress is not None:
                # pending_found covers URLs a pass has collected but not merged yet
                on_progress(done_count, total_count, len(found) + pending_found)

        def out_of_time() -> bool:
            return time_budget is not None and monotonic() - start > time_budget

        def stopped() -> bool:
            return (signal is not None and signal.is_set()) or out_of_time()

        def pause() -> bool:
            """Pace requests (polite mode). Returns True if the run was aborted."""
            if delay <= 0:
                return False
            if signal is not None:
                return signal.wait(delay)
            sleep(delay)
            return False

        def remember(item: SearchResult) -> None:
            key = str(item.url or "").rstrip("/")
            if key and key not in found:
                found[key] = item

        with self.prepare_crawler(user_id, source.url, signal, custom) as crawler:

            def run_seeds(queries: List[str]) -> Dict[str, int]:
                """Search each query and merge the hits; returns per-query counts."""
                counts: Dict[str, int] = {}
                for query in queries:
                    if signal is not None and signal.is_set():
                        break
                    if out_of_time():
                        logger.info(
                            f"Discovery time budget reached on {domain}; "
                            f"stopping with {len(found)} found"
                        )
                        break
                    hits = 0
                    try:
                        budget = 30.0
                        if time_budget is not None:
                            budget = min(budget, max(0.001, time_budget - (monotonic() - start)))
                        with request_budget(signal, seconds=budget):
                            for item in crawler.search(query):
                                hits += 1
                                remember(item)
                    except Exception as e:
                        logger.debug(f"Discover '{query}' on {domain} failed: {e}")
                    counts[query] = hits
                    report()
                    if pause():
                        break
                return counts

            seed_counts = run_seeds(seed_list)

            sitemap_added = 0
            if use_sitemap and not stopped():
                sitemap_added = self._mine_sitemap(
                    crawler=crawler,
                    domain=domain,
                    origin=source.url,
                    found=found,
                    remember=remember,
                    report=report,
                    stopped=stopped,
                    pause=pause,
                )

            # Only worth paging past the search cap by hand when the sitemap
            # didn't already hand us the catalogue — this pass is slow.
            if expand_seeds and sitemap_added < self.DISCOVER_EXPAND_THRESHOLD and not stopped():
                page_size = max(seed_counts.values(), default=0)
                if page_size >= self.DISCOVER_PAGE_HINT:
                    truncated = [q for q, hits in seed_counts.items() if hits >= page_size]
                    expanded = [q + c for q in truncated for c in self.DISCOVER_EXPAND_CHARS]
                    logger.info(
                        f"Search on {domain} caps at {page_size} results per query; "
                        f"widening {len(truncated)} seed(s) into {len(expanded)} searches"
                    )
                    report(step=0, new_work=len(expanded))
                    run_seeds(expanded)

        return list(found.values())

    def _mine_sitemap(
        self,
        crawler: Crawler,
        domain: str,
        origin: str,
        found: Dict[str, SearchResult],
        remember: Callable[[SearchResult], None],
        report: Callable[..., None],
        stopped: Callable[[], bool],
        pause: Callable[[], bool],
    ) -> int:
        """Add every novel page the source's sitemap lists. Returns how many are new.

        The URLs already in ``found`` are the template: only sitemap entries with
        the same URL shape (same parent path, same depth) are taken, which keeps
        chapter, genre and static pages out.
        """
        shapes = learn_shapes(found.keys())
        if not shapes:
            logger.info(f"No novel URL pattern learned on {domain}; skipping the sitemap")
            return 0

        def fetch(url: str) -> Optional[bytes]:
            if stopped():
                return None
            try:
                with request_budget(crawler.scraper.signal, seconds=30):
                    response = crawler.scraper.get(url)
                if int(getattr(response, "status_code", 200) or 200) >= 400:
                    return None
                data: bytes = response.content
            except Exception as e:
                logger.debug(f"Sitemap fetch failed on {url}: {e}")
                return None
            pause()
            return data

        def on_document(documents: int, known: int, urls: int) -> None:
            # fold the still-queued documents into the progress total, and show
            # the URLs mined so far even though they are merged only at the end
            report(step=0, new_work=max(0, known - documents), pending_found=urls)
            report(pending_found=urls)

        mirrors = crawler.base_url if isinstance(crawler.base_url, list) else [crawler.base_url]
        hosts: Set[str] = {extract_host(url) for url in [origin, *mirrors] if url}
        hosts.discard("")

        urls = collect_sitemap_urls(
            fetch,
            [origin],
            shapes,
            should_stop=stopped,
            on_progress=on_document,
            max_documents=self.DISCOVER_MAX_SITEMAPS,
            max_urls=self.DISCOVER_MAX_URLS,
            hosts=hosts,
        )

        before = len(found)
        for url in urls:
            remember(SearchResult(title=title_from_url(url), url=url))
        added = len(found) - before
        logger.info(f"Sitemap discovery on {domain} added {added} novel(s)")
        return added

    def discover_novels(
        self,
        user_id: str,
        domain: str,
        signal: Optional[Event] = None,
        seeds: Optional[str] = None,
        custom: Optional[Crawler] = None,
        on_progress: Optional[Callable[[int, int, int], None]] = None,
        time_budget: Optional[float] = None,
        delay: float = 0,
        use_sitemap: bool = True,
        expand_seeds: bool = True,
    ) -> List[str]:
        """Discover every novel URL a source exposes (see discover_search_results)."""
        results = self.discover_search_results(
            user_id,
            domain,
            signal,
            seeds,
            custom,
            on_progress,
            time_budget,
            delay,
            use_sitemap,
            expand_seeds,
        )
        return [item.url for item in results]
