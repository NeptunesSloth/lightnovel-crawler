import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from PIL import Image
import sqlmodel as sq

from lncrawl.dao import Novel
from lncrawl.services import novel_fix


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (20, 30), "red").save(out, "PNG")
    return out.getvalue()


class NovelFixTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = sq.create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        sq.SQLModel.metadata.create_all(self.engine)
        with sq.Session(self.engine) as session:
            session.add(
                Novel(
                    id="n",
                    title="Ben 10 (2016)",
                    url="https://own/tv/ben-10",
                    domain="own",
                    tags=["Movie", "Action"],
                )
            )
            session.commit()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        root = Path(self.dir.name)

        def get(novel_id: str) -> Novel:
            with sq.Session(self.engine) as session:
                found = session.get(Novel, novel_id)
                assert found is not None
                return found

        def save(path: str, content: bytes) -> Path:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_bytes(content)
            return root / path

        fake = SimpleNamespace(
            db=SimpleNamespace(session=lambda: sq.Session(self.engine)),
            novels=SimpleNamespace(get=get),
            files=SimpleNamespace(save=save),
        )
        patcher = mock.patch.object(novel_fix, "ctx", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = root

    def test_name_year_and_kind_are_put_right(self) -> None:
        got = novel_fix.fix("n", title="  Ben 10   (2005) ", kind="tv")
        self.assertEqual(got.title, "Ben 10 (2005)")
        self.assertEqual(got.tags, ["TV Show", "Action"])
        self.assertEqual(got.extra["fixed"], {"title": "Ben 10 (2005)", "kind": "tv"})

    def test_a_refresh_from_the_site_keeps_what_was_put_right(self) -> None:
        novel = novel_fix.fix("n", title="Ben 10 (2005)", kind="tv")
        novel.title, novel.tags = "Ben 10 (2016)", ["Movie"]  # what the site says again
        novel_fix.keep_fixes(novel)
        self.assertEqual((novel.title, novel.tags), ("Ben 10 (2005)", ["TV Show"]))
        self.assertFalse(novel_fix.has_own_cover(novel))

    def test_a_picture_becomes_the_cover_as_jpeg(self) -> None:
        got = novel_fix.fix("n", picture=_png())
        self.assertTrue(novel_fix.has_own_cover(got))
        with Image.open(self.root / "novels" / "n" / "cover.jpg") as cover:
            self.assertEqual((cover.format, cover.size), ("JPEG", (20, 30)))

    def test_a_poster_is_looked_up_by_the_new_name(self) -> None:
        with mock.patch("lncrawl.services.posters.fetch", return_value=_png()) as fetch:
            novel_fix.fix("n", title="Ben 10 (2005)", kind="tv", find_poster=True)
        fetch.assert_called_once_with("Ben 10 (2005)", True, None)

    def test_a_refresh_during_the_look_up_is_kept(self) -> None:
        def fetch(*_: object) -> bytes:
            with sq.Session(self.engine) as session:
                novel = session.get(Novel, "n")
                assert novel is not None
                novel.chapter_count, novel.extra = 12, {"skipped": [3]}
                session.add(novel)
                session.commit()
            return _png()

        with mock.patch("lncrawl.services.posters.fetch", fetch):
            got = novel_fix.fix("n", find_poster=True)
        self.assertEqual(got.chapter_count, 12)
        self.assertEqual(got.extra, {"skipped": [3], "fixed": {"cover": True}})

    def test_a_comic_is_put_on_the_shelf_it_belongs_to(self) -> None:
        with sq.Session(self.engine) as session:
            session.add(
                Novel(
                    id="m",
                    title="Solo Leveling",
                    url="https://e.com/solo",
                    domain="e.com",
                    manga=True,
                    tags=["Manga", "Action", "Anime"],  # read in English: filed as manga
                )
            )
            session.commit()
        got = novel_fix.fix("m", kind="manhwa")
        self.assertEqual(got.tags, ["Manhwa", "Action", "Anime"])  # only a comic's kind gives way
        got.tags = ["Manga", "Action"]  # what its site says again
        novel_fix.keep_fixes(got)
        self.assertEqual(got.tags, ["Manhwa", "Action"])
        with self.assertRaises(ValueError):
            novel_fix.fix("m", kind="tv")  # a comic is no show
        with self.assertRaises(ValueError):
            novel_fix.fix("n", kind="manhua")  # nor a show a comic

    def test_a_book_is_told_from_a_web_novel(self) -> None:
        with sq.Session(self.engine) as session:
            session.add(Novel(id="b", title="Emma", url="https://e.com/emma", domain="e.com"))
            session.commit()
        self.assertEqual(novel_fix.fix("b", kind="book").tags, ["Book"])
        self.assertEqual(novel_fix.fix("b", kind="novel").tags, [])

    def test_wrong_input_is_refused(self) -> None:
        for kwargs in ({"title": "  "}, {"kind": "novel"}, {"picture": b"not a picture"}):
            with self.assertRaises(ValueError):
                novel_fix.fix("n", **kwargs)
        with mock.patch("lncrawl.services.posters.fetch", return_value=None):
            with self.assertRaises(ValueError):
                novel_fix.fix("n", find_poster=True)


if __name__ == "__main__":
    unittest.main()
