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
        service = SimpleNamespace(_save_subtitles=lambda crawler, video, target: "")
        CrawlerService._save_video(service, self.crawler(has_video), self.chapter, model)  # type: ignore[arg-type]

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


MASTER = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="stereo",NAME="English",LANGUAGE="eng",URI="a1en/playlist.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="stereo",NAME="Japanese",DEFAULT=YES,LANGUAGE="jpn",URI="a1jp/playlist.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="stereo",NAME="Japanese",DEFAULT=YES,LANGUAGE="jpn",URI="b2jp/playlist.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=5,RESOLUTION=1280x720,AUDIO="stereo"
a1v720/playlist.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=9,RESOLUTION=1920x1080,AUDIO="stereo"
b2v1080/playlist.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2,RESOLUTION=640x360,AUDIO="stereo"
b2v360/playlist.m3u8
"""


class StreamTests(unittest.TestCase):
    def test_the_picture_wanted_and_its_own_sound_are_chosen(self) -> None:
        from lncrawl.services import hls

        variants, audios = hls.parse_master(MASTER, "https://h.example/m/master.m3u8")
        self.assertEqual(sorted(v["height"] for v in variants), [360, 720, 1080])
        self.assertEqual(
            hls.pick_variant(variants, 720)["url"], "https://h.example/m/a1v720/playlist.m3u8"
        )
        self.assertEqual(hls.pick_variant(variants, 480)["height"], 360)
        self.assertEqual(hls.pick_variant(variants, 200)["height"], 360)  # all taller: the smallest
        tall = hls.pick_variant(variants, 2000)
        # the sound made with that picture, in the language asked for or the stream's own
        self.assertTrue(hls.pick_audio(audios, tall, "jpn")["url"].endswith("b2jp/playlist.m3u8"))
        small = hls.pick_variant(variants, 720)
        self.assertTrue(hls.pick_audio(audios, small, "")["url"].endswith("a1jp/playlist.m3u8"))
        self.assertTrue(hls.pick_audio(audios, small, "eng")["url"].endswith("a1en/playlist.m3u8"))
        self.assertIsNone(hls.pick_audio([], small))

    def test_pieces_are_listed_in_order_and_what_cannot_be_joined_is_refused(self) -> None:
        from lncrawl.services import hls

        plain = "#EXTM3U\n#EXTINF:6,\n//cdn.example/x/000.jpg\n#EXTINF:6,\n001.jpg\n"
        self.assertEqual(
            hls.pieces(plain, "https://h.example/m/v/playlist.m3u8"),
            ["https://cdn.example/x/000.jpg", "https://h.example/m/v/001.jpg"],
        )
        for line in ('#EXT-X-KEY:METHOD=AES-128,URI="k"', '#EXT-X-MAP:URI="init.mp4"'):
            with self.assertRaises(EmptyChapterError):
                hls.pieces(f"#EXTM3U\n{line}\n#EXTINF:6,\n000.ts\n", "https://h.example/p.m3u8")

    def test_pieces_are_written_one_after_another_and_a_page_in_their_place_fails(self) -> None:
        from lncrawl.services import hls

        served = {"u1": b"G" + b"1" * 10, "u2": b"G" + b"2" * 10, "bad": b"<html>blocked</html>"}
        asked: List[Any] = []

        def fetch(method: str, url: str, **kwargs: Any) -> Any:
            asked.append((url, kwargs.get("headers")))
            return SimpleNamespace(content=served[url])

        crawler = SimpleNamespace(scraper=SimpleNamespace(fetch=fetch))
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "picture.ts"
            with patch.object(transfer, "_last_bytes", 0.0):
                hls._gather(crawler, ["u1", "u2"], {"Origin": "https://p.example"}, target, Event())
                self.assertTrue(transfer.alive())  # said so as the pieces came
            self.assertEqual(target.read_bytes(), served["u1"] + served["u2"])
            self.assertEqual(asked[0], ("u1", {"Origin": "https://p.example"}))
            with self.assertRaises(EmptyChapterError):
                hls._gather(crawler, ["u1", "bad"], {}, target, Event())

    def test_with_no_ffmpeg_the_episode_says_so(self) -> None:
        from lncrawl.services import hls

        with patch.object(hls, "ffmpeg", lambda: None):
            with self.assertRaises(EmptyChapterError) as raised:
                hls.save(SimpleNamespace(), {"url": "https://h.example/master.m3u8"}, Path("x.mp4"))
        self.assertIn("ffmpeg", str(raised.exception))


class SubtitleTests(unittest.TestCase):
    VTT = (
        "WEBVTT\n\n00:00:00.000 --> 00:00:05.000 line:0% align:end\n<b>site.example</b>\n\n"
        "1\n00:00:06.000 --> 00:00:08.000\nA line of speech.\n\n"
        "00:00:09.000 --> 00:00:10.000\nSee example.com for more, he said.\n"
    )

    def test_a_sites_stamp_is_left_out_and_speech_is_kept(self) -> None:
        cleaned = crawler_module.without_site_stamps(self.VTT)
        self.assertTrue(cleaned.startswith("WEBVTT\n\n1\n00:00:06.000"))
        self.assertNotIn("site.example", cleaned)
        self.assertIn("See example.com for more, he said.", cleaned)  # speech naming a site stays

    def test_subtitles_are_kept_beside_the_episode_and_named_in_the_player(self) -> None:
        asked: List[Any] = []

        def fetch(method: str, url: str, **kwargs: Any) -> Any:
            asked.append(kwargs.get("headers"))
            if "gone" in url:
                raise RuntimeError("403")
            return SimpleNamespace(text=self.VTT if "en" in url else "<html>no</html>")

        crawler = SimpleNamespace(scraper=SimpleNamespace(fetch=fetch))
        video = {
            "piece_headers": {"Origin": "https://p.example"},
            "subtitles": [
                {"language": "en", "label": 'English "CC"', "url": "https://s.example/en.vtt"},
                {
                    "language": "de",
                    "label": "German",
                    "url": "https://s.example/de.vtt",
                },  # not subtitles
                {
                    "language": "fr",
                    "label": "French",
                    "url": "https://s.example/gone.vtt",
                },  # will not come
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "000003.mp4"
            tracks = CrawlerService._save_subtitles(SimpleNamespace(), crawler, video, target)  # type: ignore[arg-type]
            self.assertEqual(
                tracks,
                '<track kind="subtitles" srclang="en" label="English CC" src="videos/000003.en.vtt" default>',
            )
            self.assertNotIn("site.example", (Path(tmp) / "000003.en.vtt").read_text())
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["000003.en.vtt"])
        self.assertEqual(asked[0], {"Origin": "https://p.example"})  # asked as the pieces are
