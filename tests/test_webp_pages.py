"""Manga pages stored as WebP: smaller, found by the same name, and never lost."""

import io
from pathlib import Path
import random
import tempfile
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import patch

from PIL import Image

from lncrawl.services import webp_pages


def page(width: int = 400, height: int = 600, fmt: str = "JPEG") -> bytes:
    rnd = random.Random(7)
    img = Image.new("RGB", (width, height), "white")
    for _ in range(60):  # blocks of flat tone, like a drawn page
        x, y = rnd.randrange(width), rnd.randrange(height)
        tone = rnd.randrange(256)
        img.paste((tone, tone, tone), (x, y, min(width, x + 80), min(height, y + 50)))
    out = io.BytesIO()
    img.save(out, fmt, quality=92)
    return out.getvalue()


class Converted(unittest.TestCase):
    def test_a_page_becomes_a_smaller_webp_of_the_same_size(self) -> None:
        data = page()
        made = webp_pages.to_webp(data)
        assert made is not None
        self.assertTrue(webp_pages.is_webp(made))
        self.assertLess(len(made), len(data) * webp_pages.WORTH_IT)
        self.assertEqual(Image.open(io.BytesIO(made)).size, (400, 600))

    def test_what_should_stay_as_it_is_does(self) -> None:
        self.assertIsNone(webp_pages.to_webp(webp_pages.to_webp(page()) or b""))  # already one
        self.assertIsNone(webp_pages.to_webp(page(20, webp_pages.MAX_SIDE + 1)))  # too long
        self.assertIsNone(webp_pages.to_webp(page()[:2000]))  # cut short: for a repair
        self.assertIsNone(webp_pages.to_webp(b"not a picture"))

    def test_an_e_book_gets_a_jpeg_back(self) -> None:
        data = page()
        self.assertIs(webp_pages.as_jpeg(data), data)
        back = webp_pages.as_jpeg(webp_pages.to_webp(data) or b"")
        self.assertEqual(Image.open(io.BytesIO(back)).format, "JPEG")


class Library(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manga = [
            ("site", "From A Site", "example.com"),
            ("file", "From A File", "imported.local"),
        ]
        for novel_id, _, _ in self.manga:
            folder = self.root / "novels" / novel_id / "images"
            folder.mkdir(parents=True)
            for name in ("a", "b"):
                (folder / f"{name}.jpg").write_bytes(page())
        self.app = SimpleNamespace(pages_as_webp=False)
        ctx = SimpleNamespace(
            files=SimpleNamespace(resolve=lambda name: self.root / name),
            config=SimpleNamespace(app=self.app),
        )
        for target, value in [("ctx", ctx), ("_manga", self.listed)]:
            patcher = patch.object(webp_pages, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        webp_pages._stop.clear()
        webp_pages._state.update(pages=0, converted=0, kept=0, failed=0, before=0, after=0)

    def listed(self, title: str = "") -> Any:
        return [row for row in self.manga if title.lower() in row[1].lower()]

    def kind(self, novel_id: str, name: str = "a") -> str:
        return webp_pages.media_type(self.root / "novels" / novel_id / "images" / f"{name}.jpg")

    def test_the_whole_library_leaves_manga_that_came_from_a_file(self) -> None:
        webp_pages._convert("", False)
        self.assertEqual((self.kind("site"), self.kind("site", "b")), ("image/webp",) * 2)
        self.assertEqual(self.kind("file"), "image/jpeg")
        self.assertTrue(self.app.pages_as_webp)  # and new pages from now on
        state = webp_pages.status()
        self.assertEqual((state["converted"], state["failed"]), (2, 0))
        self.assertLess(state["after"], state["before"])
        webp_pages._convert("", True)  # asked for: those too
        self.assertEqual(self.kind("file"), "image/webp")

    def test_one_manga_alone_and_a_second_run_passes_it_over(self) -> None:
        webp_pages._convert("file", False)  # named: converted wherever it came from
        self.assertEqual((self.kind("file"), self.kind("site")), ("image/webp", "image/jpeg"))
        self.assertFalse(self.app.pages_as_webp)
        with patch.object(webp_pages, "_convert_page", side_effect=AssertionError("looked again")):
            webp_pages._convert("file", False)
        new = self.root / "novels" / "file" / "images" / "c.jpg"
        new.write_bytes(page())  # a page added since: looked at again
        webp_pages._convert("file", False)
        self.assertEqual(webp_pages.media_type(new), "image/webp")

    def test_a_preview_changes_nothing(self) -> None:
        shown = webp_pages.preview("site")
        self.assertEqual((shown["id"], shown["pages"]), ("site", 2))
        self.assertTrue(all(p["after"] < p["before"] for p in shown["shown"]))
        self.assertEqual(self.kind("site"), "image/jpeg")
        with self.assertRaises(ValueError):
            webp_pages.preview("no such manga")


if __name__ == "__main__":
    unittest.main()
