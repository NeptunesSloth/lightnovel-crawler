from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_novel_repair

from lncrawl.core.any_video_crawler import AnyVideoCrawler
from lncrawl.enums import JobType
from lncrawl.exceptions import ServerError
from lncrawl.services import any_video, posters

FILM = {
    "title": "A Film",
    "synopsis": "About it.",
    "cover": "https://x.example/poster.jpg",
    "videos": [{"title": "A Film", "url": "https://x.example/film"}],
}
SHOW = {
    "title": "A Show",
    "synopsis": "",
    "cover": "",
    "videos": [
        {"title": "The Pilot", "url": "https://x.example/show/1"},
        {"title": "", "url": "https://x.example/show/2"},
    ],
}


class FakeYoutubeDL:
    """yt-dlp answering as it does for a page of one video, of several, and of none."""

    pages = {
        "https://x.example/film": {"title": "A Film (1)", "extractor": "html5", "description": "D"},
        # another site's player embedded in a page: unresolved, it says where it points
        "https://x.example/novel": {
            "_type": "url",
            "ie_key": "Youtube",
            "url": "https://www.youtube.com/embed/abc",
        },
        "https://x.example/trailers": {
            "_type": "playlist",
            "entries": [
                {"_type": "url", "ie_key": "Youtube", "url": "https://www.youtube.com/embed/a"},
                {"_type": "url", "ie_key": "Vimeo", "url": "https://player.vimeo.com/video/1"},
            ],
        },
        # a channel's uploads tab, newest first
        "https://www.youtube.com/@maker/videos": {
            "_type": "playlist",
            "title": "Maker - Videos",
            "channel": "Maker",
            "thumbnails": [
                {"url": "https://yt.example/small.jpg"},
                {"url": "https://yt.example/big.jpg"},
            ],
            "entries": [
                {"title": "Newest", "url": "https://www.youtube.com/watch?v=3"},
                {"title": "Middle", "url": "https://www.youtube.com/watch?v=2"},
                {"title": "First", "url": "https://www.youtube.com/watch?v=1"},
            ],
        },
        "https://x.example/show": {
            "_type": "playlist",
            "title": "A Show",
            "entries": [
                {"title": "The Pilot", "url": "https://x.example/show/1"},
                {"url": "https://x.example/show/2"},
            ],
        },
    }

    def __init__(self, options):
        self.options = options

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False, process=True):
        if url not in self.pages:
            raise RuntimeError(f"Unsupported URL: {url}")
        return dict(self.pages[url])


