"""Moving the library to another drive from the app.

The rule the whole move is built on: the library is never split between two
places. The old folder is whole and in use until the new one has everything,
and afterwards a file is deleted from the old one only where the new one has it.
"""

import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from lncrawl import relocation
from lncrawl.relocation import (
    MARKER,
    STAMP,
    LibraryMissing,
    MoveStopped,
    begin_move,
    choose_target,
    cleanup_done,
    copy_done,
    copy_tree,
    read_marker,
    remove_old_copy,
    resolve,
    switch,
    write_marker,
)

ROOT = Path(__file__).resolve().parents[1]


def nothing(files: int, size: int) -> None:
    pass


def tree(root: Path) -> dict:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def library(folder: Path) -> None:
    """A small data folder: two chapters, an export, a database and settings."""
    for relative, content in {
        "novels/a/chapters/000001.zst": b"chapter one",
        "novels/a/chapters/000002.zst": b"chapter two, longer",
        "novels/a/cover.jpg": b"jpg",
        "exports/job.zip": b"zip",
        "config.json": b'{"database": {}}',
        "tmp/work/scratch": b"working file",
        "logs/app.log": b"log",
    }.items():
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    with sqlite3.connect(folder / "sqlite.db") as database:
        database.execute("create table novels (title text)")
        database.execute("insert into novels values ('Moved Novel')")


class CopyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.old = Path(self.temp.name) / "c" / "LNCrawl"
        self.new = Path(self.temp.name) / "ssd" / "LNCrawl"
        library(self.old)

    def copy(self, stop=None) -> list:
        copied = []
        real = relocation.shutil.copy2

        def counted(source, target, **kwargs):
            copied.append(Path(source).name)
            return real(source, target, **kwargs)

        with patch.object(relocation.shutil, "copy2", counted):
            copy_tree(self.old, self.new, (*relocation.LATE, *relocation.SKIPPED), nothing, stop)
        return copied

    def test_the_first_copy_leaves_what_the_running_app_holds_open(self) -> None:
        before = tree(self.old)
        self.copy()
        self.assertEqual(
            sorted(tree(self.new)),
            [
                "exports/job.zip",
                "novels/a/chapters/000001.zst",
                "novels/a/chapters/000002.zst",
                "novels/a/cover.jpg",
            ],
        )
        self.assertEqual(tree(self.old), before)  # nothing in the old folder is touched

    def test_a_copy_that_was_stopped_carries_on_where_it_was(self) -> None:
        self.assertEqual(len(self.copy()), 4)
        self.assertEqual(self.copy(), [])  # all there already: nothing is copied twice
        chapter = self.old / "novels/a/chapters/000002.zst"
        chapter.write_bytes(b"chapter two, downloaded again")
        self.assertEqual(self.copy(), ["000002.zst"])  # only the one that changed
        self.assertEqual(
            (self.new / "novels/a/chapters/000002.zst").read_bytes(),
            b"chapter two, downloaded again",
        )

    def test_a_copy_keeps_each_files_time(self) -> None:
        chapter = self.old / "novels/a/chapters/000001.zst"
        os.utime(chapter, (1_700_000_000, 1_700_000_000))
        self.copy()
        self.assertEqual((self.new / "novels/a/chapters/000001.zst").stat().st_mtime, 1_700_000_000)

    def test_asked_to_stop_it_stops_and_leaves_no_half_written_file(self) -> None:
        stop = Event()
        stop.set()
        with self.assertRaises(MoveStopped):
            self.copy(stop)
        self.assertEqual([p for p in self.new.rglob("*.moving")] if self.new.exists() else [], [])


