"""Videos for the iPhone: tagged as a show's episode or a film, subtitles inside, into iTunes."""

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import sqlmodel as sq
from test_library_merge import _library

from lncrawl.dao import Chapter, Novel, Volume
from lncrawl.services import iphone

_CAN = bool(iphone.ffmpeg()) and bool(shutil.which("ffprobe"))


def _probe(file: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(file)],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(out.stdout)


@unittest.skipUnless(_CAN, "needs ffmpeg and ffprobe")
class IphoneTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.engine = _library(self.root)
        self.addCleanup(self.engine.dispose)
        fake = SimpleNamespace(
            db=SimpleNamespace(session=lambda: sq.Session(self.engine)),
            files=SimpleNamespace(resolve=lambda path: self.root / path),
            novels=SimpleNamespace(get=lambda novel_id: self.novels[novel_id]),
        )
        for patcher in (
            mock.patch.object(iphone, "ctx", fake),
            mock.patch.object(iphone.Path, "home", return_value=self.root),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.novels = {}

    def add(self, novel_id: str, title: str, tags: list, episodes: int, season: int = 1) -> None:
        novel = Novel(id=novel_id, title=title, url=f"https://e.com/{novel_id}", tags=tags)
        self.novels[novel_id] = novel
        videos = self.root / "novels" / novel_id / "videos"
        videos.mkdir(parents=True)
        with sq.Session(self.engine) as s:
            s.add(Novel(id=novel_id, title=title, url=novel.url, domain="e.com", tags=tags))
            s.add(Volume(id=f"{novel_id}-v", novel_id=novel_id, serial=season, title="S"))
            for n in range(1, episodes + 1):
                s.add(
                    Chapter(
                        id=f"{novel_id}-{n}",
                        novel_id=novel_id,
                        volume_id=f"{novel_id}-v",
                        serial=n,
                        title=f"Episode {n}: The {n}",
                        url=f"https://e.com/{novel_id}/{n}",
                        extra={},
                    )
                )
                # mpeg4 video and mp2 sound: not what an iPhone plays, so converted
                subprocess.run(
                    [str(iphone.ffmpeg()), "-loglevel", "error", "-f", "lavfi", "-i"]
                    + ["testsrc=s=64x48:d=1", "-f", "lavfi", "-i", "sine=d=1"]
                    + ["-c:v", "mpeg4", "-c:a", "mp2", str(videos / f"{n:06d}.mp4")],
                    check=True,
                )
            s.commit()
        (videos / "000002.en.vtt").write_text("WEBVTT\n\n00:00.000 --> 00:00.900\nHello\n")

    def run_send(self, novel_id: str, serials=None) -> dict:
        iphone.start(novel_id, serials)
        for _ in range(600):
            if not iphone.status()["running"]:
                break
            import time

            time.sleep(0.05)
        return iphone.status()

    def test_an_episode_goes_to_itunes_as_a_show(self) -> None:
        itunes = self.root / "Music" / "iTunes" / "iTunes Media" / "Automatically Add to iTunes"
        itunes.mkdir(parents=True)
        self.add("s1", "Band: Brothers", ["TV Show"], 3, season=2)
        state = self.run_send("s1", [2])
        self.assertEqual(state["error"], "")
        self.assertEqual((state["done"], state["total"], state["converted"]), (1, 1, 1))
        self.assertTrue(state["itunes"])
        out = itunes / "Band Brothers S02E02.mp4"
        self.assertEqual(sorted(p.name for p in itunes.iterdir()), [out.name])
        info = _probe(out)
        codecs = {s["codec_type"]: s["codec_name"] for s in info["streams"]}
        self.assertEqual(codecs, {"video": "h264", "audio": "aac", "subtitle": "mov_text"})
        tags = info["format"]["tags"]
        self.assertEqual(tags["show"], "Band: Brothers")
        self.assertEqual(tags["title"], "Episode 2: The 2")
        self.assertEqual((tags["season_number"], tags["episode_sort"]), ("2", "2"))
        self.assertEqual(tags["media_type"], "10")

    def test_a_film_without_itunes_waits_in_the_folder(self) -> None:
        self.add("f1", "Heat", ["Movie"], 1)
        state = self.run_send("f1")
        self.assertFalse(state["itunes"])
        out = self.root / "exports" / "iphone" / "Heat.mp4"
        self.assertTrue(out.is_file())
        self.assertEqual(_probe(out)["format"]["tags"]["media_type"], "9")
        self.assertEqual([p.name for p in out.parent.iterdir()], ["Heat.mp4"])  # no leftovers

    def add_album(self, novel_id: str, tag: str, files: list) -> None:
        novel = Novel(id=novel_id, title="Ride", url=f"https://audio.local/{novel_id}", tags=[tag])
        novel.authors = "Band"
        self.novels[novel_id] = novel
        audio = self.root / "novels" / novel_id / "audio"
        audio.mkdir(parents=True)
        with sq.Session(self.engine) as s:
            s.add(Novel(id=novel_id, title="Ride", url=novel.url, domain="audio.local", tags=[tag]))
            for n, suffix in enumerate(files, start=1):
                s.add(
                    Chapter(
                        id=f"{novel_id}-{n}",
                        novel_id=novel_id,
                        serial=n,
                        title=f"Song {n}",
                        url=f"{novel.url}#{n}",
                        extra={},
                    )
                )
                subprocess.run(
                    [str(iphone.ffmpeg()), "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=0.5"]
                    + [str(audio / f"{n:06d}{suffix}")],
                    check=True,
                )
            s.commit()

    def test_an_album_goes_to_itunes_as_music(self) -> None:
        itunes = self.root / "Music" / "iTunes" / "iTunes Media" / "Automatically Add to iTunes"
        itunes.mkdir(parents=True)
        self.add_album("a1", "Music", [".mp3", ".flac"])
        state = self.run_send("a1")
        self.assertEqual((state["error"], state["done"], state["converted"]), ("", 2, 1))
        names = sorted(p.name for p in itunes.iterdir())
        self.assertEqual(names, ["Band - Ride - 01 Song 1.m4a", "Band - Ride - 02 Song 2.m4a"])
        first, second = (_probe(itunes / name) for name in names)
        self.assertEqual(first["streams"][0]["codec_name"], "mp3")  # copied as it is
        self.assertEqual(second["streams"][0]["codec_name"], "aac")  # FLAC made AAC
        tags = second["format"]["tags"]
        self.assertEqual((tags["album"], tags["artist"], tags["track"]), ("Ride", "Band", "2/2"))

    def test_an_audiobook_goes_as_m4b(self) -> None:
        self.add_album("b1", "Audiobook", [".mp3"])
        self.run_send("b1")
        out = self.root / "exports" / "iphone" / "Band - Ride - 01 Song 1.m4b"
        self.assertEqual(_probe(out)["format"]["tags"]["media_type"], "2")


if __name__ == "__main__":
    unittest.main()
