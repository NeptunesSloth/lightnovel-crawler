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
