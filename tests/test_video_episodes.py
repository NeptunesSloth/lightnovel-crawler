"""Anime episodes: a video saved to the library, and the chapter its player."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
from threading import Event
import time
from types import SimpleNamespace
from typing import Any, List
import unittest
from unittest.mock import patch

from lncrawl.core import Chapter, transfer
from lncrawl.exceptions import EmptyChapterError
from lncrawl.services import crawler as crawler_module
from lncrawl.services.crawl_engine import CrawlStalledError, crawl_items
from lncrawl.services.crawler import CrawlerService
from lncrawl.utils.chapter_content import has_chapter_content

MP4 = b"\x00\x00\x00\x20ftypisom" + b"\x00" * 300_000  # opens like an MP4, big enough


class ContentTests(unittest.TestCase):
    def test_a_player_of_a_saved_episode_is_chapter_content(self) -> None:
        self.assertTrue(
            has_chapter_content('<p><video controls src="videos/000001.mp4"></video></p>')
        )
        self.assertFalse(has_chapter_content("<p><video controls></video></p>"))


class HeartbeatTests(unittest.TestCase):
    def setUp(self) -> None:
        patcher = patch.object(transfer, "_last_bytes", 0.0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_transfer_is_alive_while_bytes_arrive(self) -> None:
        self.assertFalse(transfer.alive())
        signal = Event()
        self.assertFalse(transfer.Beat(signal).is_set())  # asked between chunks
        self.assertTrue(transfer.alive())
        self.assertFalse(transfer.alive(within=0.0))  # nothing for that long: not alive
        signal.set()
        self.assertTrue(transfer.Beat(signal).is_set())  # and it still cancels

    def run_one(self, beating: bool) -> List[Any]:
        """One slow item through the engine, with timers far shorter than it takes."""

        def slow(_item: str) -> str:
            end = time.monotonic() + 0.8
            while time.monotonic() < end:
                if beating:
                    transfer.note()
                time.sleep(0.02)
            return "done"

        with ThreadPoolExecutor(max_workers=1) as pool:
            return [
                outcome.value
                for outcome in crawl_items(
                    ["episode"],
                    lambda item: pool.submit(slow, item),
                    Event(),
                    idle_timeout=0.2,
                    wall=0.3,
                )
            ]

    def test_an_episode_still_arriving_is_not_taken_for_a_hang(self) -> None:
        self.assertEqual(self.run_one(beating=True), ["done"])

    def test_a_download_with_nothing_arriving_is_still_given_up_on(self) -> None:
        with self.assertRaises(CrawlStalledError):
            self.run_one(beating=False)


class SaveVideoTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        fake = SimpleNamespace(files=SimpleNamespace(resolve=lambda name: self.root / name))
        patcher = patch.object(crawler_module, "ctx", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.asked: List[str] = []
        self.payload = MP4
        self.chapter = SimpleNamespace(novel_id="n", serial=3)
        self.file = self.root / "novels/n/videos/000003.mp4"

    def crawler(self, has_video: bool = True) -> Any:
        def get_file(url: str, target: Path, **kwargs: Any) -> Path:
            self.asked.append(url)
            assert isinstance(kwargs["signal"], transfer.Beat)  # marks the transfer alive
            target.write_bytes(self.payload)
            return target

        return SimpleNamespace(
            has_video=has_video, scraper=SimpleNamespace(get_file=get_file, signal=Event())
        )

    def save(self, model: Chapter, has_video: bool = True) -> None:
        CrawlerService._save_video(SimpleNamespace(), self.crawler(has_video), self.chapter, model)  # type: ignore[arg-type]

    def episode(self) -> Chapter:
        model = Chapter(
            id=3, url="https://site.example/gate#abc", title="Episode 3", body="<p>Episode</p>"
        )
        model["video"] = {"url": "https://cdn.example/video.mp4?abc&token"}
        return model

    def test_the_video_is_saved_and_the_chapter_becomes_its_player(self) -> None:
        model = self.episode()
        self.save(model)
        self.assertEqual(self.file.read_bytes(), MP4)
        self.assertEqual(
            model.body, '<p><video controls preload="metadata" src="videos/000003.mp4"></video></p>'
        )
        self.assertNotIn("video", model)  # its address runs out: not kept with the chapter
        self.assertTrue(has_chapter_content(model.body))
        self.save(self.episode())  # already here: not downloaded again
        self.assertEqual(len(self.asked), 1)

    def test_what_is_not_a_video_is_not_kept(self) -> None:
        for payload in (b"<html>blocked</html>" + b" " * 300_000, MP4[:1000]):
            self.payload = payload
            with self.assertRaises(EmptyChapterError):
                self.save(self.episode())
            self.assertFalse(self.file.exists())

    def test_an_episode_with_no_video_fails_and_a_text_chapter_is_left_alone(self) -> None:
        bare = Chapter(
            id=3, url="https://site.example/c/3", title="Episode 3", body="<p>Episode</p>"
        )
        with self.assertRaises(EmptyChapterError):
            self.save(bare)
        text = Chapter(
            id=3, url="https://site.example/c/3", title="Chapter 3", body="<p>Words.</p>"
        )
        self.save(text, has_video=False)
        self.assertEqual((text.body, self.asked), ("<p>Words.</p>", []))


if __name__ == "__main__":
    unittest.main()
