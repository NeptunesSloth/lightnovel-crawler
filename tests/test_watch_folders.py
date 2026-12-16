"""Watched folders: a thing is added once it has stopped growing, once, and by its kind."""

from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import List, Tuple
import unittest
from unittest.mock import patch

from lncrawl.services import watch_folders


def _file(path: Path, size: int = 10) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


class WatchTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "library").mkdir()
        fake = SimpleNamespace(
            config=SimpleNamespace(app=SimpleNamespace(app_dir=self.root / "library"))
        )
        for patcher in (
            patch.object(watch_folders, "ctx", fake),
            patch.object(watch_folders, "_seen", {}),
            patch.object(watch_folders, "_details", lambda: None),
            patch.object(watch_folders, "_add", self._add),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.added: List[Tuple[str, str]] = []
        self.downloads = self.root / "Downloads"
        self.downloads.mkdir()
        watch_folders.add(self.downloads)

    def _add(self, path: Path, kind: str) -> int:
        self.added.append((path.name, kind))
        return 1

    def test_added_once_it_stops_growing(self) -> None:
        _file(self.downloads / "Night (1968).mkv")
        watch_folders.check()
        self.assertEqual(self.added, [])  # first look: may still be arriving
        watch_folders.check()
        self.assertEqual(self.added, [("Night (1968).mkv", "videos")])
        watch_folders.check()
        self.assertEqual(len(self.added), 1)  # not again
        recent = watch_folders.status()["recent"]
        self.assertEqual(recent[0]["name"], "Night (1968).mkv")
        self.assertEqual(recent[0]["videos"], 1)

    def test_half_downloaded_waits(self) -> None:
        show = self.downloads / "A Show"
        _file(show / "S01E01.mkv")
        _file(show / "S01E02.mkv.part")
        watch_folders.check()
        watch_folders.check()
        self.assertEqual(self.added, [])
        (show / "S01E02.mkv.part").rename(show / "S01E02.mkv")
        watch_folders.check()
        watch_folders.check()
        self.assertEqual(self.added, [("A Show", "videos")])

    def test_new_episode_adds_again(self) -> None:
        show = self.downloads / "A Show"
        _file(show / "S01E01.mkv")
        watch_folders.check()
        watch_folders.check()
        _file(show / "S01E02.mkv", 20)
        watch_folders.check()
        watch_folders.check()
        self.assertEqual(self.added, [("A Show", "videos"), ("A Show", "videos")])

    def test_by_kind_and_nothing_else(self) -> None:
        _file(self.downloads / "Album" / "01.flac")
        _file(self.downloads / "Saga 001.cbz")
        _file(self.downloads / "notes.txt")
        watch_folders.check()
        watch_folders.check()
        self.assertEqual(sorted(self.added), [("Album", "audio"), ("Saga 001.cbz", "comics")])
        self.assertEqual(len(watch_folders.status()["recent"]), 2)

    def test_stop_watching(self) -> None:
        _file(self.downloads / "Night.mkv")
        watch_folders.check()
        watch_folders.remove(str(self.downloads))
        watch_folders.check()
        self.assertEqual(self.added, [])
        self.assertEqual(watch_folders.status()["folders"], [])
        with self.assertRaises(ValueError):
            watch_folders.add(self.root / "missing")


if __name__ == "__main__":
    unittest.main()
