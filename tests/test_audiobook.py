"""A novel read aloud into an .m4b: one chapter mark per chapter, the cover, iTunes' folder."""

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from lncrawl.services import audiobook

_CAN_SPEAK = bool(audiobook._voice()) and bool(audiobook.ffmpeg()) and bool(shutil.which("ffprobe"))


class AudiobookTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.texts = {
            1: "<p>The ship left port at dawn.</p>",
            2: "<p>Nobody slept that night.</p><p>Not one.</p>",
            3: "<p>Land, at last.</p>",
        }
        chapters = [
            SimpleNamespace(
                serial=n,
                title=f"Chapter {n}",
                is_done=True,
                content_file=f"novels/n1/chapters/{n:06d}.zst",
            )
            for n in self.texts
        ]
        self.cover = self.root / "novels" / "n1" / "cover.jpg"
        self.cover.parent.mkdir(parents=True)
        novel = SimpleNamespace(
            id="n1", title="Sea: Story?", authors="A. Writer", cover_file="novels/n1/cover.jpg"
        )
        fake = SimpleNamespace(
            novels=SimpleNamespace(get=lambda novel_id: novel),
            chapters=SimpleNamespace(list=lambda novel_id: list(reversed(chapters))),
            files=SimpleNamespace(
                load_text=lambda path: self.texts[int(Path(path).stem)],
                resolve=lambda path: self.root / path,
            ),
        )
        patcher = mock.patch.object(audiobook, "ctx", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        home = mock.patch.object(audiobook.Path, "home", return_value=self.root)
        home.start()
        self.addCleanup(home.stop)

    def test_needs_downloaded_chapters(self) -> None:
        with mock.patch.object(audiobook, "_voice", return_value="espeak"):
            with self.assertRaises(ValueError):
                audiobook.start("n1", first=9)

    def test_escapes_metadata(self) -> None:
        self.assertEqual(audiobook._meta("a=b;c#d\\e\nf"), "a\\=b\\;c\\#d\\\\e\\\nf")
        self.assertEqual(audiobook._safe("Sea: Story?"), "Sea Story")

    @unittest.skipUnless(_CAN_SPEAK, "needs a voice (espeak-ng), ffmpeg and ffprobe")
    def test_makes_an_m4b_with_chapters_and_cover(self) -> None:
        subprocess.run(
            [str(audiobook.ffmpeg()), "-loglevel", "error", "-f", "lavfi", "-i"]
            + ["color=c=blue:s=64x64", "-frames:v", "1", str(self.cover)],
            check=True,
        )
        itunes = self.root / "Music" / "iTunes" / "iTunes Media" / "Automatically Add to iTunes"
        itunes.mkdir(parents=True)
        audiobook.start("n1", first=2, count=5)
        self._wait()
        state = audiobook.status()
        self.assertEqual(state["error"], "")
        self.assertEqual((state["done"], state["total"]), (2, 2))
        out = Path(state["file"])
        self.assertEqual(out.name, "Sea Story (2-3).m4b")
        self.assertTrue((itunes / out.name).is_file())
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_chapters", "-show_streams", "-show_format"]
            + ["-of", "json", str(out)],
            check=True,
            capture_output=True,
            text=True,
        )
        info = json.loads(probe.stdout)
        titles = [c["tags"]["title"] for c in info["chapters"]]
        self.assertEqual(titles, ["Chapter 2", "Chapter 3"])
        self.assertGreater(float(info["chapters"][1]["start_time"]), 0.5)
        kinds = {s["codec_type"] for s in info["streams"]}
        # the cover rides along as a picture (ffmpeg adds a chapter-text track too)
        self.assertTrue({"audio", "video"} <= kinds)
        self.assertEqual(info["format"]["tags"]["title"], "Sea: Story? (2-3)")

    def _wait(self) -> None:
        import time

        for _ in range(600):
            if not audiobook.status()["running"]:
                return
            time.sleep(0.1)


if __name__ == "__main__":
    unittest.main()
