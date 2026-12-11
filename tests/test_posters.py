import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Dict, List
import unittest
from unittest.mock import patch

from PIL import Image

from lncrawl.services import posters

BEN_10 = {
    "metas": [
        {"name": "Ben 10", "releaseInfo": "2016–2021", "imdb_id": "tt6148376"},
        {"name": "Ben 10", "releaseInfo": "2005–2008", "imdb_id": "tt0760437"},
        {"name": "Ben 10: Alien Force", "releaseInfo": "2008–2010", "imdb_id": "tt1192169"},
    ]
}


class LookUpTests(unittest.TestCase):
    """A poster is found by name, and by year when the name has one."""

    def lookup(self, title: str, show: bool, answer: Dict[str, List[dict]]) -> List[str]:
        asked: List[str] = []

        def get(url: str, signal=None) -> bytes:
            asked.append(url)
            return json.dumps(answer).encode()

        with patch.object(posters, "ctx", SimpleNamespace(http=SimpleNamespace(get=get))):
            found = posters.poster_url(title, show)
        return asked + [str(found)]

    def test_the_year_picks_the_right_one_of_two_shows_of_one_name(self) -> None:
        asked, found = self.lookup("Ben 10 (2005)", True, BEN_10)
        self.assertIn("/catalog/series/top/search=Ben%2010.json", asked)
        self.assertEqual(found, posters.POSTER.format(id="tt0760437"))

    def test_punctuation_does_not_matter(self) -> None:
        _, found = self.lookup("Ben 10 Alien Force (2008)", True, BEN_10)
        self.assertEqual(found, posters.POSTER.format(id="tt1192169"))

    def test_only_the_same_name_is_taken(self) -> None:
        _, found = self.lookup("Ben", True, BEN_10)
        self.assertEqual(found, "None")

    def test_a_wrong_year_is_no_match(self) -> None:
        _, found = self.lookup("Ben 10 (1999)", True, BEN_10)
        self.assertEqual(found, "None")

    def test_no_answer_is_no_poster(self) -> None:
        def get(url: str, signal=None) -> bytes:
            raise OSError("offline")

        with patch.object(posters, "ctx", SimpleNamespace(http=SimpleNamespace(get=get))):
            self.assertIsNone(posters.poster_url("Ben 10", True))
            self.assertIsNone(posters.fetch("Ben 10", True))


class WantsPosterTests(unittest.TestCase):
    """Which covers are not posters: none, a still from the video, a site's thumbnail."""

    def cover(self, folder: Path, size: tuple) -> Path:
        file = folder / f"{size[0]}x{size[1]}.jpg"
        Image.new("RGB", size, (200, 30, 30)).save(file)
        return file

    def test_covers(self) -> None:
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            self.assertIs(posters.wants_poster(["Movie"], folder / "none.jpg"), False)
            self.assertIs(posters.wants_poster(["TV Show"], self.cover(folder, (600, 900))), True)
            self.assertIs(posters.wants_poster(["Movie"], self.cover(folder, (1280, 720))), False)
            # a real poster stays; other titles and adult videos are never looked up
            self.assertIsNone(posters.wants_poster(["Movie"], self.cover(folder, (680, 1000))))
            self.assertIsNone(posters.wants_poster(["Anime"], folder / "none.jpg"))
            self.assertIsNone(posters.wants_poster(["Movie", "Adult"], folder / "none.jpg"))


if __name__ == "__main__":
    unittest.main()
