"""Comics from this computer: issues grouped into series, in issue order, pages stored."""

import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Optional
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image
import sqlmodel as sq
import test_novel_repair

from lncrawl.dao import Chapter, ChapterImage, Novel
from lncrawl.services import importer, own_comics


def _page(colour: str) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 12), colour).save(out, "JPEG")
    return out.getvalue()


def _issue(file: Path, pages: int = 2, info: Optional[str] = None) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(file, "w") as zf:
        for n in range(1, pages + 1):
            zf.writestr(f"page{n:02}.jpg", _page("red" if n == 1 else "blue"))
        if info:
            zf.writestr("ComicInfo.xml", f"<ComicInfo>{info}</ComicInfo>")


class PlanTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_issues_by_series_in_number_order(self) -> None:
        comics = self.root / "Comics"
        _issue(comics / "Saga 010 (2013) (Digital).cbz")
        _issue(comics / "Saga 002 (2012) (Digital).cbz")
        _issue(comics / "Saga #1.cbz")
        # the ComicInfo inside says what the name does not
        _issue(
            comics / "misc" / "x.cbz",
            info="<Series>Watchmen</Series><Number>2</Number><Title>Absent Friends</Title>"
            "<Writer>Alan Moore</Writer>",
        )
        _issue(comics / "Bone" / "001.cbz")
        found = {s.title: s for s in own_comics.plans(comics)}
        self.assertEqual(sorted(found), ["Bone", "Saga", "Watchmen"])
        self.assertEqual([i.title for i in found["Saga"].issues], ["#1", "#2", "#10"])
        watchmen = found["Watchmen"]
        self.assertEqual(watchmen.writer, "Alan Moore")
        self.assertEqual([i.title for i in watchmen.issues], ["#2 Absent Friends"])

    def test_nothing_to_add(self) -> None:
        with self.assertRaises(ValueError):
            own_comics.plans(self.root)

    def test_a_cbr_that_is_a_zip_opens_as_one(self) -> None:
        file = self.root / "Hellboy 1.cbr"
        _issue(file)
        self.assertEqual(own_comics._as_zip(file, self.root), file)

    def test_an_archive_tar_opens_is_unpacked_into_a_zip(self) -> None:
        # Windows' tar reads RAR; this one is a tar file, which tar reads everywhere
        import tarfile

        file = self.root / "Hellboy 3.cbr"
        with tarfile.open(file, "w") as tf:
            for n in (2, 1):
                data = _page("red")
                member = tarfile.TarInfo(f"pages/{n:02}.jpg")
                member.size = len(data)
                tf.addfile(member, io.BytesIO(data))
        made = own_comics._as_zip(file, self.root / "scratch")
        book = importer.parse_cbz(made, file.name)
        assert book is not None
        self.assertEqual(sorted(book.images.values()), ["pages/01.jpg", "pages/02.jpg"])
        self.assertFalse((self.root / "scratch" / "pages").exists())

    def test_a_rar_with_no_tar_to_open_it_is_said_so(self) -> None:
        file = self.root / "Hellboy 2.cbr"
        file.write_bytes(b"Rar!\x1a\x07\x00 not really")
        with patch.object(own_comics.shutil, "which", return_value=None):
            with self.assertRaises(ValueError):
                own_comics._as_zip(file, self.root)


class AddTests(unittest.TestCase):
    def setUp(self) -> None:
        fixture = test_novel_repair.NovelRepairTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.ctx = fixture.ctx
        self.ctx.tags = SimpleNamespace(insert=lambda tags: None)
        fixture.stack.enter_context(patch.object(importer, "ctx", self.ctx))
        fixture.stack.enter_context(patch.object(own_comics, "ctx", self.ctx))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_a_series_is_one_comic_with_an_issue_per_chapter(self) -> None:
        _issue(self.root / "Saga 2.cbz", pages=3)
        _issue(self.root / "Saga 1.cbz")
        (self.root / "Saga 3.cbr").write_bytes(b"Rar! broken")  # counted, not fatal
        own_comics._run(self.root)
        state = own_comics.status()
        self.assertEqual((state["titles"], state["issues"], state["failed"]), (1, 2, 1))
        with self.ctx.db.session() as sess:
            novel = sess.exec(sq.select(Novel).where(Novel.title == "Saga")).one()
            chapters = sess.exec(
                sq.select(Chapter).where(Chapter.novel_id == novel.id).order_by(Chapter.serial)
            ).all()
            pages = sess.exec(
                sq.select(ChapterImage).where(ChapterImage.novel_id == novel.id)
            ).all()
        self.assertTrue(novel.manga)
        self.assertEqual(novel.tags, ["Comic"])
        self.assertEqual([(c.title, c.is_done) for c in chapters], [("#1", True), ("#2", True)])
        self.assertEqual(len(pages), 5)
        self.assertTrue(self.ctx.files.exists(novel.cover_file))
        body = self.ctx.files.load_text(chapters[1].content_file)
        self.assertEqual(body.count("<img"), 3)

        # added again: the same title and pages, nothing twice
        own_comics._run(self.root)
        with self.ctx.db.session() as sess:
            self.assertEqual(len(sess.exec(sq.select(Novel).where(Novel.title == "Saga")).all()), 1)
            count = len(sess.exec(sq.select(ChapterImage)).all())
        self.assertEqual(count, 5)

    def test_an_issue_added_later_goes_in_its_place(self) -> None:
        _issue(self.root / "Saga 1.cbz")
        _issue(self.root / "Saga 3.cbz", pages=3)
        _issue(self.root / "Saga Annual.cbz", 1, "<Series>Saga</Series><Title>Annual</Title>")
        own_comics._run(self.root)
        _issue(self.root / "Saga 2.cbz", pages=4)  # found later
        own_comics._run(self.root)
        with self.ctx.db.session() as sess:
            novel = sess.exec(sq.select(Novel).where(Novel.title == "Saga")).one()
            chapters = sess.exec(
                sq.select(Chapter).where(Chapter.novel_id == novel.id).order_by(Chapter.serial)
            ).all()
        self.assertEqual(
            [(c.serial, c.title) for c in chapters],
            [(1, "#1"), (2, "#2"), (3, "#3"), (own_comics.EXTRAS + 1, "Annual")],
        )
        pages = [self.ctx.files.load_text(c.content_file).count("<img") for c in chapters]
        self.assertEqual(pages, [2, 4, 3, 1])  # each issue's own pages

    def test_issues_of_the_same_name_keep_their_own_pages(self) -> None:
        _issue(self.root / "Bone" / "001.cbz")
        _issue(self.root / "Akira" / "001.cbz")
        own_comics._run(self.root)
        own_comics._run(self.root)  # again: nothing twice
        with self.ctx.db.session() as sess:
            pages = sess.exec(sq.select(ChapterImage.novel_id)).all()
            novels = sess.exec(sq.select(Novel).where(Novel.domain == own_comics.OWN_HOST)).all()
        self.assertEqual(sorted(pages.count(n.id) for n in novels), [2, 2])


if __name__ == "__main__":
    unittest.main()
