"""Swapping with a USB stick: titles go both ways, ratings travel, adult titles only when asked."""

import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import sqlmodel as sq
from test_library_merge import _add, _library

from lncrawl.dao import Chapter, Novel
from lncrawl.services import library_merge, swap


class SwapTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mine_dir = Path(tmp.name) / "mine"
        self.stick_root = Path(tmp.name) / "E"
        self.mine_dir.mkdir()
        self.stick_root.mkdir()
        self.mine = _library(self.mine_dir)
        self.addCleanup(self.mine.dispose)
        _add(self.mine, self.mine_dir, "m1", "Ben 10", "https://e.com/ben10")
        _add(self.mine, self.mine_dir, "m2", "Adult Story", "https://e.com/adult")
        with sq.Session(self.mine) as s:
            adult = s.get(Novel, "m2")
            assert adult is not None
            adult.tags = ["Hentai"]
            s.add(adult)
            s.commit()
        books = SimpleNamespace(
            unavailable=lambda novel_id: False,
            folders=lambda novel_id: [self.mine_dir / "novels" / novel_id],
        )
        fake = SimpleNamespace(
            db=SimpleNamespace(session=lambda: sq.Session(self.mine)),
            config=SimpleNamespace(app=SimpleNamespace(app_dir=str(self.mine_dir))),
            books=books,
        )
        for module in (library_merge, swap):
            patcher = mock.patch.object(module, "ctx", fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.liked = {"reader_state": {"rateitems": {"m1": {"v": 5, "ts": 1}}}}

    def run_swap(self, name: str = "Ramos", adult: bool = False) -> dict:
        swap.start(str(self.stick_root), name, adult, self.liked)
        for _ in range(200):
            if not swap.status()["running"]:
                break
            time.sleep(0.05)
        return swap.status()

    def stick(self) -> sq.Session:
        engine = sq.create_engine(
            f"sqlite:///{(self.stick_root / swap.FOLDER / 'sqlite.db').as_posix()}"
        )
        self.addCleanup(engine.dispose)
        return sq.Session(engine)

    def test_an_empty_stick_gets_my_titles_but_not_adult_ones(self) -> None:
        done = self.run_swap()
        self.assertEqual((done["dropped_off"], done["picked_up"], done["error"]), (1, 0, ""))
        with self.stick() as s:
            self.assertEqual([n.id for n in s.exec(sq.select(Novel)).all()], ["m1"])
            self.assertEqual(len(s.exec(sq.select(Chapter)).all()), 1)
        files = self.stick_root / swap.FOLDER / "novels" / "m1"
        self.assertTrue((files / "chapters" / "000001.zst").is_file())
        self.assertFalse((files / "artifacts").exists())  # e-books are made again
        notes = json.loads((self.stick_root / swap.FOLDER / swap.NOTES).read_text())
        self.assertEqual(notes["https://e.com/ben10"]["ratings"], {"Ramos": 5})

    def test_adult_titles_go_only_when_asked(self) -> None:
        self.assertEqual(self.run_swap(adult=True)["dropped_off"], 2)

    def test_the_next_laptop_takes_in_what_is_new_and_sees_who_liked_it(self) -> None:
        stick = self.stick_root / swap.FOLDER
        stick.mkdir()
        theirs = _library(stick)
        _add(theirs, stick, "t1", "Star Wars", "https://e.com/star-wars")
        _add(theirs, stick, "t2", "Ben 10", "https://other.com/ben-10")  # same title as mine
        theirs.dispose()
        (stick / swap.NOTES).write_text(
            json.dumps({"https://e.com/star-wars": {"title": "Star Wars", "ratings": {"Diaz": 4}}})
        )
        done = self.run_swap()
        self.assertEqual((done["picked_up"], done["dropped_off"]), (1, 0))  # Ben 10 it has
        with sq.Session(self.mine) as s:
            got = s.get(Novel, "t1")
            assert got is not None
            self.assertEqual(got.extra["passed_along"], {"Diaz": 4})
        self.assertTrue((self.mine_dir / "novels" / "t1" / "chapters" / "000001.zst").is_file())

    def test_a_full_stick_leaves_titles_out_and_says_so(self) -> None:
        full = SimpleNamespace(free=10)
        with mock.patch.object(swap.shutil, "disk_usage", return_value=full):
            done = self.run_swap()
        self.assertEqual((done["dropped_off"], done["no_room"]), (0, 1))

    def test_the_library_itself_is_refused_and_a_name_is_needed(self) -> None:
        with self.assertRaises(ValueError):
            swap.start(str(self.mine_dir), "Ramos", False, {})
        with self.assertRaises(ValueError):
            swap.start(str(self.stick_root), "  ", False, {})
        with self.assertRaises(ValueError):
            swap.start(str(self.stick_root / "nowhere"), "Ramos", False, {})


if __name__ == "__main__":
    unittest.main()