class DriveTroubleTests(unittest.TestCase):
    """A long copy to an external drive: 790 GB stopped at 3 GB when the drive blinked."""

    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.old = Path(self.temp.name) / "c" / "LNCrawl"
        self.new = Path(self.temp.name) / "ssd" / "LNCrawl"
        library(self.old)
        self.skip = (*relocation.LATE, *relocation.SKIPPED)
        for name, value in (("RETRY_FIRST_WAIT", 0.0), ("RETRY_PATIENCE", 5.0)):
            patcher = patch.object(relocation, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def failing(self, times: int, error: OSError):
        """`shutil.copy2` that fails ``times`` times before it works again."""
        real = relocation.shutil.copy2
        calls = []

        def copy2(source, target, **kwargs):
            calls.append(Path(source).name)
            if len(calls) <= times:
                raise error
            return real(source, target, **kwargs)

        patcher = patch.object(relocation.shutil, "copy2", copy2)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def test_a_drive_that_drops_out_for_a_moment_is_waited_for(self) -> None:
        gone = OSError(19, "A device which does not exist was specified")
        self.failing(3, gone)
        heard = []
        copy_tree(self.old, self.new, self.skip, nothing, waiting=heard.append)
        self.assertEqual(len(tree(self.new)), 4)  # everything arrived all the same
        self.assertEqual(heard, [gone, gone, gone, None])  # said so, then said it was back

    def test_a_drive_that_stays_away_ends_the_copy_with_the_reason(self) -> None:
        gone = OSError(19, "A device which does not exist was specified")
        self.failing(10**6, gone)
        before = tree(self.old)
        with patch.object(relocation, "RETRY_PATIENCE", 0.05):
            with self.assertRaises(OSError) as caught:
                copy_tree(self.old, self.new, self.skip, nothing)
        self.assertIs(caught.exception, gone)
        self.assertEqual(tree(self.old), before)

    def test_a_full_drive_is_not_waited_for(self) -> None:
        import errno

        calls = self.failing(10**6, OSError(errno.ENOSPC, "No space left on device"))
        with self.assertRaises(OSError):
            copy_tree(self.old, self.new, self.skip, nothing)
        self.assertEqual(len(calls), 1)

    def test_asked_to_stop_while_waiting_for_the_drive_it_stops(self) -> None:
        stop = Event()
        self.failing(10**6, OSError(19, "A device which does not exist was specified"))
        with self.assertRaises(MoveStopped):
            copy_tree(self.old, self.new, self.skip, nothing, stop, waiting=lambda e: stop.set())

    def test_small_files_are_counted_at_the_room_they_take_on_the_new_drive(self) -> None:
        # exFAT on a big drive stores files in 128 KB blocks: 1.67 million page
        # images take about 100 GB more there than their sizes add up to.
        size = relocation.measure(self.old, self.skip, nothing, unit=128 * 1024)
        self.assertEqual(size.files, 4)
        self.assertEqual(size.bytes, len(b"chapter one") + len(b"chapter two, longer") + 3 + 3)
        self.assertEqual(size.on_disk, 4 * 128 * 1024)
        self.assertEqual(relocation.measure(self.old, self.skip, nothing).on_disk, size.bytes)
        self.assertGreaterEqual(relocation.allocation_unit(self.old), 512)


class SwitchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.old = Path(self.temp.name) / "c" / "LNCrawl"
        self.new = Path(self.temp.name) / "ssd" / "LNCrawl"
        library(self.old)

    def copied(self) -> None:
        begin_move(self.old, self.new)
        copy_tree(self.old, self.new, (*relocation.LATE, *relocation.SKIPPED), nothing)
        (self.new / STAMP).write_text("")
        copy_done(self.old)

    def test_until_the_copy_is_done_the_old_folder_is_the_library(self) -> None:
        self.assertEqual(resolve(self.old), self.old)
        begin_move(self.old, self.new)
        self.assertEqual(resolve(self.old), self.old)

    def test_the_next_start_finishes_the_move_and_uses_the_new_folder(self) -> None:
        self.copied()
        self.assertEqual(resolve(self.old), self.new)
        with sqlite3.connect(self.new / "sqlite.db") as database:
            self.assertEqual(
                database.execute("select title from novels").fetchall(), [("Moved Novel",)]
            )
        self.assertEqual((self.new / "config.json").read_bytes(), b'{"database": {}}')
        self.assertEqual((self.new / "logs/app.log").read_bytes(), b"log")
        self.assertEqual(
            read_marker(self.old),
            {"path": str(self.new), "state": "moved", "cleanup": True, "old": str(self.old)},
        )
        self.assertEqual(resolve(self.old), self.new)  # and every start after it

    def test_what_was_added_while_it_waited_for_a_restart_comes_too(self) -> None:
        self.copied()
        late = self.old / "novels" / "late" / "chapters" / "000001.zst"
        late.parent.mkdir(parents=True)
        late.write_bytes(b"added since")
        self.assertEqual(resolve(self.old), self.new)
        self.assertEqual((self.new / late.relative_to(self.old)).read_bytes(), b"added since")

    def test_the_database_is_copied_whole_while_something_still_writes_to_it(self) -> None:
        self.copied()
        writer = sqlite3.connect(self.old / "sqlite.db")
        self.addCleanup(writer.close)
        writer.execute("pragma journal_mode=wal")
        writer.execute("insert into novels values ('Written before the switch')")
        writer.commit()
        writer.execute("insert into novels values ('Still being written')")  # not committed
        switch(self.old, self.old, self.new)
        with sqlite3.connect(self.new / "sqlite.db") as database:
            titles = [row[0] for row in database.execute("select title from novels")]
        self.assertEqual(titles, ["Moved Novel", "Written before the switch"])

    def test_a_copy_that_went_missing_is_not_switched_to(self) -> None:
        self.copied()
        before = tree(self.old)
        (self.new / STAMP).unlink()  # the drive came back without it, or it was deleted
        with patch.object(sys, "stderr", MagicMock()):
            self.assertEqual(resolve(self.old), self.old)
        self.assertNotIn("moving_to", read_marker(self.old))
        before.pop(MARKER)
        after = tree(self.old)
        after.pop(MARKER)
        self.assertEqual(after, before)

    def locked(self, *names: str):
        """`shutil.copy2` refusing the named files, as Windows does for one a program holds open."""
        real = relocation.shutil.copy2
        tried = []

        def copy2(source, target, **kwargs):
            if Path(source).name in names:
                tried.append(Path(source).name)
                raise PermissionError(13, "The process cannot access the file", str(source))
            return real(source, target, **kwargs)

        patcher = patch.object(relocation.shutil, "copy2", copy2)
        patcher.start()
        self.addCleanup(patcher.stop)
        return tried

    def test_a_file_the_app_window_still_holds_does_not_undo_the_move(self) -> None:
        # The browser behind the app window can outlive the app, holding files of
        # its profile open. Hours of copying were thrown away over one of them.
        for relative in ("app-browser/Default/Cookies", "app-browser/Default/Preferences"):
            (self.old / relative).parent.mkdir(parents=True, exist_ok=True)
            (self.old / relative).write_bytes(b"profile")
        self.copied()
        tried = self.locked("Cookies", "app.log")
        began = time.monotonic()
        self.assertEqual(resolve(self.old), self.new)
        self.assertLess(time.monotonic() - began, 1.0)  # nothing is waited for at a start
        self.assertEqual(tried, ["Cookies", "app.log"])  # and each is tried once
        marker = read_marker(self.old)
        self.assertEqual(marker["state"], "moved")
        self.assertEqual(marker["path"], str(self.new))
        self.assertEqual(marker["left_behind"], 2)
        self.assertTrue((self.new / "app-browser/Default/Preferences").is_file())
        self.assertFalse((self.new / "app-browser/Default/Cookies").exists())
        self.assertFalse(list(self.new.rglob("*.moving")))
        with sqlite3.connect(self.new / "sqlite.db") as database:
            self.assertEqual(
                database.execute("select title from novels").fetchall(), [("Moved Novel",)]
            )

    def test_settings_that_cannot_be_copied_keep_the_library_where_it_is(self) -> None:
        self.copied()
        self.locked("config.json")
        with patch.object(sys, "stderr", MagicMock()):
            self.assertEqual(resolve(self.old), self.old)
        self.assertEqual(read_marker(self.old).get("state"), None)

    def test_a_move_that_could_not_be_finished_leaves_the_reason(self) -> None:
        # The desktop app has no console: printed, the reason was never seen, and
        # the card went back to "The library is in C:" as if nothing was asked.
        self.copied()
        (self.new / STAMP).unlink()
        with patch.object(sys, "stderr", MagicMock()):
            self.assertEqual(resolve(self.old), self.old)
        marker = read_marker(self.old)
        self.assertEqual(
            marker, {"failed": "the copy made there is gone", "failed_target": str(self.new)}
        )
        self.assertEqual(resolve(self.old), self.old)  # not tried again by itself

    def test_a_marker_that_cannot_be_written_does_not_stop_the_app_starting(self) -> None:
        self.copied()
        (self.new / STAMP).unlink()
        real = relocation.write_marker

        def full(base, **fields):
            if "moving_to" not in fields:  # the drive the app starts on has no room left
                raise OSError(28, "No space left on device")
            return real(base, **fields)

        with (
            patch.object(relocation, "write_marker", full),
            patch.object(sys, "stderr", MagicMock()),
        ):
            self.assertEqual(resolve(self.old), self.old)

    def test_a_library_in_use_is_never_moved_over(self) -> None:
        # After a reinstall the app starts empty. Moved "to" the drive the real
        # library is on, it would have put its empty database over that one.
        self.copied()
        self.assertEqual(resolve(self.old), self.new)
        fresh = Path(self.temp.name) / "reinstalled" / "LNCrawl"
        library(fresh)
        with self.assertRaisesRegex(ValueError, "already holds a library"):
            choose_target(fresh, self.new)
        with self.assertRaisesRegex(ValueError, "already holds a library"):
            choose_target(fresh, self.new.parent)  # nor into the folder above it

    def test_a_move_that_was_not_finished_can_be_tried_again(self) -> None:
        self.copied()
        self.locked("config.json")
        with patch.object(sys, "stderr", MagicMock()):
            self.assertEqual(resolve(self.old), self.old)
        self.assertTrue((self.new / "sqlite.db").is_file())  # the database had arrived
        self.assertEqual(choose_target(self.old, self.new), self.new)

    def test_the_start_that_finishes_a_move_says_what_it_is_doing(self) -> None:
        self.copied()
        said = []
        switch(self.old, self.old, self.new, said.append)
        self.assertEqual(said[0], f"Finishing the move from {self.old} to {self.new}")
        self.assertIn("Copying the database", said)
        self.assertIn("Copying logs", said)
        self.assertTrue(said[-1].startswith("Done: the library is now in"))

    def test_each_step_and_each_file_left_behind_is_written_down_in_the_new_folder(self) -> None:
        self.copied()
        self.locked("app.log")
        self.assertEqual(resolve(self.old), self.new)
        log = (self.new / relocation.MOVE_LOG).read_text()
        self.assertIn("Copying the database", log)
        self.assertIn("Left behind, in use or unreadable: logs/app.log", log)
        self.assertIn("The process cannot access the file", log)
        self.assertIn("1 file(s) left behind", log)

    def test_a_move_that_fails_at_the_start_is_written_down_too(self) -> None:
        self.copied()
        self.locked("config.json")
        with patch.object(sys, "stderr", MagicMock()):
            self.assertEqual(resolve(self.old), self.old)
        log = (self.new / relocation.MOVE_LOG).read_text()
        self.assertIn("The move was not finished", log)
        self.assertIn(f"Still using {self.old}", log)

    def test_the_desktop_app_shows_a_window_while_it_finishes(self) -> None:
        self.copied()
        shown = []

        class Window:
            def __init__(self, text: str) -> None:
                shown.append(text)

            def show(self, text: str) -> None:
                shown.append(text)

            def close(self) -> None:
                shown.append("closed")

        with (
            patch.object(relocation, "_desktop_app", return_value=True),
            patch.object(relocation, "_Notice", Window),
        ):
            self.assertEqual(resolve(self.old), self.new)
        self.assertIn("finishing the library move", shown[0])
        self.assertEqual(shown[-1], "closed")
        self.assertTrue(any("Done: the library is now in" in text for text in shown))

    def test_a_window_that_cannot_be_made_does_not_stop_the_move(self) -> None:
        self.copied()

        def broken(text: str):
            raise OSError("no window")

        with (
            patch.object(relocation, "_desktop_app", return_value=True),
            patch.object(relocation, "_Notice", broken),
        ):
            self.assertEqual(resolve(self.old), self.new)

    def test_a_locked_file_in_the_site_browsers_profile_does_not_stop_the_move(self) -> None:
        locked = self.old / "webdriver" / "Default" / "Cookies"
        locked.parent.mkdir(parents=True)
        locked.write_bytes(b"cookies")
        self.copied()
        self.assertFalse((self.new / "webdriver").exists())  # not copied with the rest
        self.locked("Cookies")
        self.assertEqual(resolve(self.old), self.new)
        self.assertEqual(read_marker(self.old)["left_behind"], 1)

    def test_a_library_moved_once_can_be_moved_again(self) -> None:
        self.copied()
        resolve(self.old)  # now in self.new
        remove_old_copy(self.old, self.new, nothing)
        cleanup_done(self.old)
        third = Path(self.temp.name) / "bigger" / "LNCrawl"
        begin_move(self.old, third)
        # stopped part way: the library is still where the first move put it
        self.assertEqual(resolve(self.old), self.new)
        copy_tree(self.new, third, (*relocation.LATE, *relocation.SKIPPED), nothing)
        (third / STAMP).write_text("")
        copy_done(self.old)
        self.assertEqual(resolve(self.old), third)
        self.assertEqual(read_marker(self.old)["old"], str(self.new))
        with sqlite3.connect(third / "sqlite.db") as database:
            self.assertEqual(database.execute("select count(*) from novels").fetchone(), (1,))

    def test_a_moved_library_whose_drive_is_gone_is_an_error_not_an_empty_library(self) -> None:
        write_marker(self.old, path=str(self.new), state="moved")
        with self.assertRaises(LibraryMissing) as caught:
            resolve(self.old)
        self.assertIn(str(self.new), str(caught.exception))

    def test_a_download_process_does_not_finish_a_move_under_its_app(self) -> None:
        self.copied()
        with patch.object(relocation.multiprocessing, "parent_process", return_value=object()):
            self.assertEqual(resolve(self.old), self.old)
        self.assertIs(read_marker(self.old)["copied"], True)  # left for the app itself


class DatabaseWhileInUseTests(unittest.TestCase):
    """The database copied while the app writes to it, made whole in a moment at the end."""

    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.source = root / "c" / "sqlite.db"
        self.target = root / "ssd" / "sqlite.db"
        self.source.parent.mkdir()
        self.target.parent.mkdir()
        self.app = sqlite3.connect(str(self.source))
        self.addCleanup(self.app.close)
        self.app.execute("pragma journal_mode=wal")
        self.app.execute("create table novels (title text, body blob)")
        with self.app:  # a few megabytes, so it is more than one block
            for number in range(40):
                self.app.execute(
                    "insert into novels values (?, ?)", (f"Novel {number}", os.urandom(100_000))
                )

    def rows(self, database: Path) -> list:
        with sqlite3.connect(str(database)) as connection:
            return connection.execute("select title, body from novels order by rowid").fetchall()

    def test_what_is_written_during_the_copy_is_in_the_finished_copy(self) -> None:
        digests = relocation.precopy_database(self.source, self.target)
        with self.app:  # the app goes on using it
            self.app.execute("insert into novels values ('Written meanwhile', x'00')")
            self.app.execute("update novels set title = 'Renamed' where title = 'Novel 3'")
            self.app.execute("delete from novels where title = 'Novel 7'")
        written = relocation.finish_database(self.source, self.target, digests)
        self.assertEqual(self.rows(self.target), self.rows(self.source))
        self.assertGreater(written, 0)
        self.assertLess(written, len(digests))  # only the blocks that changed
        self.assertFalse(self.target.with_name("sqlite.db.moving").exists())

    def test_an_unchanged_database_is_not_written_again(self) -> None:
        digests = relocation.precopy_database(self.source, self.target)
        self.assertEqual(relocation.finish_database(self.source, self.target, digests), 0)
        self.assertEqual(self.rows(self.target), self.rows(self.source))

    def test_a_database_that_shrank_is_cut_to_its_size(self) -> None:
        digests = relocation.precopy_database(self.source, self.target)
        with self.app:
            self.app.execute("delete from novels")
        self.app.execute("vacuum")
        relocation.finish_database(self.source, self.target, digests)
        self.assertEqual(self.target.stat().st_size, self.source.stat().st_size)
        self.assertEqual(self.rows(self.target), [])

    def test_it_is_not_finished_while_something_still_writes(self) -> None:
        digests = relocation.precopy_database(self.source, self.target)
        reader = sqlite3.connect(str(self.source))
        self.addCleanup(reader.close)
        reader.execute("begin")
        reader.execute("select count(*) from novels").fetchone()  # holds the journal
        with self.app:
            self.app.execute("insert into novels values ('Still in the journal', x'00')")
        with self.assertRaisesRegex(OSError, "still being written to"):
            relocation.finish_database(self.source, self.target, digests)
        self.assertFalse(self.target.exists())  # nothing half made is put in place


class RemoveOldCopyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.old = Path(self.temp.name) / "c" / "LNCrawl"
        self.new = Path(self.temp.name) / "ssd" / "LNCrawl"
        library(self.old)
        copy_tree(self.old, self.new, (*relocation.LATE, *relocation.SKIPPED), nothing)
        (self.new / STAMP).write_text("")
        switch(self.old, self.old, self.new)

    def test_the_old_copy_goes_and_the_marker_stays(self) -> None:
        freed, left = remove_old_copy(self.old, self.new, nothing)
        self.assertEqual(sorted(p.name for p in self.old.iterdir()), [MARKER])
        self.assertEqual(left, 0)
        self.assertGreater(freed, 0)
        self.assertEqual(resolve(self.old), self.new)

    def test_what_the_running_app_kept_writing_is_carried_over_at_the_restart(self) -> None:
        # The app goes on fetching source files and settings while the novels
        # are copied; a real run left 55 of them behind in the old folder.
        old, new = Path(self.temp.name) / "c2" / "LNCrawl", Path(self.temp.name) / "ssd2"
        library(old)
        begin_move(old, new)
        copy_tree(old, new, (*relocation.LATE, *relocation.SKIPPED), nothing)
        (new / STAMP).write_text("")
        copy_done(old)
        source = old / "sources/en/s/site.py"  # arrived after the copy
        source.parent.mkdir(parents=True)
        source.write_bytes(b"crawler")
        self.assertEqual(resolve(old), new)
        self.assertEqual((new / "sources/en/s/site.py").read_bytes(), b"crawler")
        self.assertEqual(remove_old_copy(old, new, nothing)[1], 0)
        self.assertEqual(sorted(p.name for p in old.iterdir()), [MARKER])

    def test_a_file_still_in_use_is_left_for_later_not_counted_as_missing(self) -> None:
        # On Windows a file something has open cannot be deleted.
        real = relocation._delete

        def delete(path: str) -> None:
            if path.endswith("000001.zst"):
                raise PermissionError(13, "The process cannot access the file", path)
            real(path)

        in_use: list = []
        with patch.object(relocation, "_delete", delete):
            _, left = remove_old_copy(self.old, self.new, nothing, in_use=in_use)
        self.assertEqual(left, 0)
        self.assertEqual(in_use, ["novels/a/chapters/000001.zst"])
        self.assertTrue((self.old / "novels/a/chapters/000001.zst").is_file())

    def test_a_file_the_new_folder_does_not_have_is_kept(self) -> None:
        late = self.old / "novels/b/chapters/000001.zst"  # downloaded after the copy
        late.parent.mkdir(parents=True)
        late.write_bytes(b"only here")
        (self.new / "novels/a/chapters/000002.zst").write_bytes(b"cut short")  # a bad copy
        _, left = remove_old_copy(self.old, self.new, nothing)
        self.assertEqual(left, 2)
        self.assertEqual(late.read_bytes(), b"only here")
        self.assertEqual(
            (self.old / "novels/a/chapters/000002.zst").read_bytes(), b"chapter two, longer"
        )
        self.assertFalse((self.old / "novels/a/chapters/000001.zst").exists())


class ChooseTargetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.current = self.root / "c" / "LNCrawl"
        self.current.mkdir(parents=True)

    def test_a_new_or_empty_folder_is_used_as_it_is(self) -> None:
        self.assertEqual(
            choose_target(self.current, self.root / "ssd" / "Books"), self.root / "ssd" / "Books"
        )
        (self.root / "empty").mkdir()
        self.assertEqual(choose_target(self.current, self.root / "empty"), self.root / "empty")

    def test_a_folder_with_other_things_in_it_gets_a_folder_of_its_own_inside(self) -> None:
        drive = self.root / "ssd"
        (drive / "Games").mkdir(parents=True)
        self.assertEqual(choose_target(self.current, drive), drive / "LNCrawl")

    def test_an_earlier_try_at_the_move_is_carried_on_from(self) -> None:
        earlier = self.root / "ssd" / "LNCrawl"
        (earlier / "novels").mkdir(parents=True)
        (earlier / STAMP).write_text("")
        self.assertEqual(choose_target(self.current, earlier), earlier)
        self.assertEqual(choose_target(self.current, earlier.parent), earlier)

    def test_places_that_cannot_be_used_are_refused_with_the_reason(self) -> None:
        (self.current / "novels").mkdir()
        taken = self.root / "ssd" / "LNCrawl"
        (taken / "photos").mkdir(parents=True)
        for folder, reason in (
            (Path("relative/folder"), "full path"),
            (self.current, "already in"),
            (self.current / "novels" / "inside", "already in"),
            (self.current.parent, "already in"),  # would land on the library itself
            (taken.parent, "other files"),
        ):
            with self.subTest(folder=folder):
                with self.assertRaises(ValueError) as caught:
                    choose_target(self.current, folder)
                self.assertIn(reason, str(caught.exception))


class ServiceTests(unittest.TestCase):
    """The part that runs in the app: pause downloads, copy, wait for the restart."""

    def setUp(self) -> None:
        from lncrawl.services import library_move

        self.module = library_move
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.old = Path(self.temp.name) / "c" / "LNCrawl"
        self.ssd = Path(self.temp.name) / "ssd"
        library(self.old)
        self.service = self.app(self.old)

    def app(self, folder: Path):
        """The service as the app running from ``folder`` has it."""
        self.scheduler = SimpleNamespace(running=True, stop=MagicMock(), start=MagicMock())
        ctx = SimpleNamespace(
            config=SimpleNamespace(app=SimpleNamespace(app_dir=folder, base_dir=self.old)),
            scheduler=self.scheduler,
        )
        patcher = patch.object(self.module, "ctx", ctx)
        patcher.start()
        self.addCleanup(patcher.stop)
        service = self.module.LibraryMoveService()
        service.live = False  # the move left for the restart; finished live in LiveMoveTests
        self.addCleanup(service.close)
        return service

    def wait(self, done, service=None) -> dict:
        service = service or self.service
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            status = service.status()
            if done(status):
                return status
            time.sleep(0.01)
        self.fail(f"still {service.status()}")

    def moved(self) -> Path:
        self.service.start(str(self.ssd))
        status = self.wait(lambda s: s["state"] in ("copied", "failed"))
        self.assertEqual(status["state"], "copied", status["error"])
        return Path(status["target"])

    def test_the_copy_runs_with_downloads_paused_and_waits_for_a_restart(self) -> None:
        before = tree(self.old)
        target = self.moved()
        self.assertEqual(target, self.ssd)
        status = self.service.status()
        self.assertEqual((status["files"], status["total_files"]), (4, 4))
        self.scheduler.stop.assert_called_once()
        self.scheduler.start.assert_not_called()  # paused until the restart
        self.assertEqual(status["folder"], str(self.old))  # still the library
        marker = read_marker(self.old)
        self.assertEqual((marker["moving_to"], marker["copied"]), (str(target), True))
        after = tree(self.old)
        after.pop(MARKER)
        self.assertEqual(after, before)
        self.assertEqual(resolve(self.old), target)  # the restart

    def test_cancelled_after_the_copy_the_library_stays_and_downloads_resume(self) -> None:
        self.moved()
        self.assertEqual(self.service.cancel()["state"], "idle")
        self.scheduler.start.assert_called_once()
        self.assertEqual(read_marker(self.old), {})
        self.assertEqual(resolve(self.old), self.old)

    def test_a_drive_without_room_is_refused_before_anything_is_copied(self) -> None:
        usage = SimpleNamespace(free=10 * 1024 * 1024)
        with (
            patch.object(self.module.shutil, "disk_usage", return_value=usage),
            self.assertLogs(self.module.logger, "ERROR"),
        ):
            self.service.start(str(self.ssd))
            status = self.wait(lambda s: s["state"] in ("copied", "failed"))
        self.assertEqual(status["state"], "failed")
        self.assertIn("free", status["error"])
        self.assertFalse((self.ssd / "novels").exists())
        self.scheduler.start.assert_called_once()  # downloads carry on where the library is
        self.assertEqual(resolve(self.old), self.old)

    def test_a_drive_with_big_blocks_needs_more_room_than_the_sizes_add_up_to(self) -> None:
        usage = SimpleNamespace(free=int(2.5 * 1024**3))  # plenty for four small files
        with (
            patch.object(self.module.shutil, "disk_usage", return_value=usage),
            patch.object(self.module, "allocation_unit", return_value=512 * 1024**2),
            self.assertLogs(self.module.logger, "ERROR"),
        ):
            self.service.start(str(self.ssd))
            status = self.wait(lambda s: s["state"] in ("copied", "failed"))
        self.assertEqual(status["state"], "failed")
        self.assertIn("blocks", status["error"])
        self.assertFalse((self.ssd / "novels").exists())

    def test_a_drive_that_stops_answering_is_waited_for_and_the_card_says_so(self) -> None:
        real = relocation.shutil.copy2
        seen = Event()
        calls = []

        def copy2(source, target, **kwargs):
            calls.append(source)
            if len(calls) == 1:
                raise OSError(19, "A device which does not exist was specified")
            seen.wait(10)  # the drive is back once the card has shown the wait
            return real(source, target, **kwargs)

        with (
            patch.object(relocation.shutil, "copy2", copy2),
            patch.object(relocation, "RETRY_FIRST_WAIT", 0.0),
            self.assertLogs(self.module.logger, "WARNING"),
        ):
            self.service.start(str(self.ssd))
            waiting = self.wait(lambda s: s["problem"] or s["state"] in ("copied", "failed"))
            self.assertEqual(waiting["state"], "copying")
            self.assertIn("device which does not exist", waiting["problem"])
            seen.set()
            status = self.wait(lambda s: s["state"] in ("copied", "failed"))
        self.assertEqual(status["state"], "copied", status["error"])
        self.assertIsNone(status["problem"])
        self.assertEqual((status["files"], status["total_files"]), (4, 4))

    def test_a_second_move_is_refused_while_one_waits_for_its_restart(self) -> None:
        self.moved()
        with self.assertRaises(ValueError):
            self.service.start(str(Path(self.temp.name) / "other"))

    def test_a_copy_the_last_run_did_not_finish_is_dropped_at_the_next_start(self) -> None:
        begin_move(self.old, self.ssd)  # the app was closed part way through
        self.assertEqual(resolve(self.old), self.old)
        self.app(self.old).on_startup()
        self.assertEqual(read_marker(self.old), {})

    def test_a_move_the_restart_could_not_finish_is_said_on_the_card(self) -> None:
        target = self.moved()
        (target / STAMP).unlink()
        with patch.object(sys, "stderr", MagicMock()):
            self.assertEqual(resolve(self.old), self.old)  # the restart
        service = self.app(self.old)
        service.on_startup()
        status = service.status()
        self.assertEqual(status["state"], "failed")
        self.assertEqual(status["target"], str(target))
        self.assertIn("the copy made there is gone", status["error"])
        self.assertEqual(read_marker(self.old), {})  # said once
        service.start(str(self.ssd))  # and the move can be started again
        self.wait(lambda s: s["state"] == "copied", service)

    def test_files_left_behind_at_the_switch_are_said_on_the_card(self) -> None:
        target = self.moved()
        real = relocation.shutil.copy2

        def copy2(source, copy, **kwargs):
            if Path(source).name == "app.log":
                raise PermissionError(13, "in use")
            return real(source, copy, **kwargs)

        with patch.object(relocation.shutil, "copy2", copy2):
            self.assertEqual(resolve(self.old), target)
        service = self.app(target)
        service.on_startup()
        status = self.wait(lambda s: (s["old_copy"] or {}).get("state") == "done", service)
        self.assertEqual(status["left_behind"], 1)

    def test_a_library_already_on_another_drive_is_used_from_the_next_start(self) -> None:
        # The laptop was wiped; the library is on the drive it was moved to.
        target = self.moved()
        self.assertEqual(resolve(self.old), target)
        fresh = Path(self.temp.name) / "reinstalled" / "LNCrawl"
        library(fresh)
        before = tree(target)
        self.old = fresh  # the folder the reinstalled app starts in
        service = self.app(fresh)
        status = service.use_existing(str(target))
        self.assertEqual(status["state"], "chosen")
        self.assertEqual(status["target"], str(target))
        self.assertEqual(resolve(fresh), target)  # the restart
        self.assertEqual(tree(target), before)  # nothing was copied over it
        self.assertTrue((fresh / "sqlite.db").is_file())  # and nothing removed
        self.scheduler.stop.assert_not_called()

    def test_choosing_a_library_can_be_undone_before_the_restart(self) -> None:
        target = self.moved()
        self.assertEqual(resolve(self.old), target)
        fresh = Path(self.temp.name) / "reinstalled" / "LNCrawl"
        library(fresh)
        self.old = fresh
        service = self.app(fresh)
        service.use_existing(str(target))
        self.assertEqual(service.cancel()["state"], "idle")
        self.assertEqual(resolve(fresh), fresh)

    def test_a_folder_without_a_library_is_refused_with_the_reason(self) -> None:
        empty = Path(self.temp.name) / "empty"
        empty.mkdir()
        with self.assertRaisesRegex(ValueError, "no library in it"):
            self.service.use_existing(str(empty))
        with self.assertRaisesRegex(ValueError, "cannot be found"):
            self.service.use_existing(str(Path(self.temp.name) / "nowhere"))
        with self.assertRaisesRegex(ValueError, "in use now"):
            self.service.use_existing(str(self.old))
        self.assertEqual(read_marker(self.old), {})

    def test_a_library_taken_up_where_it_was_found_is_marked_as_in_use(self) -> None:
        found = Path(self.temp.name) / "ssd" / "Novels"
        library(found)
        self.service.use_existing(str(found))
        self.assertEqual(resolve(self.old), found)
        self.app(found).on_startup()
        with self.assertRaisesRegex(ValueError, "already holds a library"):
            choose_target(self.old, found)

    def test_libraries_on_the_drives_are_found_without_typing_a_path(self) -> None:
        (self.ssd / "Movies").mkdir(parents=True)
        target = self.moved()  # into ssd/LNCrawl, beside the other things on that drive
        self.assertEqual(resolve(self.old), target)  # the restart: the database is there now
        elsewhere = Path(self.temp.name) / "usb"
        (elsewhere / "sqlite.db").parent.mkdir(parents=True)
        (elsewhere / "sqlite.db").write_bytes(b"some other program's")  # not a library
        with patch.object(self.module, "drive_roots", return_value=[self.ssd, elsewhere]):
            places = self.service.places()
        self.assertEqual([found["path"] for found in places["libraries"]], [str(target)])
        self.assertEqual(
            [drive["path"] for drive in places["drives"]], [str(self.ssd), str(elsewhere)]
        )
        self.assertGreater(places["drives"][0]["free"], 0)
        self.assertFalse(places["empty"])

    def test_a_library_with_no_novels_left_says_so(self) -> None:
        import shutil

        shutil.rmtree(self.old / "novels")
        with patch.object(self.module, "drive_roots", return_value=[]):
            self.assertTrue(self.service.places()["empty"])

    def test_a_drive_running_low_is_said_once_and_shown_until_there_is_room(self) -> None:
        gb = 1024**3
        usage = SimpleNamespace(free=3 * gb, total=500 * gb)
        with (
            patch.object(self.module.shutil, "disk_usage", lambda folder: usage),
            patch.object(self.module, "desktop_notify") as notify,
        ):
            self.assertTrue(self.service.check_space())
            self.assertTrue(self.service.check_space())  # still low: not said again
            self.assertEqual(notify.call_count, 1)
            self.assertIn("3.0 GB", notify.call_args[0][1])
            self.assertTrue(self.service.status()["low"])
            usage.free = 200 * gb  # the library was moved, or space was freed
            self.assertFalse(self.service.check_space())
            self.assertFalse(self.service.status()["low"])
            usage.free = 1 * gb
            self.assertTrue(self.service.check_space())  # low again: said again
            self.assertEqual(notify.call_count, 2)

    def test_a_file_still_in_use_is_removed_at_the_next_start(self) -> None:
        target = self.moved()
        self.assertEqual(resolve(self.old), target)  # the restart
        real = relocation._delete

        def delete(path: str) -> None:
            if path.endswith("cover.jpg"):
                raise PermissionError(13, "The process cannot access the file", path)
            real(path)

        restarted = self.app(target)
        with patch.object(relocation, "_delete", delete):
            restarted.on_startup()
            status = self.wait(lambda s: (s["old_copy"] or {}).get("state") == "done", restarted)
        self.assertEqual(status["old_copy"]["in_use"], 1)
        self.assertEqual(status["old_copy"]["left"], 0)
        self.assertTrue(read_marker(self.old)["cleanup"])  # to be tried again
        self.assertIn(
            "Still in use, removed at the next start", (target / relocation.MOVE_LOG).read_text()
        )

        again = self.app(target)  # the start after, with nothing holding it now
        again.on_startup()
        status = self.wait(lambda s: (s["old_copy"] or {}).get("state") == "done", again)
        self.assertEqual(status["old_copy"]["in_use"], 0)
        self.assertEqual(sorted(p.name for p in self.old.iterdir()), [MARKER])
        self.assertEqual(read_marker(self.old), {"path": str(target), "state": "moved"})

    def test_an_idle_browser_is_closed_before_the_copy_reads_its_profile(self) -> None:
        crawler = SimpleNamespace(close=MagicMock())
        self.module.ctx.crawler = crawler  # the app has crawlers in its pool
        self.moved()
        crawler.close.assert_called_once()

    def test_after_the_restart_the_old_copy_is_removed(self) -> None:
        target = self.moved()
        self.assertEqual(resolve(self.old), target)  # the restart
        (target / "logs" / "app.log").write_bytes(b"log, and what the new run added")
        restarted = self.app(target)
        restarted.on_startup()
        status = self.wait(
            lambda s: (s["old_copy"] or {}).get("state") in ("done", "failed"), restarted
        )
        self.assertEqual(status["old_copy"]["state"], "done", status["old_copy"])
        self.assertEqual(status["old_copy"]["left"], 0)
        self.assertGreater(status["old_copy"]["freed"], 0)
        self.assertEqual(sorted(p.name for p in self.old.iterdir()), [MARKER])
        self.assertEqual(read_marker(self.old), {"path": str(target), "state": "moved"})
        self.assertEqual(
            (target / "novels/a/chapters/000002.zst").read_bytes(), b"chapter two, longer"
        )


FIRST_RUN = """
from lncrawl.context import ctx
ctx.setup(sync_remote_index=False)
from lncrawl.dao import Novel
with ctx.db.session() as session:
    session.add(Novel(id="moved", url="https://example.com/moved", domain="example.com",
                      title="Moved Novel"))
    session.commit()
ctx.files.save_text("novels/moved/chapters/000001.zst", "<p>The story so far.</p>")
ctx.config.crawler.disk_size_limit = 0  # any setting saved writes config.json
ctx.destroy()
"""

MOVE = """
import sys, time
from lncrawl.context import ctx
ctx.setup(sync_remote_index=False)
ctx.library_move.start(sys.argv[1])
while ctx.library_move.status()["state"] not in ("copied", "failed"):
    time.sleep(0.05)
status = ctx.library_move.status()
print("STATE", status["state"], status["error"])
print("TARGET", status["target"])
ctx.destroy()
"""

LIVE_MOVE = """
import sys, time, sqlite3
from pathlib import Path
from lncrawl.context import ctx
ctx.setup(sync_remote_index=False)
from lncrawl.dao import Novel
early = ctx.db.session()  # made before the move, used after it
ctx.library_move.start(sys.argv[1])
seen = set()
while True:
    status = ctx.library_move.status()
    seen.add(status["state"])
    done = (status["old_copy"] or {}).get("state") in ("done", "failed")
    if status["state"] in ("copied", "failed") or (status["state"] == "idle" and done):
        break
    time.sleep(0.005)
print("STATES", sorted(seen))
print("STATE", status["state"], status["error"])
print("FOLDER", ctx.config.app.app_dir)
print("DATABASE", ctx.config.db.url)
print("CONFIG", ctx.config.config_file)
print("OLD", (status["old_copy"] or {}).get("state"))
early.add(Novel(id="after", url="https://example.com/after", domain="example.com",
                title="Written After"))
early.commit()
early.close()
with ctx.db.session() as session:
    print("NOVEL", session.get(Novel, "moved").title)
ctx.files.save_text("novels/after/chapters/000001.zst", "<p>New.</p>")
print("FILE", ctx.files.resolve("novels/after/chapters/000001.zst"))
database = sqlite3.connect(str(ctx.config.app.app_dir / "sqlite.db"))
print("IN NEW", sorted(row[0] for row in database.execute(f"select id from {Novel.__tablename__}")))
database.close()
ctx.destroy()
"""

BUSY_MOVE = """
import sys, time
from lncrawl.context import ctx
import lncrawl.services.library_move as library_move
library_move.GATE_TIMEOUT = 1.0
ctx.setup(sync_remote_index=False)
from lncrawl.dao import Novel
busy = ctx.db.session()
busy.add(Novel(id="busy", url="https://example.com/busy", domain="example.com",
               title="Written While Busy"))
busy.flush()  # holds the database, uncommitted, for the whole move
ctx.library_move.start(sys.argv[1])
while ctx.library_move.status()["state"] not in ("copied", "failed", "idle"):
    time.sleep(0.02)
status = ctx.library_move.status()
busy.commit()
busy.close()
print("STATE", status["state"], status["error"])
print("FOLDER", ctx.config.app.app_dir)
with ctx.db.session() as session:
    print("WRITTEN", "while busy" if session.get(Novel, "busy") else "lost")
ctx.destroy()
"""

AFTER_RESTART = """
import time
from lncrawl.context import ctx
ctx.setup(sync_remote_index=False)
from lncrawl.dao import Novel
with ctx.db.session() as session:
    novel = session.get(Novel, "moved")
print("FOLDER", ctx.config.app.app_dir)
print("NOVEL", novel.title if novel else None)
print("CHAPTER", ctx.files.load_text("novels/moved/chapters/000001.zst"))
print("DATABASE", ctx.config.db.url)
with ctx.db.session() as session:
    busy = session.get(Novel, "busy")
    print("BUSY", busy.title if busy else None)
ctx.library_move.on_startup()
while (ctx.library_move.status()["old_copy"] or {}).get("state") not in ("done", "failed"):
    time.sleep(0.05)
print("OLD", ctx.library_move.status()["old_copy"]["state"])
ctx.destroy()
"""


def run_app(code: str, data: Path, *args: str) -> str:
    env = dict(os.environ, LNCRAWL_DATA_PATH=str(data))
    env.pop("DATABASE_URL", None)
    result = subprocess.run(
        [sys.executable, "-c", code, *args],
        env=env,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"exit {result.returncode}: " + (result.stdout + result.stderr)[-4000:]
        )
    return result.stdout


class RealAppTests(unittest.TestCase):
    def test_a_library_moved_from_the_app_is_used_from_the_new_drive_at_once(self) -> None:
        with TemporaryDirectory() as temp:
            old, drive = Path(temp) / "c" / "LNCrawl", Path(temp) / "ssd"
            (drive / "Games").mkdir(parents=True)  # a drive with other things on it
            run_app(FIRST_RUN, old)
            window = old / "app-browser" / "Default" / "Preferences"
            window.parent.mkdir(parents=True)
            window.write_text("as the window left it")

            output = run_app(LIVE_MOVE, old, str(drive))
            target = drive / "LNCrawl"
            self.assertIn("STATE idle None", output)
            # each step, as written down; too quick to be sure of seeing them polled
            steps = (target / relocation.MOVE_LOG).read_text()
            for step in ("Copying the database", "Switching over", "The database is copied"):
                self.assertIn(step, steps)
            self.assertIn(f"FOLDER {target}", output)
            self.assertIn(f"DATABASE sqlite:///{target.resolve().as_posix()}/sqlite.db", output)
            self.assertIn(f"CONFIG {target / 'config.json'}", output)
            self.assertIn("OLD done", output)
            # a session made before the move writes to the new database after it
            self.assertIn("IN NEW ['after', 'moved']", output)
            self.assertIn("NOVEL Moved Novel", output)
            self.assertIn(f"FILE {target / 'novels/after/chapters/000001.zst'}", output)
            # the old copy is gone but for what the app window may still be using
            self.assertEqual(sorted(p.name for p in old.iterdir()), ["app-browser", MARKER])
            self.assertEqual(read_marker(old)["refresh"], ["app-browser"])
            self.assertIn("Switched: the app runs from", (target / relocation.MOVE_LOG).read_text())

            window.write_text("what the window wrote after the move")
            output = run_app(AFTER_RESTART, old)  # started the same way as ever
            self.assertIn(f"FOLDER {target}", output)
            self.assertIn("NOVEL Moved Novel", output)
            self.assertIn("OLD done", output)
            self.assertEqual(
                (target / "app-browser" / "Default" / "Preferences").read_text(),
                "what the window wrote after the move",
            )
            self.assertEqual(sorted(p.name for p in old.iterdir()), [MARKER])
            self.assertEqual(sorted(p.name for p in drive.iterdir()), ["Games", "LNCrawl"])
            self.assertEqual(read_marker(old), {"path": str(target), "state": "moved"})

    def test_a_database_that_stays_busy_leaves_the_switch_to_the_restart(self) -> None:
        with TemporaryDirectory() as temp:
            old, drive = Path(temp) / "c" / "LNCrawl", Path(temp) / "ssd"
            run_app(FIRST_RUN, old)

            output = run_app(BUSY_MOVE, old, str(drive))
            target = drive  # new and empty, so the library goes in it as it is
            self.assertIn("STATE copied None", output)
            self.assertIn(f"FOLDER {old}", output)  # still the library until a restart
            self.assertIn("WRITTEN while busy", output)
            self.assertTrue((old / "sqlite.db").is_file())
            self.assertIn("stayed busy", (target / relocation.MOVE_LOG).read_text())

            output = run_app(AFTER_RESTART, old)
            self.assertIn(f"FOLDER {target}", output)
            self.assertIn("NOVEL Moved Novel", output)
            self.assertIn("BUSY Written While Busy", output)
            self.assertIn("OLD done", output)
            self.assertEqual(sorted(p.name for p in old.iterdir()), [MARKER])

    def test_a_moved_library_whose_drive_is_unplugged_stops_the_app_with_the_reason(self) -> None:
        with TemporaryDirectory() as temp:
            old, gone = Path(temp) / "c" / "LNCrawl", Path(temp) / "unplugged" / "LNCrawl"
            write_marker(old, path=str(gone), state="moved")
            result = subprocess.run(
                [sys.executable, "-c", "import lncrawl.config"],
                env=dict(os.environ, LNCRAWL_DATA_PATH=str(old)),
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(f"The library was moved to {gone}, which cannot be found", result.stderr)
            self.assertFalse((old / "sqlite.db").exists())  # no empty library was started


if __name__ == "__main__":
    unittest.main()
