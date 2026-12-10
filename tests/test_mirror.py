"""The second copy: what changed is copied, the database comes too, unreadable files are told."""

import errno
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from lncrawl.services import mirror


class SecondCopyTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.library = Path(temp.name) / "library"
        self.copy = Path(temp.name) / "other drive" / "copy"
        (self.library / "novels" / "a").mkdir(parents=True)
        (self.library / "novels" / "a" / "1.txt").write_text("one")
        (self.library / "novels" / "a" / "2.txt").write_text("two")
        db = sqlite3.connect(str(self.library / "sqlite.db"))
        db.execute("create table novels (title text)")
        db.execute("insert into novels values ('A')")
        db.commit()
        self.addCleanup(db.close)
        fake = SimpleNamespace(
            config=SimpleNamespace(app=SimpleNamespace(app_dir=self.library)),
            books=SimpleNamespace(status=lambda: {"configured": False}),
        )
        stack = patch.object(mirror, "ctx", fake)
        stack.start()
        self.addCleanup(stack.stop)
        notify = patch.object(mirror, "desktop_notify")
        self.notify = notify.start()
        self.addCleanup(notify.stop)

    def run_copy(self) -> dict:
        mirror.choose(str(self.copy))
        with mirror._lock:
            mirror._state.update(running=True, files=0, bytes=0, error="")
        mirror._run(self.copy)
        return mirror.status()

    def test_the_library_and_its_database_are_copied(self) -> None:
        done = self.run_copy()
        self.assertEqual((self.copy / "novels" / "a" / "1.txt").read_text(), "one")
        rows = sqlite3.connect(str(self.copy / "sqlite.db")).execute("select title from novels")
        self.assertEqual(rows.fetchall(), [("A",)])
        self.assertFalse((self.copy / mirror.SETTINGS).exists())
        self.assertTrue(done["last"] and not done["running"] and not done["unreadable_count"])
        self.notify.assert_not_called()

    def test_what_is_gone_from_the_library_stays_in_the_copy(self) -> None:
        self.run_copy()
        (self.library / "novels" / "a" / "2.txt").unlink()
        self.run_copy()
        self.assertTrue((self.copy / "novels" / "a" / "2.txt").is_file())

    def test_a_file_that_cannot_be_read_is_told(self) -> None:
        copy2 = shutil.copy2

        def bad_sector(source, target, *args, **kwargs):
            if str(source).endswith("2.txt"):
                raise OSError(errno.EIO, "Input/output error")
            return copy2(source, target, *args, **kwargs)

        with patch("shutil.copy2", bad_sector):
            done = self.run_copy()
        self.assertEqual(done["unreadable_count"], 1)
        self.assertIn("2.txt", done["unreadable"][0])
        self.assertTrue((self.copy / "novels" / "a" / "1.txt").is_file())  # the rest is copied
        self.notify.assert_called_once()

    def split(self, plugged: bool) -> Path:
        drive = self.library.parent / "book drive"
        (drive / "novels" / "b").mkdir(parents=True)
        (drive / "novels" / "b" / "000001.zst").write_text("chapter")
        status = {"configured": True, "plugged": plugged, "folder": str(drive), "on_drive": ["b"]}
        mirror.ctx.books = SimpleNamespace(status=lambda: status)
        return drive

    def test_books_on_the_book_drive_are_in_the_copy(self) -> None:
        self.split(plugged=True)
        done = self.run_copy()
        self.assertEqual((self.copy / "novels" / "b" / "000001.zst").read_text(), "chapter")
        self.assertEqual(done["books_left_out"], 0)

    def test_books_left_out_with_the_book_drive_unplugged_are_told(self) -> None:
        self.split(plugged=False)
        done = self.run_copy()
        self.assertFalse((self.copy / "novels" / "b").exists())
        self.assertEqual(done["books_left_out"], 1)

    def test_the_copy_goes_outside_the_library(self) -> None:
        with self.assertRaises(ValueError):
            mirror.choose(str(self.library / "copy"))


if __name__ == "__main__":
    unittest.main()
