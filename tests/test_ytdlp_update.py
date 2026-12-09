"""A newer yt-dlp downloaded into the data folder is used in place of the one built in."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from lncrawl.services import ytdlp_update

ROOT = Path(__file__).resolve().parents[1]
LOAD = """
import sys
from pathlib import Path
from lncrawl.services import ytdlp_update
ytdlp_update.use_newest(Path(sys.argv[1]))
import yt_dlp.version
print(yt_dlp.version.__version__)
"""


def wheel(folder: Path, version: str, broken: bool = False) -> Path:
    file = folder / f"yt_dlp-{version}-py3-none-any.whl"
    with zipfile.ZipFile(file, "w") as zf:
        zf.writestr("yt_dlp/__init__.py", "raise ImportError('needs more')\n" if broken else "")
        zf.writestr("yt_dlp/version.py", f"__version__ = {version!r}\n")
    return file


def loaded(folder: Path) -> str:
    done = subprocess.run(
        [sys.executable, "-c", LOAD, str(folder)], cwd=ROOT, capture_output=True, text=True
    )
    return done.stdout.strip()


class UseNewestTests(unittest.TestCase):
    def test_the_newest_downloaded_release_is_imported(self) -> None:
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            wheel(folder, "2099.1.1")
            wheel(folder, "2099.2.1")
            self.assertEqual(loaded(folder), "2099.2.1")

    def test_one_that_fails_to_load_is_set_aside_for_the_next(self) -> None:
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            wheel(folder, "2099.1.1")
            wheel(folder, "2099.2.1", broken=True)
            self.assertEqual(loaded(folder), "2099.1.1")
            self.assertTrue((folder / "yt_dlp-2099.2.1-py3-none-any.whl.bad").is_file())

    def test_with_none_downloaded_the_built_in_one_is_used(self) -> None:
        with TemporaryDirectory() as temp:
            self.assertRegex(loaded(Path(temp)), r"^20\d\d\.")


class UpdateTests(unittest.TestCase):
    def pypi(self, version: str, content: bytes, digest: str = "") -> SimpleNamespace:
        name = f"yt_dlp-{version}-py3-none-any.whl"
        answer = {
            "info": {"version": version},
            "urls": [
                {
                    "filename": name,
                    "url": f"https://files.example/{name}",
                    "digests": {"sha256": digest or hashlib.sha256(content).hexdigest()},
                }
            ],
        }
        return SimpleNamespace(
            http=SimpleNamespace(
                get=lambda url, signal=None: (
                    json.dumps(answer).encode() if url == ytdlp_update.PYPI else content
                )
            )
        )

    def test_a_newer_release_is_fetched_and_checked(self) -> None:
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            with patch("lncrawl.context.ctx", self.pypi("2099.1.1", b"wheel")):
                self.assertEqual(ytdlp_update.update(folder), "yt_dlp-2099.1.1-py3-none-any.whl")
                self.assertEqual(ytdlp_update.update(folder), "")  # have it already
            self.assertEqual((folder / "yt_dlp-2099.1.1-py3-none-any.whl").read_bytes(), b"wheel")

    def test_a_wrong_checksum_is_refused(self) -> None:
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            with patch("lncrawl.context.ctx", self.pypi("2099.1.1", b"wheel", "0" * 64)):
                with self.assertRaises(ValueError):
                    ytdlp_update.update(folder)
            self.assertEqual(list(folder.iterdir()), [])

    def test_a_release_this_python_cannot_run_is_not_fetched(self) -> None:
        answer = self.pypi("2099.1.1", b"wheel")
        get = answer.http.get

        def needs_python_99(url: str, signal=None) -> bytes:
            data = get(url)
            if url != ytdlp_update.PYPI:
                return data
            found = json.loads(data)
            found["info"]["requires_python"] = ">=99"
            return json.dumps(found).encode()

        answer.http.get = needs_python_99
        with TemporaryDirectory() as temp:
            with patch("lncrawl.context.ctx", answer):
                self.assertEqual(ytdlp_update.update(Path(temp)), "")

    def test_no_older_release_is_fetched(self) -> None:
        with TemporaryDirectory() as temp:
            with patch("lncrawl.context.ctx", self.pypi("2000.1.1", b"wheel")):
                self.assertEqual(ytdlp_update.update(Path(temp)), "")


if __name__ == "__main__":
    unittest.main()
