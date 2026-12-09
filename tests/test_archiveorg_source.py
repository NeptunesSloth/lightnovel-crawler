import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

from lncrawl.services import posters

SOURCE = Path(__file__).resolve().parents[1] / "sources" / "en" / "a" / "archiveorg.py"
spec = importlib.util.spec_from_file_location("archiveorg_source", SOURCE)
assert spec is not None and spec.loader is not None
archiveorg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(archiveorg)

# an item as the Archive's metadata API gives it: each upload, and the copies made of it
FILM = {
    "metadata": {
        "title": "A Festival",
        "description": "<p>Four <b>shorts</b>.</p>",
        "subject": "comedy;silent",
        "creator": "Someone",
    },
    "files": [
        {"name": "fest.mpeg", "format": "MPEG2", "source": "original", "size": "2814887940"},
        {"name": "fest.mp4", "format": "h.264", "source": "derivative", "original": "fest.mpeg"},
        {
            "name": "fest_512kb.mp4",
            "format": "512Kb MPEG4",
            "source": "derivative",
            "original": "fest.mpeg",
        },
        {
            "name": "fest.ogv",
            "format": "Ogg Video",
            "source": "derivative",
            "original": "fest.mpeg",
        },
        {"name": "fest.asr.srt", "format": "SubRip", "source": "original"},
    ],
}
SHOW = {
    "metadata": {"title": "A Serial", "subject": ["Adventure"], "collection": ["classic_tv"]},
    "files": [
        {"name": "Chapter 10.mp4", "format": "MPEG4", "source": "original", "title": "The End"},
        {"name": "Chapter 2.mp4", "format": "MPEG4", "source": "original"},
        {"name": "Chapter 1.avi", "format": "Cinepack", "source": "original"},
        {
            "name": "Chapter 1.mp4",
            "format": "h.264",
            "source": "derivative",
            "original": "Chapter 1.avi",
        },
        {
            "name": "Chapter 1_512kb.mp4",
            "format": "512Kb MPEG4",
            "source": "derivative",
            "original": "Chapter 1.avi",
        },
    ],
}


