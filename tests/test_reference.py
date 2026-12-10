"""Reference books: a Kiwix .zim is listed, searched and read, sandboxed, and got from Kiwix."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from lncrawl.exceptions import ServerErrors
from lncrawl.server import reference as page
from lncrawl.services import reference

PAGES = {
    "home": (
        "Home",
        "<html><body><h1>Field manual</h1><a href='splints'>Splints</a></body></html>",
    ),
    "splints": (
        "Splints",
        "<html><body><p>How to splint a broken forearm in the field.</p></body></html>",
    ),
    "water": ("Water", "<html><body><p>Purifying water with tablets or boiling.</p></body></html>"),
}


def make_zim(file: Path) -> None:
    from libzim.writer import Creator, Hint, Item, StringProvider

    class Page(Item):
        def __init__(self, path: str, title: str, html: str) -> None:
            super().__init__()
            self.path, self.title, self.html = path, title, html

        def get_path(self) -> str:
            return self.path

        def get_title(self) -> str:
            return self.title

        def get_mimetype(self) -> str:
            return "text/html"

        def get_contentprovider(self) -> StringProvider:
            return StringProvider(self.html)

        def get_hints(self) -> dict:
            return {Hint.FRONT_ARTICLE: True}

    with Creator(str(file)).config_indexing(True, "eng") as creator:
        creator.set_mainpath("home")
        for path, (title, html) in PAGES.items():
            creator.add_item(Page(path, title, html))
        creator.add_redirection("first-aid", "First aid", "splints", {Hint.FRONT_ARTICLE: True})
        for key, value in (("Title", "Field Wiki"), ("Description", "A test"), ("Language", "eng")):
            creator.add_metadata(key, value)
        creator.add_metadata("Name", "field_wiki")
        creator.add_metadata("Creator", "tests")
        creator.add_metadata("Publisher", "tests")
        creator.add_metadata("Date", "2026-12-10")


@unittest.skipUnless(reference.available(), "libzim needs Python 3.11 or newer")
class ReferenceTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.library = Path(temp.name)
        (self.library / "reference").mkdir()
        make_zim(self.library / "reference" / "field_wiki.zim")
        fake = SimpleNamespace(config=SimpleNamespace(app=SimpleNamespace(app_dir=self.library)))
        for module in (reference, page):
            patcher = patch.object(module, "ctx", fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        fake.users = SimpleNamespace(verify_token=self.verify)
        reference._open.clear()

    @staticmethod
    def verify(token: str, scopes: list) -> SimpleNamespace:
        if token != "good":
            raise ServerErrors.unauthorized
        return SimpleNamespace(is_active=True)

    def client(self) -> TestClient:
        app = FastAPI()
        app.include_router(page.router)
        return TestClient(app)

    def test_a_book_is_listed_with_its_title_and_search(self) -> None:
        (book,) = reference.books()
        self.assertEqual(
            (book["id"], book["title"], book["main"]), ("field_wiki", "Field Wiki", "home")
        )
        self.assertTrue(book["search"])
        self.assertEqual(book["articles"], 4)  # the redirect is one too

    def test_full_text_search_finds_words_inside_articles(self) -> None:
        found = reference.search("forearm")
        self.assertEqual([(r["path"], r["title"]) for r in found], [("splints", "Splints")])
        self.assertEqual(reference.search("   "), [])

    def test_a_title_is_found_from_its_first_letters(self) -> None:
        self.assertEqual([r["path"] for r in reference.search("spl")], ["splints"])

    def test_a_redirect_gives_the_article_it_points_to(self) -> None:
        content, kind = reference.item("field_wiki", "first-aid")
        self.assertIn(b"broken forearm", content)
        self.assertEqual(kind, "text/html")
        with self.assertRaises(KeyError):
            reference.item("field_wiki", "nothing-here")
        with self.assertRaises(KeyError):
            reference.item("../reference/field_wiki", "home")

    def test_pages_are_served_sandboxed_and_need_a_token(self) -> None:
        client = self.client()
        got = client.get("/reference/read/good/field_wiki/splints")
        self.assertEqual(got.status_code, 200)
        self.assertIn("broken forearm", got.text)
        self.assertIn("sandbox", got.headers["content-security-policy"])
        self.assertNotIn("allow-same-origin", got.headers["content-security-policy"])
        self.assertEqual(client.get("/reference/read/bad/field_wiki/splints").status_code, 401)
        self.assertEqual(client.get("/reference/read/good/field_wiki/nope").status_code, 404)

    def test_the_front_page_is_opened_at_its_own_path(self) -> None:
        got = self.client().get("/reference/read/good/field_wiki/", follow_redirects=False)
        self.assertEqual(got.status_code, 307)
        self.assertTrue(got.headers["location"].endswith("/field_wiki/home"))

    def test_a_broken_file_is_left_out(self) -> None:
        (self.library / "reference" / "half_copied.zim").write_bytes(b"not a zim")
        self.assertEqual([b["id"] for b in reference.books()], ["field_wiki"])


ATOM = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>WikiMed</title><summary>Medical encyclopedia</summary><language>eng</language>
    <link rel="http://opds-spec.org/acquisition/open-access" type="application/x-zim"
      href="https://download.kiwix.org/zim/wikipedia/wikipedia_en_medicine_maxi_2026-01.zim.meta4"
      length="2000000000"/>
  </entry>
  <entry><title>No file</title></entry>
</feed>"""


