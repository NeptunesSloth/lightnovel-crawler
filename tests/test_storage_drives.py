"""The space view says what each drive holds when books are kept on a second one."""

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from lncrawl.server.api import novels as api


class StorageDrivesTests(unittest.TestCase):
    def test_each_drive_is_measured_on_its_own(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library, second = Path(tmp) / "library", Path(tmp) / "second"
            for root, folder, size in [(library, "images", 300), (second, "artifacts", 500)]:
                target = root / "novels" / "one" / folder
                target.mkdir(parents=True)
                (target / "file").write_bytes(b"x" * size)
            ctx = SimpleNamespace(
                files=SimpleNamespace(resolve=lambda name: library / name),
                books=SimpleNamespace(plugged=lambda: True, folder=lambda: second),
                novels=SimpleNamespace(titles_by_id=lambda ids: {}),
                config=SimpleNamespace(app=SimpleNamespace(app_dir=library)),
            )
            with patch.object(api, "ctx", ctx):
                api._measure_storage()
                result = api.novels_storage(measure=False)
            drives = result["drives"]
            self.assertEqual([d["name"] for d in drives], ["Library's drive", "Books drive"])
            self.assertEqual([list(d["kinds"]) for d in drives], [["pages"], ["ebooks"]])
            self.assertEqual(result["total"], sum(d["used"] for d in drives))
            self.assertEqual(result["novel_count"], 1)  # one novel, on two drives
            self.assertTrue(all("free" in d for d in drives))


if __name__ == "__main__":
    unittest.main()