class InternetArchiveTests(unittest.TestCase):
    def setUp(self) -> None:
        looked = patch.object(posters, "poster_url", return_value=None)
        self.poster_url = looked.start()
        self.addCleanup(looked.stop)

    def test_a_poster_found_by_name_and_year_replaces_the_items_picture(self) -> None:
        self.poster_url.return_value = "https://images.example/poster"
        film = {**FILM, "metadata": {**FILM["metadata"], "year": "1931"}}
        crawler = self.crawler("https://archive.org/details/a-festival", film)
        crawler.read_novel_info()
        self.poster_url.assert_called_once_with("A Festival (1931)", False)
        self.assertEqual(crawler.novel_cover, "https://images.example/poster")

    def crawler(self, url: str, data: dict):
        crawler = archiveorg.InternetArchiveCrawler(origin="https://archive.org/")
        crawler.novel_url = url
        patcher = patch.object(crawler, "get_json", return_value=data)
        self.asked = patcher.start()
        self.addCleanup(patcher.stop)
        return crawler

    def test_the_best_copy_of_each_video_is_taken_once(self) -> None:
        self.assertEqual([f["name"] for f in archiveorg.videos_of(FILM["files"])], ["fest.mp4"])
        self.assertEqual(
            [f["name"] for f in archiveorg.videos_of(SHOW["files"])],
            ["Chapter 1.mp4", "Chapter 2.mp4", "Chapter 10.mp4"],  # in natural order
        )

    def test_an_item_with_one_video_is_a_film(self) -> None:
        crawler = self.crawler("https://archive.org/details/fest", FILM)
        crawler.read_novel_info()
        self.asked.assert_called_once_with("https://archive.org/metadata/fest")
        self.assertEqual(
            (crawler.novel_title, crawler.novel_synopsis), ("A Festival", "Four  shorts .")
        )
        self.assertEqual(crawler.novel_tags, ["Movie", "Comedy", "Silent"])
        self.assertEqual(crawler.novel_cover, "https://archive.org/services/img/fest")
        (chapter,) = crawler.chapters
        self.assertEqual(
            (chapter.title, chapter.url),
            ("A Festival", "https://archive.org/download/fest/fest.mp4"),
        )
        crawler.download_chapter_body(chapter)
        self.assertEqual(chapter["video"], {"url": "https://archive.org/download/fest/fest.mp4"})

    def test_an_item_with_several_is_a_show_of_episodes(self) -> None:
        crawler = self.crawler("https://archive.org/details/a-serial", SHOW)
        crawler.read_novel_info()
        self.assertEqual(crawler.novel_tags, ["TV Show", "Adventure"])
        self.assertEqual([c.title for c in crawler.chapters], ["Chapter 1", "Chapter 2", "The End"])
        self.assertEqual(
            crawler.chapters[0].url, "https://archive.org/download/a-serial/Chapter%201.mp4"
        )

    def test_a_film_with_menus_and_extras_is_the_film_alone(self) -> None:
        # a DVD rip: one disc gives the film and its menus, all from one ISO
        iso = {"source": "derivative", "format": "h.264", "original": "DISC.ISO"}
        dvd = {
            "metadata": {
                "title": "A Film (2007) DVD",
                "collection": ["dvdtray"],
                "subject": "dvdiso",
            },
            "files": [
                {
                    "name": "Front Cover.mp4",
                    "format": "MPEG4",
                    "source": "original",
                    "length": "15",
                },
                {"name": "DISC.mp4", "length": "5247.76", "size": "524859280", **iso},
                {"name": "DISC2.mp4", "length": "26.92", "size": "2532385", **iso},
                {"name": "DISC8.mp4", "length": "1308.62", "size": "128575389", **iso},
                {
                    "name": "Upscaled.mp4",
                    "format": "MPEG4",
                    "source": "original",
                    "length": "5290.56",
                    "size": "5918646442",
                },
                {
                    "name": "The History.mp4",
                    "format": "MPEG4",
                    "source": "original",
                    "length": "737.68",
                },
            ],
        }
        crawler = self.crawler("https://archive.org/details/a-film-dvd", dvd)
        crawler.read_novel_info()
        self.assertEqual(crawler.novel_tags[0], "Movie")
        # the longest, and of the copies near it, the Archive's own h.264
        self.assertEqual(
            [c.url for c in crawler.chapters], ["https://archive.org/download/a-film-dvd/DISC.mp4"]
        )

    def test_a_film_is_a_film_whatever_its_subjects_say_of_tv_or_series(self) -> None:
        film = {"name": "film.mp4", "format": "h.264", "source": "original", "length": "5300"}
        for subject in ("film series 1 of 6", "made for tv;sci-fi channel", "tv movie"):
            crawler = self.crawler(
                "https://archive.org/details/a-film",
                {
                    "metadata": {"title": "A Film", "subject": subject, "collection": ["dvdtray"]},
                    "files": [film],
                },
            )
            crawler.read_novel_info()
            self.assertEqual(crawler.novel_tags[0], "Movie", subject)

    def test_an_item_of_a_series_films_or_said_to_be_episodes_is_a_show(self) -> None:
        films = [
            {"name": f"part {n}.mp4", "format": "h.264", "source": "original", "length": "3300"}
            for n in (1, 2, 3)
        ]
        crawler = self.crawler(
            "https://archive.org/details/a-set",
            {"metadata": {"title": "The Mysteries", "subject": "film series"}, "files": films},
        )
        crawler.read_novel_info()
        self.assertEqual((crawler.novel_tags[0], len(crawler.chapters)), ("TV Show", 3))
        one = films[:1]
        for subject in ("tv series", "2 episodes;complete series", "mini-series"):
            crawler = self.crawler(
                "https://archive.org/details/a-show",
                {"metadata": {"subject": subject}, "files": one},
            )
            crawler.read_novel_info()
            self.assertEqual(crawler.novel_tags[0], "TV Show", subject)

    def test_an_item_with_no_video_and_a_link_that_is_no_item_say_so(self) -> None:
        with self.assertRaisesRegex(ValueError, "no video"):
            self.crawler(
                "https://archive.org/details/book", {"metadata": {}, "files": []}
            ).read_novel_info()
        with self.assertRaisesRegex(ValueError, "not an Internet Archive item"):
            self.crawler("https://archive.org/about", FILM).read_novel_info()

    def test_searching_stays_in_the_film_and_television_collections(self) -> None:
        crawler = self.crawler(
            "https://archive.org/",
            {"response": {"docs": [{"identifier": "fest", "title": "A Festival", "year": 1938}]}},
        )
        found = crawler.search_novel('night "of" the dead')
        asked = self.asked.call_args[0][0]
        self.assertIn("collection%3A%28feature_films+OR+classic_tv", asked)
        self.assertIn("title%3A%28%22night++of++the+dead%22%29", asked)
        self.assertEqual(
            found,
            [
                {
                    "title": "A Festival",
                    "url": "https://archive.org/details/fest",
                    "info": "1938",
                    "cover": "https://archive.org/services/img/fest",
                }
            ],
        )


if __name__ == "__main__":
    unittest.main()
