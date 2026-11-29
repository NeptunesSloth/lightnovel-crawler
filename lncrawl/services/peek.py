"""A look inside a novel or manga before downloading it.

The first chapter is fetched from the site and shown: the opening of its text,
or its first few pages. Nothing is saved, and the library is not changed.
"""

import base64
from io import BytesIO
from typing import Any, Dict, List, Optional, Tuple

from bs4 import BeautifulSoup
import sqlmodel as sq

from ..context import ctx
from ..core import Chapter as CrawlerChapter, Novel as CrawlerNovel
from ..dao import Chapter

TEXT_SHOWN = 4000  # characters of a chapter's opening
PAGES_SHOWN = 4
PAGE_WIDTH = 900  # a page is shown no wider: a look, not the download


def _first_listed(url: str) -> Optional[Tuple[Dict[str, Any], Chapter, int]]:
    """A novel the library already has the chapter list of: (facts, first chapter, how many)."""
    novel = ctx.novels.find_by_url(url)
    if novel is None:
        return None
    with ctx.db.session() as sess:
        first = sess.exec(
            sq.select(Chapter).where(Chapter.novel_id == novel.id).order_by(sq.col(Chapter.serial))
        ).first()
        if first is None:
            return None
        count = len(sess.exec(sq.select(Chapter.id).where(Chapter.novel_id == novel.id)).all())
    facts = {
        "title": novel.title or "",
        "synopsis": novel.synopsis or "",
        "manga": bool(novel.manga),
    }
    return facts, first, count


def _small(data: bytes) -> str:
    """A page as a data address, made narrower to keep the answer light."""
    from PIL import Image

    try:
        with Image.open(BytesIO(data)) as img:
            img = img.convert("RGB")
            if img.width > PAGE_WIDTH:
                img = img.resize((PAGE_WIDTH, max(1, img.height * PAGE_WIDTH // img.width)))
            out = BytesIO()
            img.save(out, "JPEG", quality=80)
        data = out.getvalue()
    except Exception:
        pass  # shown as it came
    return f"data:image/jpeg;base64,{base64.b64encode(data).decode()}"


def look(user_id: str, url: str) -> Dict[str, Any]:
    url = (url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("That is not a link (it starts with https://)")
    known = _first_listed(url)
    with ctx.crawler.prepare_crawler(user_id, url) as crawler:
        if known is not None:
            facts, row, count = known
            chapter = CrawlerChapter(url=row.url, id=row.serial, title=row.title or "")
            chapter.update(row.extra or {})
        else:
            model = CrawlerNovel(url=url)
            crawler.read_novel(model)
            if not model.title or not model.chapters:
                raise ValueError("The site shows no novel with chapters at that link")
            facts = {
                "title": model.title,
                "synopsis": model.synopsis or "",
                "manga": bool(model.is_manga),
            }
            chapter, count = model.chapters[0], len(model.chapters)
        crawler.download_chapter(chapter)
        soup = BeautifulSoup(chapter.body or "", "html.parser")
        sources: List[str] = []
        for img in soup.select("img"):
            src = img.get("src") or img.get("data-src") or ""
            if src:
                sources.append(crawler.absolute_url(src, chapter.url))
        text = soup.get_text("\n", strip=True)
        pages: List[str] = []
        if sources and (facts["manga"] or len(text) < 200):
            for src in sources[:PAGES_SHOWN]:
                try:
                    pages.append(_small(crawler._image_bytes(src)))
                except Exception as error:
                    ctx.logger.info(f"A page could not be shown for a look inside: {error}")
    # a site's description often comes as HTML
    facts["synopsis"] = BeautifulSoup(facts["synopsis"], "html.parser").get_text(" ", strip=True)
    if not pages and not text:
        raise ValueError("The site gave an empty first chapter")
    return {
        **facts,
        "url": url,
        "chapters": count,
        "chapter": chapter.title or "",
        "text": "" if pages else text[:TEXT_SHOWN],
        "more": (not pages) and len(text) > TEXT_SHOWN,
        "pages": pages,
        "page_count": len(sources) if pages else 0,
        "in_library": known is not None,
    }
