from io import BytesIO
from types import SimpleNamespace
from typing import Dict, List, Union
import unittest
from unittest.mock import patch
import zipfile

import sqlmodel as sq
import test_novel_repair

from lncrawl.dao import Chapter, ChapterImage, Novel
from lncrawl.services import importer


def zipped(files: Dict[str, Union[str, bytes]]) -> bytes:
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return out.getvalue()


def epub(title: str, pages: Dict[str, str]) -> bytes:
    """A published book: its pages by file name, in reading order."""
    dc = 'xmlns:dc="http://purl.org/dc/elements/1.1/"'
    items = "".join(
        f'<item id="{name}" href="{name}" media-type="application/xhtml+xml"/>' for name in pages
    )
    spine = "".join(f'<itemref idref="{name}"/>' for name in pages)
    return zipped(
        {
            "META-INF/container.xml": '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:'
            'container"><rootfiles><rootfile full-path="c.opf"/></rootfiles></container>',
            "c.opf": f'<package xmlns="http://www.idpf.org/2007/opf" {dc}><metadata>'
            f"<dc:title>{title}</dc:title><dc:identifier>{title}-id</dc:identifier></metadata>"
            f"<manifest>{items}</manifest><spine>{spine}</spine></package>",
            **{name: f"<html><body>{body}</body></html>" for name, body in pages.items()},
        }
    )


class SameTitleImportTests(unittest.TestCase):
    """A manga file named like a library novel joins it only when it is that novel's own book."""

    def setUp(self) -> None:
        fixture = test_novel_repair.NovelRepairTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.ctx = fixture.ctx
        self.ctx.tags = SimpleNamespace(insert=lambda tags: None)
        fixture.stack.enter_context(patch.object(importer, "ctx", self.ctx))

    def test_a_book_of_the_novels_own_chapters_is_that_novel(self) -> None:
        found = importer._named_like("Test Novel.cbz", {1, 2, 3})  # the novel lists 1-4
        assert found is not None
        self.assertEqual(found.id, "novel")

    def test_the_same_title_from_elsewhere_stays_its_own_copy(self) -> None:
        # chapters the novel does not list: another site's copy, not this novel's book
        self.assertIsNone(importer._named_like("Test Novel.cbz", set(range(1, 60))))
        with self.ctx.db.session() as sess:
            self.assertIsNotNone(sess.get(Novel, "novel"))

    def add(self, files: Dict[str, bytes]) -> importer.ImportStats:
        return importer.import_archive(zipped(files), "books.zip")  # type: ignore[arg-type]

    def imported(self) -> List[Novel]:
        with self.ctx.db.session() as sess:
            found = sq.select(Novel).where(Novel.domain == importer.IMPORTED_HOST)
            return list(sess.exec(found.order_by(Novel.title)).all())

    def texts(self, novel: Novel) -> List[str]:
        with self.ctx.db.session() as sess:
            rows = sess.exec(
                sq.select(Chapter).where(Chapter.novel_id == novel.id).order_by(Chapter.serial)
            ).all()
        return [self.ctx.files.load_text(row.content_file) for row in rows]

    def test_comics_of_the_same_name_in_two_folders_are_two_comics(self) -> None:
        books = {
            f"{name}/Vol 1.cbz": zipped({"1.jpg": f"{name} 1", "2.jpg": f"{name} 2"})
            for name in ("Bone", "Akira")
        }
        self.add(books)
        self.add(books)  # again: the same two
        found = self.imported()
        self.assertEqual([novel.title for novel in found], ["Akira Vol 1", "Bone Vol 1"])
        with self.ctx.db.session() as sess:
            pages = sess.exec(sq.select(ChapterImage.novel_id)).all()
        self.assertEqual([pages.count(novel.id) for novel in found], [2, 2])
        # and so is one of that name in a ZIP of its own
        self.add({"Vol 1.cbz": zipped({"1.jpg": "Saga"})})
        self.add({"Vol 1.cbz": zipped({"1.jpg": "Maus"})})
        self.assertEqual(len(self.imported()), 4)

    def test_a_comic_added_when_only_its_name_told_it_is_still_that_one(self) -> None:
        file = zipped({"1.jpg": "page"})
        with patch.object(importer, "_filed_by_title", return_value=True):
            self.add({"Vol 1.cbz": file})  # as before: known by its name
        self.add({"Vol 1.cbz": file})
        self.assertEqual(len(self.imported()), 1)

    def test_a_published_book_keeps_every_chapter(self) -> None:
        link = '<h1>Introduction</h1><p>See <a href="https://publisher.com">us</a></p>'
        for title in ("Dracula", "Emma"):
            pages = {
                "introduction.xhtml": link,
                "chapter_1.xhtml": f"<h1>One</h1><p>{title} one</p>",
                "epilogue.xhtml": f"<h1>End</h1><p>{title} end</p>",
            }
            self.add({f"{title}.epub": epub(title, pages)})
        dracula, emma = self.imported()  # not one book, of the publisher's address
        for novel in (dracula, emma):
            texts = self.texts(novel)
            self.assertEqual(len(texts), 3)
            self.assertIn("See", texts[0])
            self.assertIn(f"{novel.title} end", texts[2])

    def test_a_cover_picked_by_hand_outlasts_adding_the_book_again(self) -> None:
        self.add({"Vol 1.cbz": zipped({"cover.jpg": "theirs", "1.jpg": "page"})})
        (novel,) = self.imported()
        self.ctx.files.save(novel.cover_file, b"mine")
        with self.ctx.db.session() as sess:
            novel.extra = {**novel.extra, "fixed": {"cover": True}}
            sess.merge(novel)
            sess.commit()
        self.add({"Vol 1.cbz": zipped({"cover.jpg": "theirs", "1.jpg": "page"})})
        self.assertEqual(self.ctx.files.resolve(novel.cover_file).read_bytes(), b"mine")


if __name__ == "__main__":
    unittest.main()
