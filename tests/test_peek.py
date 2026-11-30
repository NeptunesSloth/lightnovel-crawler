"""A look inside a novel before downloading it: the first chapter, nothing saved."""

from contextlib import contextmanager
import io
from types import SimpleNamespace
from typing import Any, Iterator
import unittest
from unittest.mock import patch

from PIL import Image

from lncrawl.core import Chapter, Novel
from lncrawl.services import peek


def picture() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (1800, 1200), "white").save(out, "PNG")
    return out.getvalue()


class Site:
    """A crawler as the look uses it."""

    def __init__(self, body: str, manga: bool = False, chapters: int = 3) -> None:
        self.body, self.manga, self.count = body, manga, chapters
        self.fetched: list = []

    def read_novel(self, novel: Novel) -> None:
        novel.title, novel.synopsis, novel.is_manga = "A Title", "What it is about.", self.manga
        novel.chapters = [
            Chapter(id=n, url=f"https://site.example/c/{n}", title=f"Chapter {n}")
            for n in range(1, self.count + 1)
        ]

    def download_chapter(self, chapter: Chapter) -> None:
        self.fetched.append(chapter.url)
        chapter.body = self.body

    def absolute_url(self, url: str, page: str = "") -> str:
        return url if url.startswith("http") else "https://site.example" + url

    def _image_bytes(self, url: str) -> bytes:
        return picture()


class PeekTests(unittest.TestCase):
    def look(self, site: Site, url: str = "https://site.example/n/1") -> Any:
        @contextmanager
        def prepare(user_id: str, novel_url: str) -> Iterator[Site]:
            yield site

        ctx = SimpleNamespace(
            crawler=SimpleNamespace(prepare_crawler=prepare),
            novels=SimpleNamespace(find_by_url=lambda url: None),
            logger=SimpleNamespace(info=lambda *a, **k: None),
        )
        with patch.object(peek, "ctx", ctx):
            return peek.look("user", url)

    def test_a_novel_shows_how_its_first_chapter_starts(self) -> None:
        site = Site("<p>" + "word " * 2000 + "</p>")
        seen = self.look(site)
        self.assertEqual(
            (seen["title"], seen["chapters"], seen["chapter"]), ("A Title", 3, "Chapter 1")
        )
        self.assertEqual(len(seen["text"]), peek.TEXT_SHOWN)
        self.assertTrue(seen["more"])
        self.assertEqual((seen["pages"], seen["in_library"]), ([], False))
        self.assertEqual(site.fetched, ["https://site.example/c/1"])  # the one chapter

    def test_a_manga_shows_its_first_pages_made_narrower(self) -> None:
        body = "".join(f'<p><img src="/p/{n}.png"></p>' for n in range(9))
        seen = self.look(Site(body, manga=True))
        self.assertEqual((len(seen["pages"]), seen["page_count"]), (peek.PAGES_SHOWN, 9))
        self.assertEqual(seen["text"], "")
        import base64

        shown = Image.open(io.BytesIO(base64.b64decode(seen["pages"][0].split(",")[1])))
        self.assertEqual(shown.width, peek.PAGE_WIDTH)

    def test_what_cannot_be_looked_at_says_so(self) -> None:
        with self.assertRaises(ValueError):
            self.look(Site("<p>text</p>"), url="not a link")
        with self.assertRaises(ValueError):
            self.look(Site("<p>text</p>", chapters=0))
        with self.assertRaises(ValueError):
            self.look(Site(""))


if __name__ == "__main__":
    unittest.main()


class BrowseTests(unittest.TestCase):
    def test_series_picked_are_each_downloaded_in_full_and_a_cover_must_be_a_picture(self) -> None:
        from lncrawl.services import browse

        asked: list = []

        @contextmanager
        def prepare(user_id: str, url: str) -> Iterator[Any]:
            yield SimpleNamespace(_image_bytes=lambda address: served[address])

        served = {
            "https://s.example/c.jpg": picture(),
            "https://s.example/page": b"<html>no</html>",
        }
        ctx = SimpleNamespace(
            jobs=SimpleNamespace(bulk_download=lambda user, urls: asked.append(urls) or ["job"]),
            crawler=SimpleNamespace(prepare_crawler=prepare),
        )
        with patch.object(browse, "ctx", ctx):
            done = browse.get_many(
                SimpleNamespace(id="u"),  # type: ignore[arg-type]
                [
                    "https://s.example/a",
                    " https://s.example/b ",
                    "https://s.example/a",
                    "not a link",
                ],
            )
            self.assertEqual(asked, [["https://s.example/a", "https://s.example/b"]])
            self.assertEqual(done, {"series": 2, "downloads": 1})
            with self.assertRaises(ValueError):
                browse.get_many(SimpleNamespace(id="u"), [])  # type: ignore[arg-type]
            self.assertEqual(browse.cover("u", "s.example", "https://s.example/c.jpg"), picture())
            with self.assertRaises(ValueError):  # a page in a picture's place
                browse.cover("u", "s.example", "https://s.example/page")


class BrowseLimitTests(unittest.TestCase):
    def test_a_search_that_waits_too_long_is_given_up_on_saying_why(self) -> None:
        from lncrawl.core.request_budget import current_budget
        from lncrawl.services import browse

        def slow(**kwargs: Any) -> list:
            budget = current_budget()
            assert budget is not None  # the search runs inside a time limit
            with budget.paused():  # waiting for the site's turn, as behind a download
                while not budget.is_set():
                    pass
            budget.remaining()  # raises: the limit is reached
            return []

        ctx = SimpleNamespace(
            sources=SimpleNamespace(get_domain=lambda url: "site.example"),
            crawler=SimpleNamespace(search_novel=slow),
        )
        with patch.object(browse, "ctx", ctx), patch.object(browse, "LOOK_LIMIT", 0.2):
            with self.assertRaises(ValueError) as raised:
                browse.search("u", "site.example", "black clover")
        self.assertIn("did not answer within", str(raised.exception))
