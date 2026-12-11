from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from sqlalchemy.engine import Engine
import sqlmodel as sq

from lncrawl.dao import Chapter, Novel, Volume
from lncrawl.services import library_merge


def _library(folder: Path) -> Engine:
    """An empty library made the way the app makes one (by its migrations)."""
    from alembic import command
    from alembic.config import Config

    engine = sq.create_engine(f"sqlite:///{(folder / 'sqlite.db').as_posix()}")
    config = Config()
    config.set_main_option(
        "script_location", (Path(library_merge.__file__).parent.parent / "migrations").as_posix()
    )
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    return engine


def _add(engine: Engine, folder: Path, novel_id: str, title: str, url: str) -> None:
    with sq.Session(engine) as session:
        session.add(Novel(id=novel_id, title=title, url=url, domain="e.com", chapter_count=1))
        session.add(Volume(id=f"{novel_id}-v", novel_id=novel_id, serial=1, title="Volume 1"))
        session.add(
            Chapter(
                id=f"{novel_id}-c",
                novel_id=novel_id,
                volume_id=f"{novel_id}-v",
                serial=1,
                title="One",
                url=f"{url}/1",
                is_done=True,
                extra={},
            )
        )
        session.commit()
    chapters = folder / "novels" / novel_id / "chapters"
    chapters.mkdir(parents=True)
    (chapters / "000001.zst").write_bytes(b"text")
    artifacts = folder / "novels" / novel_id / "artifacts"
    artifacts.mkdir()
    (artifacts / "book.epub").write_bytes(b"epub")


class TakeInTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mine_dir = Path(self.tmp.name) / "mine"
        self.their_dir = Path(self.tmp.name) / "theirs"
        self.mine_dir.mkdir()
        self.their_dir.mkdir()
        self.mine = _library(self.mine_dir)
        self.addCleanup(self.mine.dispose)
        theirs = _library(self.their_dir)
        _add(self.mine, self.mine_dir, "m1", "Ben 10", "https://e.com/ben10")
        _add(theirs, self.their_dir, "t1", "Ben 10", "https://other.com/ben-10")  # same name
        _add(theirs, self.their_dir, "t2", "Star Wars", "https://e.com/star-wars")  # new
        _add(theirs, self.their_dir, "t3", "Other", "https://e.com/ben10")  # same address
        theirs.dispose()
        fake = SimpleNamespace(
            db=SimpleNamespace(session=lambda: sq.Session(self.mine)),
            config=SimpleNamespace(app=SimpleNamespace(app_dir=str(self.mine_dir))),
        )
        patcher = mock.patch.object(library_merge, "ctx", fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_takes_in_only_what_is_new(self) -> None:
        library_merge.start(str(self.their_dir))
        for _ in range(200):
            if not library_merge.status()["running"]:
                break
            import time

            time.sleep(0.05)
        got = library_merge.status()
        self.assertEqual(got["error"], "")
        self.assertEqual((got["total"], got["already"], got["added"]), (1, 2, 1))
        with sq.Session(self.mine) as session:
            titles = sorted(n.title for n in session.exec(sq.select(Novel)).all())
            chapters = session.exec(sq.select(Chapter).where(Chapter.novel_id == "t2")).all()
        self.assertEqual(titles, ["Ben 10", "Star Wars"])
        self.assertEqual(len(chapters), 1)
        taken = self.mine_dir / "novels" / "t2"
        self.assertEqual((taken / "chapters" / "000001.zst").read_bytes(), b"text")
        self.assertFalse((taken / "artifacts").exists())
        self.assertFalse((self.mine_dir / library_merge.WORK).exists())
        self.assertTrue((self.their_dir / "novels" / "t2" / "artifacts" / "book.epub").exists())

    def test_refuses_this_library_and_a_folder_without_one(self) -> None:
        with self.assertRaises(ValueError):
            library_merge.start(str(self.mine_dir))
        with self.assertRaises(ValueError):
            library_merge.start(self.tmp.name)


if __name__ == "__main__":
    unittest.main()
