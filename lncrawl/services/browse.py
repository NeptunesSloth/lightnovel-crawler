"""Browsing a site from inside the app, to pick what to download.

Choose a site, search it, open a series to see what it is and every chapter or
episode it has, then download all of it or only the ones ticked. Looking adds
nothing to the library; a series is added when something of it is asked for.
"""

from contextlib import contextmanager
import re
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
import sqlmodel as sq

from ..context import ctx
from ..core import Novel as CrawlerNovel
from ..core.request_budget import CrawlTimeoutError, request_budget
from ..dao import Chapter, Novel, User
from ..exceptions import AbortedException
from ..utils.text_tools import normalize

KINDS = ("anime", "movies", "manga", "novels")

# A search, a list or a series' details given up on after this long, saying why.
# The site's requests share its turns with any download from it, so a site
# that is downloading can make these wait: unbounded, the screen said
# "Searching…" for good.
LOOK_LIMIT = 60


@contextmanager
def _limited(what: str, domain: str) -> Iterator[None]:
    try:
        with request_budget(None, seconds=LOOK_LIMIT, label=what, wall=LOOK_LIMIT):
            yield
    except (CrawlTimeoutError, AbortedException) as error:
        raise ValueError(
            f"{domain} did not answer within {LOOK_LIMIT} seconds. It may be slow or down, or "
            "busy with your downloads from it (they share its turns): try again in a moment, "
            "or pause those downloads."
        ) from error


RESULTS_MOST = 60


def _kind(crawler: Any) -> str:
    if getattr(crawler, "has_video", False):
        # films and shows are their own shelf; a video source that says nothing is anime
        kind = str(getattr(crawler, "video_kind", "anime"))
        return kind if kind in KINDS else "anime"
    return "manga" if getattr(crawler, "has_manga", False) else "novels"


def sites() -> List[Dict[str, Any]]:
    """The sites that can be searched: anime, then films and shows, manga, novels."""
    found: List[Dict[str, Any]] = []
    seen = set()  # a site answering at several addresses is listed once
    for source in ctx.sources.list(can_search=True):
        try:
            crawler = ctx.sources.get_crawler(source.domain)
        except Exception:
            continue
        if crawler in seen:
            continue
        seen.add(crawler)
        found.append(
            {
                "domain": source.domain,
                "url": source.url,
                "kind": _kind(crawler),
                "ranks": bool(getattr(crawler, "can_rank", False)),
                "browses": bool(getattr(crawler, "can_browse", False)),
                "list": str(getattr(crawler, "browse_label", "popular")),
                "kinds": list(getattr(crawler, "browse_kinds", [])),
            }
        )
    found.sort(key=lambda site: (KINDS.index(site["kind"]), site["domain"]))
    return found


def _have(url: str) -> Optional[Dict[str, Any]]:
    """A series already in the library: its id, and which chapters are downloaded."""
    novel = ctx.novels.find_by_url(url)
    if novel is None:
        return None
    with ctx.db.session() as sess:
        done = sess.exec(
            sq.select(Chapter.serial).where(
                Chapter.novel_id == novel.id, sq.col(Chapter.is_done).is_(True)
            )
        ).all()
    return {"id": novel.id, "downloaded": sorted(done)}


def _name(title: str) -> str:
    """A title as compared between sites: its letters and numbers, in any script."""
    return re.sub(r"[\W_]+", "", normalize(title or ""))


def _shelf(novel: Novel) -> str:
    """Whether a title is to watch, a comic or to read: a comic is not its novel."""
    if novel.manga:
        return "manga"
    tags = {str(tag).lower() for tag in novel.tags or []}
    if tags & {"anime", "movie", "tv show"}:
        return "video"
    return "" if tags & {"music", "audiobook", "podcast"} else "novels"


def _owned(found: List[Dict[str, Any]], kind: str) -> List[Dict[str, Any]]:
    """``found`` with ``have`` on what the library has: from this site, or by name from another."""
    shelf = kind if kind in ("manga", "novels") else "video"
    by_url: Dict[str, Novel] = {}
    by_name: Dict[str, List[Novel]] = {}
    with ctx.db.session() as sess:
        for novel in sess.exec(sq.select(Novel)).all():
            by_url[novel.url] = novel
            if _shelf(novel) == shelf:
                others = (novel.extra or {}).get("alt_titles") or []
                for name in {_name(str(title)) for title in (novel.title, *others)} - {""}:
                    by_name.setdefault(name, []).append(novel)
        matched: List[List[Novel]] = []
        for item in found:
            same = by_url.get(item["url"])
            matched.append([same] if same else by_name.get(_name(item["title"]), []))
        ids = {novel.id for novels in matched for novel in novels}
        counts: Dict[str, Tuple[int, int]] = {}
        if ids:
            rows = sess.exec(
                sq.select(
                    Chapter.novel_id,
                    sq.func.count(),
                    sq.func.sum(sq.case((sq.col(Chapter.is_done).is_(True), 1), else_=0)),
                )
                .where(sq.col(Chapter.novel_id).in_(ids))
                .group_by(sq.col(Chapter.novel_id))
            ).all()
            counts = {novel_id: (int(done or 0), int(total)) for novel_id, total, done in rows}
    for item, novels in zip(found, matched):
        item["have"] = None
        if novels:
            # of several copies, the one with the most of it
            best = max(novels, key=lambda novel: counts.get(novel.id, (0, 0)))
            done, total = counts.get(best.id, (0, 0))
            elsewhere = "" if best.url == item["url"] else best.domain
            item["have"] = {"done": done, "total": total, "elsewhere": elsewhere}
    return found


