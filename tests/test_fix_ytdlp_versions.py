"""A downloaded yt-dlp is used only when newer than the built-in one, from the first use on."""

import importlib.metadata
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from test_ytdlp_update import wheel

ROOT = Path(__file__).resolve().parents[1]
RUN = """
import sys
from pathlib import Path
from lncrawl.services import ytdlp_update
ytdlp_update._folder = lambda: Path(sys.argv[1])
if sys.argv[2] == "check-first":
    ytdlp_update.current_version()  # what the daily check does before any video is fetched
ytdlp_update.use_newest()
import yt_dlp.version
print(yt_dlp.version.__version__)
"""


def loaded(folder: Path, mode: str) -> str:
    done = subprocess.run(
        [sys.executable, "-c", RUN, str(folder), mode], cwd=ROOT, capture_output=True, text=True
    )
    return done.stdout.strip()


class YtdlpVersionTests(unittest.TestCase):
    def test_an_older_download_does_not_replace_the_built_in_one(self) -> None:
        built_in = importlib.metadata.version("yt_dlp")
        with TemporaryDirectory() as temp:
            wheel(Path(temp), "2024.1.1")
            self.assertEqual(loaded(Path(temp), "plain"), built_in)

    def test_the_daily_check_first_still_uses_the_newer_download(self) -> None:
        with TemporaryDirectory() as temp:
            wheel(Path(temp), "2099.1.1")
            self.assertEqual(loaded(Path(temp), "check-first"), "2099.1.1")


if __name__ == "__main__":
    unittest.main()
