"""Published books: the two sites of them, and an e-book file from elsewhere."""

import importlib.util
from io import BytesIO
from pathlib import Path
from types import ModuleType
import unittest
from unittest.mock import Mock
import zipfile

from bs4 import BeautifulSoup

from lncrawl.services.importer import _paragraphs, parse_epub, parse_pdf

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

    def test_a_chapter_is_read_from_its_own_book(self) -> None:
        """One crawler reads many books, and chapters of a book it never read itself."""

        def page(address: str) -> BeautifulSoup:
            book = address.rsplit("/", 1)[0]
            text = "".join(
                f'<section id="{n}"><h2>CHAPTER {n}</h2><p>{book} {LONG}</p></section>'
                for n in "12"
            )
            return BeautifulSoup(f"<body>{text}</body>", "html.parser")

        for kind in (gutenberg.GutenbergCrawler, standardebooks.StandardEbooksCrawler):
            crawler = kind(origin=kind.base_url[0])
            crawler.get_soup = Mock(side_effect=page)
            for book in ("one", "two", "one"):
                address = f"https://books.example/{book}/text"
                for n in "12":
                    body = crawler.download_chapter_body({"url": f"{address}#{n}"})
                    self.assertIn(f"books.example/{book} ", body)
            self.assertEqual(crawler.get_soup.call_count, 3)  # once a book, not once a chapter
            self.assertIn("_book", dir(kind))  # else the whole book is saved with the novel

    def test_an_ebook_from_elsewhere_goes_on_the_books_shelf(self) -> None:
        theirs = parse_epub(epub("part0001.xhtml"))
        ours = parse_epub(epub("chapter_00001.xhtml"))
        assert theirs is not None and ours is not None
        self.assertEqual(theirs.tags, ["Book", "Fiction"])
        self.assertEqual(ours.tags, ["Fiction"])

    def test_a_pdf_with_text_is_read_by_its_list_of_contents(self) -> None:
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        writer = PdfWriter()
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        for number in range(4):
            page = writer.add_blank_page(width=612, height=792)
            text = DecodedStreamObject()
            line = f"Page {number + 1}. " + "It was a dark and stormy night. " * 3
            text.set_data(f"BT /F1 12 Tf 72 720 Td ({line}) Tj ET".encode())
            page[NameObject("/Contents")] = writer._add_object(text)
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
            )
        writer.add_metadata({"/Title": "Night", "/Author": "A. Writer"})
        blank = BytesIO()
        writer.write(blank)
        book = parse_pdf(blank.getvalue(), "night.pdf")  # no list: cut by pages
        assert book is not None
        self.assertEqual((book.title, book.authors, book.tags), ("Night", "A. Writer", ["Book"]))
        self.assertEqual([c.title for c in book.chapters], ["Pages 1–4"])

        # another book under the same title, one its program wrote: not the same book
        first = book.identifier
        writer.pages[0].merge_page(writer.pages[1])
        writer.add_metadata({"/Title": "Microsoft Word - doc1"})
        other = BytesIO()
        writer.write(other)
        book = parse_pdf(other.getvalue(), "Tax guide.pdf")
        assert book is not None
        self.assertEqual(book.title, "Tax guide")
        self.assertNotEqual(first.split()[-1], book.identifier.split()[-1])

        writer.add_outline_item("One", 1)
        writer.add_outline_item("Two", 3)
        listed = BytesIO()
        writer.write(listed)
        book = parse_pdf(listed.getvalue(), "night.pdf")
        assert book is not None
        self.assertEqual([c.title for c in book.chapters], ["Front matter", "One", "Two"])
        self.assertIn("Page 2.", book.chapters[1].body)
        self.assertIn("Page 3.", book.chapters[1].body)
        self.assertNotIn("Page 4.", book.chapters[1].body)

    def test_a_pdf_with_nothing_to_read_is_left_a_file(self) -> None:
        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)  # a scan: a picture, no text
        scanned = BytesIO()
        writer.write(scanned)
        self.assertIsNone(parse_pdf(scanned.getvalue(), "scan.pdf"))
        self.assertIsNone(parse_pdf(b"not a pdf", "broken.pdf"))

    def test_printed_lines_are_put_back_into_paragraphs(self) -> None:
        text = (
            "It was a dark and stormy night and the rain fell in tor-\n"
            "rents, except at occasional intervals when it was checked\n"
            "by a gust of wind.\n"
            "The second paragraph begins here and runs on for a while.\n"
            "\n"
            "A <third> one."
        )
        self.assertEqual(
            _paragraphs(text),
            "<p>It was a dark and stormy night and the rain fell in torrents, except at "
            "occasional intervals when it was checked by a gust of wind.</p>"
            "<p>The second paragraph begins here and runs on for a while.</p>"
            "<p>A &lt;third&gt; one.</p>",
        )


if __name__ == "__main__":
    unittest.main()
