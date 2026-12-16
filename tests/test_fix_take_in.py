"""Repros for lncrawl/services/library_merge.py (take in another library)."""

import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from sqlalchemy.engine import Engine
import sqlmodel as sq

from lncrawl.dao import Chapter, Novel, Volume
from lncrawl.services import library_merge


def _library(folder: Path) -> Engine:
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


def _add(engine: Engine, novel_id: str, title: str, url: str) -> None:
    with sq.Session(engine) as s:
        s.add(Novel(id=novel_id, title=title, url=url, domain="e.com", chapter_count=1))
        s.add(Volume(id=f"{novel_id}-v", novel_id=novel_id, serial=1, title="V1"))
        s.add(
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
        s.commit()


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.mine_dir, self.their_dir = root / "mine", root / "theirs"
        self.mine_dir.mkdir()
        self.their_dir.mkdir()
        self.mine = _library(self.mine_dir)
        self.addCleanup(self.mine.dispose)
        self.theirs = _library(self.their_dir)
        fake = SimpleNamespace(
            db=SimpleNamespace(session=lambda: sq.Session(self.mine)),
            config=SimpleNamespace(app=SimpleNamespace(app_dir=str(self.mine_dir))),
        )
        p = mock.patch.object(library_merge, "ctx", fake)
        p.start()
        self.addCleanup(p.stop)

    def run_take_in(self) -> dict:
        self.theirs.dispose()
        library_merge.start(str(self.their_dir))
        for _ in range(200):
            if not library_merge.status()["running"]:
                break
            time.sleep(0.05)
        return library_merge.status()


class NonLatinTitles(Base):
    def test_cjk_titles_are_not_all_the_same_title(self) -> None:
        _add(self.mine, "m1", "全职高手", "https://e.com/qzgs")
        _add(self.theirs, "t1", "斗破苍穹", "https://e.com/dpcq")
        _add(self.theirs, "t2", "盗墓笔记", "https://e.com/dmbj")
        got = self.run_take_in()
        # two different titles, neither here by id, address or name: both are new
        self.assertEqual((got["total"], got["already"], got["added"]), (2, 0, 2), got)


class SplitLibrary(Base):
    def test_titles_whose_books_are_on_their_book_drive(self) -> None:
        drive = Path(self.tmp.name) / "their-book-drive"
        _add(self.theirs, "t1", "Star Wars", "https://e.com/sw")
        (self.their_dir / "novels" / "t1").mkdir(parents=True)
        (self.their_dir / "novels" / "t1" / "cover.jpg").write_bytes(b"jpg")  # covers stay
        chapters = drive / "novels" / "t1" / "chapters"
        chapters.mkdir(parents=True)
        (chapters / "000001.zst").write_bytes(b"text")
        (self.their_dir / "book-drive.json").write_text(
            json.dumps({"folder": str(drive), "novels": ["t1"]}), encoding="utf-8"
        )
        got = self.run_take_in()
        with sq.Session(self.mine) as s:
            done = s.exec(
                sq.select(Chapter).where(Chapter.novel_id == "t1", Chapter.is_done == True)  # noqa: E712
            ).all()  # noqa: E712
        copied = (self.mine_dir / "novels" / "t1" / "chapters" / "000001.zst").exists()
        print(
            "status:", got, "| chapters marked done:", len(done), "| chapter file copied:", copied
        )
        # a chapter shown as downloaded must have its text here
        self.assertTrue(
            copied or not done, "title taken in as downloaded, but its chapters are not here"
        )


if __name__ == "__main__":
    unittest.main()