class WhatAPagePlaysTests(unittest.TestCase):
    def setUp(self) -> None:
        any_video._probed.clear()
        import yt_dlp

        # by the package's own attribute: "yt_dlp.YoutubeDL" is a module's name too
        patcher = patch.object(yt_dlp, "YoutubeDL", FakeYoutubeDL)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_one_video_is_a_film_under_the_pages_title(self) -> None:
        found = any_video.probe("https://x.example/film")
        assert found is not None
        self.assertEqual((found["title"], found["synopsis"]), ("A Film", "D"))  # not "A Film (1)"
        self.assertEqual([v["url"] for v in found["videos"]], ["https://x.example/film"])

    def test_a_page_of_several_is_a_show_with_its_episodes_in_order(self) -> None:
        found = any_video.probe("https://x.example/show")
        assert found is not None
        self.assertEqual(
            [(v["title"], v["url"]) for v in found["videos"]],
            [("The Pilot", "https://x.example/show/1"), ("Episode 2", "https://x.example/show/2")],
        )

    def test_a_channel_is_its_uploads_oldest_first(self) -> None:
        for url in ("https://www.youtube.com/@maker", "https://youtube.com/@maker/videos?x=1"):
            any_video._probed.clear()
            found = any_video.probe(url)
            assert found is not None
            self.assertEqual(
                (found["title"], found["cover"], found["channel"]),
                ("Maker", "https://yt.example/big.jpg", True),
            )
            self.assertEqual([v["title"] for v in found["videos"]], ["First", "Middle", "Newest"])

    def test_only_a_channels_own_page_is_a_channel(self) -> None:
        self.assertIsNone(any_video.channel_uploads("https://www.youtube.com/watch?v=1"))
        self.assertIsNone(any_video.channel_uploads("https://www.youtube.com/@maker/playlists"))
        self.assertEqual(
            any_video.channel_uploads("https://m.youtube.com/channel/UC1/streams"),
            "https://www.youtube.com/channel/UC1/streams",
        )

    def test_a_page_that_plays_nothing_is_none_and_is_not_asked_twice(self) -> None:
        self.assertIsNone(any_video.probe("https://x.example/words"))
        with patch.object(FakeYoutubeDL, "extract_info", side_effect=AssertionError("asked again")):
            self.assertIsNone(any_video.probe("https://x.example/words"))

    def test_a_page_that_only_embeds_another_sites_player_plays_nothing_of_its_own(self) -> None:
        self.assertIsNone(any_video.probe("https://x.example/novel"))
        self.assertIsNone(any_video.probe("https://x.example/trailers"))
        self.assertIsNotNone(
            any_video.probe("https://x.example/show")
        )  # its own videos still count

    def test_a_refusal_is_asked_again_once_a_little_time_has_passed(self) -> None:
        refused = RuntimeError("ERROR: [site] x: HTTP Error 429: Too many requests")
        with patch.object(FakeYoutubeDL, "extract_info", side_effect=refused):
            self.assertIsNone(any_video.probe("https://x.example/film"))
        url, (at, found, reason) = (
            "https://x.example/film",
            any_video._probed["https://x.example/film"],
        )
        any_video._probed[url] = (at - any_video.REFUSED_KEEP - 1, found, reason)
        self.assertIsNotNone(any_video.probe(url))  # the site answers now

    def test_a_site_that_refused_is_told_from_a_page_that_plays_nothing(self) -> None:
        refused = RuntimeError(
            "ERROR: [site] x: HTTP Error 429: Too many requests (caused by <HTTPError>)"
        )
        with patch.object(FakeYoutubeDL, "extract_info", side_effect=refused):
            self.assertIsNone(any_video.probe("https://x.example/busy"))
        self.assertEqual(
            any_video.why_not("https://x.example/busy"),
            "[site] x: HTTP Error 429: Too many requests",
        )
        any_video.probe("https://x.example/words")
        self.assertEqual(any_video.why_not("https://x.example/words"), "")

    def test_subtitles_kept_beside_a_video_are_its_players_tracks(self) -> None:
        with TemporaryDirectory() as temp:
            video = Path(temp) / "000003.mp4"
            video.write_bytes(b"v")
            (Path(temp) / "000003.en.vtt").write_text("WEBVTT\n")
            (Path(temp) / "000004.en.vtt").write_text("WEBVTT\n")  # another episode's
            tracks = any_video.tracks_beside(video)
        self.assertIn('src="videos/000003.en.vtt" default', tracks)
        self.assertNotIn("000004", tracks)