class FakeResponse:
    def __init__(self, status: int, body: bytes) -> None:
        self.status_code, self.body = status, body
        self.headers = {"Content-Length": str(len(body))}

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def raise_for_status(self) -> None:
        pass

    def iter_content(self, size: int) -> list:
        return [self.body]


class GettingBooksTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.library = Path(temp.name)
        self.http = MagicMock()
        fake = SimpleNamespace(
            config=SimpleNamespace(app=SimpleNamespace(app_dir=self.library)), http=self.http
        )
        patcher = patch.object(reference, "ctx", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        reference._state.clear()

    def test_the_catalog_gives_each_book_its_direct_download(self) -> None:
        self.http.get.return_value = ATOM
        (book,) = reference.catalog("medicine", "eng")
        self.assertEqual(book["title"], "WikiMed")
        self.assertEqual(book["size"], 2000000000)
        self.assertTrue(book["url"].endswith("wikipedia_en_medicine_maxi_2026-01.zim"))
        self.assertIn("lang=eng", self.http.get.call_args[0][0])

    def test_only_kiwix_zim_files_are_downloaded(self) -> None:
        for url in ("http://x/a.zim", "https://x/a.exe", "https://x/..%2F.zim", "https://x/"):
            with self.assertRaises(ValueError):
                reference.fetch(url)

    def test_a_stopped_download_carries_on_where_it_was(self) -> None:
        folder = self.library / "reference"
        folder.mkdir()
        (folder / "book.zim.part").write_bytes(b"first half,")
        session = MagicMock()
        session.__enter__.return_value = session
        session.get.return_value = FakeResponse(206, b"second half")
        with patch.object(reference.requests, "Session", return_value=session):
            reference._state.update(running=True, name="book.zim", done=0, total=0, error="")
            reference._download("https://download.kiwix.org/zim/book.zim", "book.zim")
        self.assertEqual(session.get.call_args.kwargs["headers"], {"Range": "bytes=11-"})
        self.assertEqual((folder / "book.zim").read_bytes(), b"first half,second half")
        self.assertFalse((folder / "book.zim.part").exists())
        done = reference.status()
        self.assertEqual((done["running"], done["done"], done["total"]), (False, 22, 22))

    def test_a_server_that_will_not_carry_on_starts_again(self) -> None:
        folder = self.library / "reference"
        folder.mkdir()
        (folder / "book.zim.part").write_bytes(b"stale")
        session = MagicMock()
        session.__enter__.return_value = session
        session.get.return_value = FakeResponse(200, b"whole file")
        with patch.object(reference.requests, "Session", return_value=session):
            reference._download("https://download.kiwix.org/zim/book.zim", "book.zim")
        self.assertEqual((folder / "book.zim").read_bytes(), b"whole file")


if __name__ == "__main__":
    unittest.main()