def kind_of(crawler: Any, kind: str) -> str:
    """``kind`` as the site names it ("manhwa" -> "Manhwa"); refused if the site has no such list."""
    if not kind:
        return ""
    kinds = {str(name).lower(): str(name) for name in getattr(crawler, "browse_kinds", [])}
    if kind.lower() not in kinds:
        can = ", ".join(kinds.values())
        raise ValueError(
            f"This site's list cannot be narrowed to {kind}"
            + (f": choose from {can}" if can else "")
        )
    return kinds[kind.lower()]


def popular(user_id: str, site: str, page: int = 1, kind: str = "") -> List[Dict[str, Any]]:
    """A page of what is popular on the site, marked where it is in the library already."""
    domain = ctx.sources.get_domain(site if "://" in site else f"https://{site}/")
    source = ctx.sources.get_source(domain)
    with _limited("Reading the site's list", domain):
        with ctx.crawler.prepare_crawler(user_id, source.url) as crawler:
            if not getattr(crawler, "can_browse", False):
                raise ValueError(f"{domain} has no list of what is popular: search it by title")
            crawler.only_kind = kind_of(crawler, kind)
            items = crawler.browse(max(1, int(page)))
            shelf = _kind(crawler)
    found: List[Dict[str, Any]] = []
    for item in items:
        url = str(item.get("url") or "")
        if not url:
            continue
        found.append(
            {
                "title": str(item.get("title") or url),
                "url": url,
                "info": str(item.get("info") or ""),
                "cover": str(item.get("cover") or ""),
            }
        )
    return _owned(found, shelf)


def search(user_id: str, site: str, query: str) -> List[Dict[str, Any]]:
    query = (query or "").strip()
    if not query:
        raise ValueError("Type something to search for")
    domain = ctx.sources.get_domain(site if "://" in site else f"https://{site}/")
    with _limited("Searching the site", domain):
        results = ctx.crawler.search_novel(user_id=user_id, query=query, domain=domain)
    found: List[Dict[str, Any]] = []
    for result in list(results)[:RESULTS_MOST]:
        found.append(
            {
                "title": result.title,
                "url": result.url,
                "info": result.info or "",
                "cover": str(result.get("cover") or ""),
            }
        )
    return _owned(found, _kind(ctx.sources.get_crawler(domain)))


COVER_MOST = 4_000_000


def cover(user_id: str, site: str, url: str) -> bytes:
    """A cover picture, asked for the way the site's own pages ask for it.

    Shown straight from the site, a cover often does not load: its host wants
    to be asked from the site's pages.
    """
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("That is not a picture's address")
    home = site if "://" in site else f"https://{site}/"
    with ctx.crawler.prepare_crawler(user_id, home) as crawler:
        data = crawler._image_bytes(url)
    if not data or len(data) > COVER_MOST or not _is_picture(data):
        raise ValueError("No picture came")  # a page in its place showed as a broken picture
    return data


def _is_picture(data: bytes) -> bool:
    return (
        data[:3] == b"\xff\xd8\xff"
        or data[:8] == b"\x89PNG\r\n\x1a\n"
        or data[:6] in (b"GIF87a", b"GIF89a")
        or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
        or data[4:12] in (b"ftypavif", b"ftypavis")
    )


def get_many(user: User, urls: List[str]) -> Dict[str, Any]:
    """Download every chapter or episode of each of these series: the usual way to take them."""
    wanted = [url for url in dict.fromkeys(str(u).strip() for u in urls) if url.startswith("http")]
    if not wanted:
        raise ValueError("Select at least one series")
    jobs = ctx.jobs.bulk_download(user, wanted)  # one download per site, each series in full
    return {"series": len(wanted), "downloads": len(jobs)}


def look(user_id: str, url: str) -> Dict[str, Any]:
    """What a series is and everything it has, read from its site; nothing is added."""
    url = (url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("That is not a link (it starts with https://)")
    with _limited("Reading the series", urlsplit(url).netloc):
        with ctx.crawler.prepare_crawler(user_id, url) as crawler:
            model = CrawlerNovel(url=url)
            crawler.read_novel(model)
            kind = _kind(crawler)
    if not model.title:
        raise ValueError("The site shows no series at that link")
    synopsis = BeautifulSoup(model.synopsis or "", "html.parser").get_text(" ", strip=True)
    return {
        "url": url,
        "title": model.title,
        "kind": kind,
        "cover": model.cover_url or "",
        "synopsis": synopsis,
        "status": model.get("novel_status") or model.get("status") or "",
        "tags": list(model.tags or [])[:30],
        "chapters": [
            {"serial": index + 1, "title": chapter.title or f"Chapter {index + 1}"}
            for index, chapter in enumerate(model.chapters or [])
        ],
        "have": _have(url),
    }


def get(user: User, url: str, serials: Optional[List[int]] = None) -> Dict[str, Any]:
    """Add the series to the library and download all of it, or only these chapters."""
    if serials is None:
        ctx.jobs.bulk_download(user, [url])  # the engine made for whole series
        return {"queued": "all"}
    wanted = sorted({int(serial) for serial in serials})
    if not wanted:
        raise ValueError("Tick at least one to download")
    novel = ctx.crawler.fetch_novel(user.id, url)  # its details and its list
    with ctx.db.session() as sess:
        rows = sess.exec(
            sq.select(Chapter.id, Chapter.serial, Chapter.is_done).where(
                Chapter.novel_id == novel.id, sq.col(Chapter.serial).in_(wanted)
            )
        ).all()
    ids = [chapter_id for chapter_id, _, done in rows if not done]
    if len(ids) == 1:
        ctx.jobs.fetch_chapter(user, ids[0])
    elif ids:
        ctx.jobs.fetch_many_chapters(user, *ids)
    return {"queued": len(ids), "already": len(rows) - len(ids), "novel_id": novel.id}
