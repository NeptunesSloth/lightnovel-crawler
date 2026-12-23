"""Published books: the two sites of them, and an e-book file from elsewhere."""

import importlib.util
from io import BytesIO
from pathlib import Path
from types import ModuleType
import unittest
import zipfile

from bs4 import BeautifulSoup

from lncrawl.services.importer import parse_epub

SOURCES = Path(__file__).resolve().parents[1] / "sources" / "en"


def source(path: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(Path(path).stem + "_source", SOURCES / path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gutenberg = source("g/gutenberg.py")
standardebooks = source("s/standardebooks.py")

LONG = "It was a dark and stormy night. " * 10
NOTICE = '<section class="pg-boilerplate">The Project Gutenberg eBook of Nothing</section>'


def epub(chapter_file: str) -> bytes:
    opf = (
        '<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<metadata><dc:title>Emma</dc:title><dc:subject>Fiction</dc:subject></metadata>"
        f'<manifest><item id="a" href="{chapter_file}" media-type="application/xhtml+xml"/></manifest>'
        '<spine><itemref idref="a"/></spine></package>'
    )
    container = (
        '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
        '<rootfile full-path="content.opf" media-type="application/oebps-package+xml"/>'
        "</rootfiles></container>"
    )
    output = BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("content.opf", opf)
        archive.writestr(chapter_file, f"<html><body><h1>One</h1><p>{LONG}</p></body></html>")
    return output.getvalue()


class BookTests(unittest.TestCase):
    def test_a_gutenberg_page_is_cut_where_it_marks_its_chapters(self) -> None:
        wrapped = "".join(
            f'<div class="chapter"><h2>CHAPTER {n}</h2><p>{LONG}</p></div>' for n in "12"
        )
        headed = "".join(f"<h2>CHAPTER {n}</h2><p>{LONG}</p>" for n in "12")
        front = '<h1>Nothing</h1><div class="chapter"><h2>Contents</h2><p>' + LONG + "</p></div>"
        for page in (wrapped, headed, front + wrapped):
            soup = BeautifulSoup(f"<body>{NOTICE}{page}{NOTICE}</body>", "html.parser")
            found = gutenberg.chapters_of(soup)
            self.assertEqual([title for title, _ in found], ["CHAPTER 1", "CHAPTER 2"])
            self.assertNotIn("Project Gutenberg", found[0][1] + found[1][1])

    def test_a_gutenberg_page_that_marks_none_is_one_chapter(self) -> None:
        soup = BeautifulSoup(f"<body><p>{LONG}</p><p>{LONG}</p></body>", "html.parser")
        self.assertEqual([title for title, _ in gutenberg.chapters_of(soup)], ["Part 1"])

    def test_a_standard_ebook_is_its_innermost_sections(self) -> None:
        soup = BeautifulSoup(
            '<section id="titlepage"><h1>Emma</h1></section>'
            '<section id="part-1"><h2>Part I</h2>'
            '<section id="chapter-1"><h3>I</h3><p>a</p></section>'
            '<section id="chapter-2"><h3>The Ball at the Crown</h3><p>b</p></section></section>'
            '<section id="endnotes"><h2>Endnotes</h2></section>'
            '<section id="colophon"><h2>Colophon</h2></section>',
            "html.parser",
        )
        found = standardebooks.sections_of(soup)
        self.assertEqual(
            [title for title, _ in found], ["Chapter 1", "The Ball at the Crown", "Endnotes"]
        )
        self.assertEqual(found[0][1]["id"], "chapter-1")

    def test_an_ebook_from_elsewhere_goes_on_the_books_shelf(self) -> None:
        theirs = parse_epub(epub("part0001.xhtml"))
        ours = parse_epub(epub("chapter_00001.xhtml"))
        assert theirs is not None and ours is not None
        self.assertEqual(theirs.tags, ["Book", "Fiction"])
        self.assertEqual(ours.tags, ["Fiction"])


if __name__ == "__main__":
    unittest.main()
