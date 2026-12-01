from pathlib import Path
import unittest
from unittest.mock import patch
import zipfile

import test_novel_repair

from lncrawl.services import importer


class ImportReasonsTests(unittest.TestCase):
    """Files of an archive that could not be read are named, with why."""

    def setUp(self) -> None:
        fixture = test_novel_repair.NovelRepairTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.ctx = fixture.ctx
        fixture.stack.enter_context(patch.object(importer, "ctx", self.ctx))
        self.archive = Path(self.ctx.config.app.app_dir) / "carried.zip"

    def test_each_reason_says_how_many_what_it_means_and_which_files(self) -> None:
        with zipfile.ZipFile(self.archive, "w") as archive:
            for index in range(5):
                archive.writestr(f"data/settings-{index}.json", "{}")  # named like a JSON e-book
            archive.writestr("books/Cut Short.epub", b"not a zip at all")
        stats = importer.import_archive(self.archive, "carried.zip")
        self.assertEqual((stats.novels, stats.updated, stats.failed), (0, 0, 6))
        (report,) = stats.fail_report()
        self.assertEqual((report["reason"], report["count"]), ("Unreadable or empty", 6))
        self.assertIn("not a book this app can read", report["meaning"])
        # a few of them by name, not all 938
        self.assertEqual(len(report["examples"]), importer.FAIL_EXAMPLES)
        self.assertEqual(report["examples"][0], "settings-0.json")

    def test_an_error_is_kept_in_its_own_words_and_the_commonest_comes_first(self) -> None:
        stats = importer.ImportStats()
        stats.fail("TooLarge", "books/Huge.cbz")
        for name in ("a.epub", "b.epub"):
            stats.fail("OperationalError", name, "database is locked")
        first, second = stats.fail_report()
        self.assertEqual((first["reason"], first["count"]), ("OperationalError", 2))
        self.assertEqual(first["said"], "database is locked")
        self.assertEqual(first["examples"], ["a.epub", "b.epub"])
        self.assertEqual(second["reason"], "TooLarge")


if __name__ == "__main__":
    unittest.main()


class BigBookTests(unittest.TestCase):
    """A book too big to read in memory is copied out of the archive to be read."""

    def setUp(self) -> None:
        fixture = test_novel_repair.NovelRepairTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.ctx = fixture.ctx
        fixture.stack.enter_context(patch.object(importer, "ctx", self.ctx))
        fixture.stack.enter_context(patch.object(importer, "SPOOL_BYTES", 1000))
        fixture.stack.enter_context(patch.object(importer, "SPOOL_WAIT", 0))
        self.root = Path(self.ctx.config.app.app_dir)
        self.archive = self.root / "library.zip"
        with zipfile.ZipFile(self.archive, "w", zipfile.ZIP_STORED) as archive:
            archive.writestr("books/Big One.txt", "Chapter 1\n\n" + "story " * 2000)
            archive.writestr("books/Big Two.txt", "Chapter 1\n\n" + "tale " * 2000)
            archive.writestr("books/Small.txt", "Chapter 1\n\nshort")

    def refuse_writes_under(self, *folders: Path):
        """Windows refusing every write into these folders, as it did the library's."""
        opened = Path.open

        def refusing(path: Path, mode: str = "r", *args, **kwargs):
            if "w" in mode and any(folder in path.parents for folder in folders):
                raise PermissionError(13, "Permission denied")
            return opened(path, mode, *args, **kwargs)

        return patch.object(Path, "open", refusing)

    def test_big_books_come_in_and_their_working_copies_are_cleared_away(self) -> None:
        stats = importer.import_archive(self.archive, "library.zip")
        self.assertEqual((stats.novels, stats.failed), (3, 0))
        self.assertEqual(list((self.root / "imports").glob("spool-*")), [])

    def test_when_the_library_refuses_the_copy_it_is_made_in_the_systems_temp_folder(self) -> None:
        with self.refuse_writes_under(self.root / "imports"):
            stats = importer.import_archive(self.archive, "library.zip")
        self.assertEqual((stats.novels, stats.failed, stats.reasons), (3, 0, {}))

    def test_refused_everywhere_it_says_which_step_and_where(self) -> None:
        import tempfile

        with self.refuse_writes_under(self.root / "imports", Path(tempfile.gettempdir())):
            stats = importer.import_archive(self.archive, "library.zip")
        self.assertEqual((stats.novels, stats.failed), (1, 2))  # the small one is read in memory
        (report,) = stats.fail_report()
        self.assertEqual(report["reason"], "SpoolError")
        self.assertIn("Permission denied while making a working copy of it in", report["said"])
        self.assertEqual(report["examples"], ["books/Big One.txt", "books/Big Two.txt"])

    def test_a_zip_that_will_not_be_read_is_blamed_not_the_library(self) -> None:
        opened = zipfile.ZipFile.open

        def refusing(archive, name, *args, **kwargs):
            member = name.filename if isinstance(name, zipfile.ZipInfo) else name
            if member.startswith("books/"):
                raise PermissionError(13, "Permission denied")
            return opened(archive, name, *args, **kwargs)

        with (
            patch.object(importer, "REOPEN_WAIT", 0),
            patch.object(zipfile.ZipFile, "open", refusing),
        ):
            stats = importer.import_archive(self.archive, "library.zip")
        (report,) = stats.fail_report()
        self.assertEqual((report["reason"], report["count"]), ("ZipReadError", 3))
        self.assertIn("would not be read", report["meaning"])

    def test_a_zip_whose_file_went_dead_is_opened_again_and_read(self) -> None:
        dead = set()  # archives whose file "dropped off": every read of them fails
        opened = zipfile.ZipFile.open

        def flaky(archive, name, *args, **kwargs):
            member = name.filename if isinstance(name, zipfile.ZipInfo) else name
            if member == "books/Big Two.txt" and not dead:
                dead.add(id(archive))  # the drive went away part way
            if id(archive) in dead:
                raise PermissionError(13, "Permission denied")
            return opened(archive, name, *args, **kwargs)

        with patch.object(importer, "REOPEN_WAIT", 0), patch.object(zipfile.ZipFile, "open", flaky):
            stats = importer.import_archive(self.archive, "library.zip")
        self.assertEqual((stats.novels, stats.failed), (3, 0))

    def test_a_drive_gone_for_good_is_not_waited_on_for_every_book(self) -> None:
        import threading

        waited = []

        class Counting(threading.Event):
            def wait(self, timeout=None):
                waited.append(timeout)
                return False

        with zipfile.ZipFile(self.archive, "a", zipfile.ZIP_STORED) as archive:
            for n in range(5):
                archive.writestr(f"books/More {n}.txt", "Chapter 1\n\nmore")

        def gone(*args, **kwargs):
            raise OSError(22, "Invalid argument")

        with patch.object(importer, "REOPEN_WAIT", 7), patch.object(zipfile.ZipFile, "open", gone):
            stats = importer.import_archive(self.archive, "library.zip", signal=Counting())
        self.assertEqual(stats.failed, 8)
        self.assertEqual(waited, [7, 7])  # two reopens in vain, then no more waiting

    def test_a_book_stored_as_it_is_is_never_too_large_but_one_packed_small_is(self) -> None:
        packed = self.root / "packed.zip"
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("books/Bomb.txt", "0" * 50_000)
        with patch.object(importer, "MAX_MEMBER_BYTES", 5000):
            stored = importer.import_archive(self.archive, "library.zip")
            refused = importer.import_archive(packed, "packed.zip")
        self.assertEqual((stored.novels, stored.failed), (3, 0))
        self.assertEqual(refused.reasons, {"TooLarge": 1})
