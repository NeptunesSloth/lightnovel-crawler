"""Music and audiobook files: grouped into albums by their tags, tracks in order."""

from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
from typing import Dict
import unittest
from unittest.mock import patch

import sqlmodel as sq
import test_novel_repair

from lncrawl.dao import Novel
from lncrawl.services import importer, own_audio

_EXE = own_audio.ffmpeg()


def _song(file: Path, tags: Dict[str, str]) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    command = [str(_EXE), "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=0.3"]
    for key, value in tags.items():
        command += ["-metadata", f"{key}={value}"]
    subprocess.run([*command, str(file)], check=True)


@unittest.skipUnless(_EXE, "needs ffmpeg")
class OwnAudioTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_albums_by_tags_in_track_order(self) -> None:
        music = self.root / "Music"
        album = {"album": "Ride", "artist": "Band", "album_artist": "Band"}
        _song(music / "Band" / "b.mp3", {**album, "title": "Second", "track": "2/3"})
        _song(music / "Band" / "a.mp3", {**album, "title": "Third", "track": "3"})
        _song(music / "Band" / "c.mp3", {**album, "title": "First", "track": "1"})
        _song(music / "Loose" / "Song 10.mp3", {})
        _song(music / "Loose" / "Song 2.mp3", {})
        albums = {a.title: a for a in own_audio.plans(music)}
        self.assertEqual(sorted(albums), ["Loose", "Ride"])
        ride = albums["Ride"]
        self.assertEqual(ride.artist, "Band")
        self.assertEqual([t.title for t in ride.tracks], ["First", "Second", "Third"])
        # untagged: named and put in order by their files
        self.assertEqual([t.title for t in albums["Loose"].tracks], ["Song 2", "Song 10"])

    def test_disc_folders_make_one_album(self) -> None:
        book = self.root / "Dune"
        _song(book / "CD2" / "01.mp3", {})
        _song(book / "CD1" / "01.mp3", {})
        albums = own_audio.plans(book)
        self.assertEqual([a.title for a in albums], ["Dune"])
        self.assertEqual([t.file.parent.name for t in albums[0].tracks], ["CD1", "CD2"])

    def test_nothing_to_add(self) -> None:
        (self.root / "empty").mkdir()
        with self.assertRaises(ValueError):
            own_audio.plans(self.root / "empty")

    def test_placed_by_link_or_copy_once(self) -> None:
        source = self.root / "s.mp3"
        _song(source, {})
        target = self.root / "lib" / "000001.mp3"
        own_audio._place(source, target)
        own_audio._place(source, target)  # added again: left as it is
        self.assertEqual(target.read_bytes(), source.read_bytes())

    def test_an_album_added_in_parts_keeps_every_track(self) -> None:
        fixture = test_novel_repair.NovelRepairTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.ctx.tags = SimpleNamespace(insert=lambda tags: None)
        for module in (importer, own_audio):
            fixture.stack.enter_context(patch.object(module, "ctx", fixture.ctx))
        for disc in ("1", "2"):
            tags = {"album": "Hits", "disc": disc, "track": "1", "title": "Intro"}
            _song(self.root / f"CD{disc}" / "a.mp3", {**tags, "comment": disc * 5000})
        _song(self.root / "loose" / "b.mp3", {"album": "Hits"})

        def add(*folders: str) -> Dict[str, bytes]:
            for folder in folders:
                (album,) = own_audio.plans(self.root / folder)
                own_audio._add_album(str(_EXE), album, "music")
            with fixture.ctx.db.session() as sess:
                novel = sess.exec(sq.select(Novel).where(Novel.title == "Hits")).one()
            return {n: f.read_bytes() for n, f in own_audio._stored(novel.id).items()}

        stored = add("CD1", "CD2", "loose")
        own = [next((self.root / f).iterdir()).read_bytes() for f in ("CD1", "CD2", "loose")]
        self.assertEqual(stored, dict(enumerate(own, start=1)))
        self.assertEqual(add("loose", "CD2", "CD1"), stored)  # again: nothing twice


if __name__ == "__main__":
    unittest.main()
