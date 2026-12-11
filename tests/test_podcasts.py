"""Podcasts: followed by feed, newest episodes downloaded, new ones added on the next look."""

import functools
import http.server
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
from typing import List
import unittest
from unittest import mock

import requests
import sqlmodel as sq
from test_library_merge import _library

from lncrawl.dao import Chapter, Novel
from lncrawl.services import podcasts, unfinished


def _feed(base: str, episodes: List[int]) -> str:
    items = "".join(
        f"<item><title>Ep {n}</title><enclosure url='{base}/ep{n}.mp3' type='audio/mpeg'/></item>"
        for n in sorted(episodes, reverse=True)  # newest first, as feeds are
    )
    return (
        "<?xml version='1.0'?><rss xmlns:itunes='http://www.itunes.com/dtds/podcast-1.0.dtd'>"
        "<channel><title>Sea Stories</title><itunes:author>Host</itunes:author>"
        f"<description>&lt;b&gt;Tales&lt;/b&gt;</description>{items}"
        "<item><title>No audio</title></item></channel></rss>"
    )


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass


class PodcastTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        site = self.root / "site"
        site.mkdir()
        for n in range(1, 5):
            (site / f"ep{n}.mp3").write_bytes(b"ID3" + bytes([n]) * 100)
        handler = functools.partial(_Quiet, directory=str(site))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_address[1]}"
        self.site = site
        (site / "feed.xml").write_text(_feed(self.base, [1, 2, 3]))
        self.engine = _library(self.root)
        self.addCleanup(self.engine.dispose)
        files = SimpleNamespace(
            resolve=lambda path: self.root / path,
            exists=lambda path: (self.root / path).exists(),
            save=lambda path, data: (
                (self.root / path).parent.mkdir(parents=True, exist_ok=True)
                or (self.root / path).write_bytes(data)
            ),
            save_text=lambda path, text: (
                (self.root / path).parent.mkdir(parents=True, exist_ok=True)
                or (self.root / path).write_text(text)
            ),
        )
        fake = SimpleNamespace(
            db=SimpleNamespace(session=lambda: sq.Session(self.engine)),
            http=SimpleNamespace(
                get=lambda url, signal=None: requests.get(url, timeout=10).content
            ),
            files=files,
            tags=SimpleNamespace(insert=lambda tags: None),
        )
        for patcher in (
            mock.patch.object(podcasts, "ctx", fake),
            mock.patch.object(unfinished, "ctx", fake),
            mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def chapters(self) -> List[Chapter]:
        with sq.Session(self.engine) as s:
            return list(s.exec(sq.select(Chapter).order_by(sq.col(Chapter.serial))).all())

    def test_follow_then_new_episodes(self) -> None:
        feed = f"{self.base}/feed.xml"
        done = podcasts.refresh([feed], keep=2)
        self.assertEqual((done["new"], done["got"], done["failed"]), (3, 2, 0))
        with sq.Session(self.engine) as s:
            novel = s.exec(sq.select(Novel)).one()
        self.assertEqual(
            (novel.title, novel.authors, novel.tags), ("Sea Stories", "Host", ["Podcast"])
        )
        self.assertEqual(novel.synopsis, "Tales")
        rows = self.chapters()
        self.assertEqual(
            [(c.serial, c.title, c.is_done) for c in rows],
            [(1, "Ep 1", False), (2, "Ep 2", True), (3, "Ep 3", True)],
        )
        audio = self.root / "novels" / novel.id / "audio" / "000003.mp3"
        self.assertEqual(audio.read_bytes(), (self.site / "ep3.mp3").read_bytes())
        body = (self.root / rows[2].content_file).read_text()
        self.assertIn('src="audio/000003.mp3"', body)

        # a new episode: listed after the others, downloaded on the next look
        (self.site / "feed.xml").write_text(_feed(self.base, [1, 2, 3, 4]))
        again = podcasts.refresh(keep=2)  # every podcast followed
        self.assertEqual((again["new"], again["got"]), (1, 1))
        self.assertEqual([c.title for c in self.chapters()][-1], "Ep 4")

        # never counted unfinished: "remove unfinished" must not delete it
        with mock.patch.object(
            unfinished, "_kept_by_downloads", return_value=(set(), set(), set())
        ):
            self.assertEqual(unfinished.find()["novels"], [])

    def test_not_a_feed(self) -> None:
        with self.assertRaises(Exception):
            podcasts.parse(b"<html><body>hi</body></html>")
        with self.assertRaises(ValueError):
            podcasts.follow("feed.xml")


if __name__ == "__main__":
    unittest.main()