class FromALinkTests(unittest.TestCase):
    """A link no source knows, whose page plays a video, is fetched as a film or a show."""

    def setUp(self) -> None:
        looked = patch.object(posters, "poster_url", return_value=None)
        self.poster_url = looked.start()
        self.addCleanup(looked.stop)

    def test_an_adult_video_is_tagged_adult_and_looked_up_nowhere(self) -> None:
        crawler = AnyVideoCrawler(origin="https://x.example")
        crawler.novel_url = "https://x.example/film"
        with patch.object(any_video, "probe", return_value={**FILM, "adult": True}):
            crawler.read_novel_info()
        self.assertEqual(crawler.novel_tags, ["Movie", "Adult"])
        self.poster_url.assert_not_called()

    def test_a_films_poster_replaces_the_sites_thumbnail(self) -> None:
        self.poster_url.return_value = "https://images.example/poster"
        crawler = AnyVideoCrawler(origin="https://x.example")
        crawler.novel_url = "https://x.example/film"
        with patch.object(any_video, "probe", return_value=FILM):
            crawler.read_novel_info()
        self.poster_url.assert_called_once_with("A Film", False)
        self.assertEqual(crawler.novel_cover, "https://images.example/poster")

    def test_the_crawler_lists_a_film_as_one_episode_tagged_movie(self) -> None:
        crawler = AnyVideoCrawler(origin="https://x.example")
        crawler.novel_url = "https://x.example/film"
        with patch.object(any_video, "probe", return_value=FILM):
            crawler.read_novel_info()
        self.assertEqual((crawler.novel_title, crawler.novel_tags), ("A Film", ["Movie"]))
        self.assertEqual(
            [(c.title, c.url) for c in crawler.chapters], [("A Film", "https://x.example/film")]
        )
        chapter = crawler.chapters[0]
        crawler.download_chapter_body(chapter)
        self.assertEqual(chapter["video"], {"kind": "page", "url": "https://x.example/film"})

    def test_the_crawler_lists_a_show_by_its_episodes_tagged_tv_show(self) -> None:
        crawler = AnyVideoCrawler(origin="https://x.example")
        crawler.novel_url = "https://x.example/show"
        with patch.object(any_video, "probe", return_value=SHOW):
            crawler.read_novel_info()
        self.assertEqual(crawler.novel_tags, ["TV Show"])
        self.assertEqual([c.title for c in crawler.chapters], ["The Pilot", "Episode 2"])

    def test_a_channel_is_a_followed_show_even_with_one_upload(self) -> None:
        crawler = AnyVideoCrawler(origin="https://www.youtube.com")
        crawler.novel_url = "https://www.youtube.com/@maker"
        channel = {**SHOW, "videos": SHOW["videos"][:1], "channel": True}
        with patch.object(any_video, "probe", return_value=channel):
            crawler.read_novel_info()
        self.assertEqual(crawler.novel_tags, ["TV Show", "Channel"])
        self.assertEqual([c.title for c in crawler.chapters], ["The Pilot"])
        self.poster_url.assert_not_called()

    def test_a_channels_uploads_keep_their_numbers_when_one_is_taken_down(self) -> None:
        crawler = AnyVideoCrawler(origin="https://www.youtube.com")
        crawler.novel_url = "https://www.youtube.com/@maker"
        kept = {"https://y/1": 1, "https://y/2": 2, "https://y/3": 3}
        channel = {
            **SHOW,
            "channel": True,
            "videos": [  # 2 was taken down; 4 is new; 3 is listed twice
                {"title": "One", "url": "https://y/1"},
                {"title": "Three", "url": "https://y/3"},
                {"title": "Three", "url": "https://y/3"},
                {"title": "Four", "url": "https://y/4"},
            ],
        }
        library = SimpleNamespace(
            novels=SimpleNamespace(find_by_url=lambda url: SimpleNamespace(id="n")),
            chapters=SimpleNamespace(
                list=lambda novel_id: [SimpleNamespace(url=u, serial=n) for u, n in kept.items()]
            ),
        )
        with (
            patch.object(any_video, "probe", return_value=channel),
            patch("lncrawl.context.ctx", library),
        ):
            crawler.read_novel_info()
        self.assertEqual(
            [(c.id, c.title) for c in crawler.chapters], [(1, "One"), (3, "Three"), (4, "Four")]
        )

    def test_a_pasted_link_with_no_source_is_downloaded_when_its_page_plays_a_video(self) -> None:
        fixture = test_novel_repair.NovelRepairTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        ctx = fixture.ctx

        def no_source(domain):
            raise ServerError(404, "No crawler")

        ctx.sources.get_domain = lambda url: url.split("/")[2]
        ctx.sources.get_source = no_source
        found = {"https://x.example/film": FILM}
        with patch.object(any_video, "probe", side_effect=lambda url: found.get(url)):
            jobs = ctx.jobs.bulk_download(
                fixture.user, ["https://x.example/film", "https://x.example/words"]
            )
            self.assertEqual(
                [(j.type, j.extra) for j in jobs],
                [(JobType.FULL_NOVEL, {"url": "https://x.example/film", "video": True})],
            )
            with self.assertRaises(ServerError) as refused:
                ctx.jobs.bulk_download(fixture.user, ["https://x.example/words"])
        self.assertIn("no video was found on the page", str(refused.exception.extra))


if __name__ == "__main__":
    unittest.main()
