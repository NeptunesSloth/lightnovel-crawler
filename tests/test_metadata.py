"""Details for films, shows and anime: matched by name, kept with the title, episodes named."""

import json
from types import SimpleNamespace
from typing import Any, Dict
import unittest
from unittest.mock import patch

import sqlmodel as sq
import test_novel_repair

from lncrawl.dao import Chapter, Novel
from lncrawl.services import metadata, posters

SERIES = {
    "meta": {
        "name": "Sea Show",
        "releaseInfo": "2011–2019",
        "imdbRating": "8.4",
        "runtime": "50 min",
        "genres": ["Drama"],
        "cast": ["A Actor", "B Actor"],
        "writer": ["C Writer"],
        "description": "<b>Boats</b>, mostly.",
        "background": "https://img.example/bg.jpg",
        "videos": [
            {"season": 0, "episode": 1, "name": "Preview"},
            {"season": 1, "episode": 2, "name": "Storm", "overview": "It rains."},
            {"season": 1, "episode": 1, "name": "Harbour", "overview": "They leave."},
            {"season": 2, "episode": 1, "name": "Ice", "overview": "It freezes."},
        ],
    }
}
KITSU_SEARCH = {
    "data": [
        {"id": "9", "attributes": {"canonicalTitle": "Other Show", "startDate": "2001-01-01"}},
        {
            "id": "1",
            "attributes": {
                "canonicalTitle": "Space Cowboys",
                "titles": {"ja_jp": "x"},
                "slug": "space-cowboys",
                "startDate": "1998-04-03",
                "averageRating": "82.28",
                "episodeLength": 25,
                "ageRatingGuide": "17+",
                "synopsis": "Bounty hunters.",
                "coverImage": {},
            },
            "relationships": {"genres": {"data": [{"type": "genres", "id": "g1"}]}},
        },
    ],
    "included": [{"type": "genres", "id": "g1", "attributes": {"name": "Sci-Fi"}}],
}
KITSU_EPISODES = {
    "data": [
        {"attributes": {"number": 1, "canonicalTitle": "Asteroid Blues", "synopsis": "Spike."}}
    ],
    "links": {},
}


class MetadataTests(unittest.TestCase):
    def setUp(self) -> None:
        fixture = test_novel_repair.NovelRepairTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.ctx = fixture.ctx
        self.asked: Dict[str, Any] = {}

        def get(url: str, signal: Any = None) -> bytes:
            self.asked[url] = True
            if url.endswith("bg.jpg"):
                return b"JPEG"
            if "cinemeta" in url and "/meta/" in url:
                return json.dumps(SERIES).encode()
            if "/episodes" in url:
                return json.dumps(KITSU_EPISODES).encode()
            if "kitsu" in url:
                return json.dumps(KITSU_SEARCH).encode()
            raise AssertionError(url)

        self.ctx.http = SimpleNamespace(get=get)
        fixture.stack.enter_context(patch.object(metadata, "ctx", self.ctx))
        fixture.stack.enter_context(patch.object(posters, "imdb_id", return_value="tt1"))
        with self.ctx.db.session() as sess:
            novel = sess.get(Novel, "novel")
            assert novel is not None
            novel.title, novel.tags, novel.synopsis = "Sea Show", ["TV Show"], ""
            sess.add(novel)
            for chapter in sess.exec(sq.select(Chapter)).all():
                chapter.title = f"Episode {chapter.serial}"
                sess.add(chapter)
            sess.commit()

    def chapters(self) -> Dict[int, Chapter]:
        with self.ctx.db.session() as sess:
            return {c.serial: c for c in sess.exec(sq.select(Chapter)).all()}

    def test_a_show_gets_its_details_and_episode_names(self) -> None:
        done = metadata.apply("novel")
        self.assertEqual((done["found"], done["source"], done["named"]), (True, "IMDb", 3))
        novel = self.ctx.novels.get("novel")
        meta = novel.extra["meta"]
        self.assertEqual(
            (meta["year"], meta["rating"], meta["cast"], meta["writer"], meta["backdrop"]),
            ("2011–2019", "8.4/10", ["A Actor", "B Actor"], "C Writer", True),
        )
        self.assertEqual(novel.synopsis, "Boats, mostly.")  # it had none
        self.assertTrue(self.ctx.files.exists("novels/novel/backdrop.jpg"))
        chapters = self.chapters()
        # one season in the library, two in the catalogue: numbered straight through
        self.assertEqual(chapters[1].title, "Episode 1: Harbour")
        self.assertEqual(chapters[2].extra.get("overview"), "It rains.")
        self.assertEqual(chapters[3].title, "Episode 3: Ice")
        self.assertEqual(chapters[4].title, "Episode 4")
        self.assertFalse(metadata.wanted(novel))  # not looked up again

    def test_an_anime_from_kitsu(self) -> None:
        with self.ctx.db.session() as sess:
            novel = sess.get(Novel, "novel")
            assert novel is not None
            novel.title, novel.tags = "Space Cowboys (1998)", ["Anime"]
            sess.add(novel)
            sess.commit()
        done = metadata.apply("novel")
        self.assertEqual((done["source"], done["named"]), ("Kitsu", 1))
        meta = self.ctx.novels.get("novel").extra["meta"]
        self.assertEqual(
            (meta["rating"], meta["genres"], meta["age"]), ("8.2/10", ["Sci-Fi"], "17+")
        )
        self.assertEqual(self.chapters()[1].title, "Episode 1: Asteroid Blues")

    def test_not_found_is_looked_for_again_only_much_later(self) -> None:
        with patch.object(posters, "imdb_id", return_value=None):
            self.assertFalse(metadata.apply("novel")["found"])
        novel = self.ctx.novels.get("novel")
        self.assertFalse(metadata.wanted(novel))
        later = novel.extra["meta"]["checked"] + (metadata.RETRY_DAYS + 1) * 86400
        self.assertTrue(metadata.wanted(novel, later))

    def test_novels_and_manga_are_left_alone(self) -> None:
        novel = Novel(title="A Book", url="https://x/b", domain="x", tags=["Fantasy"])
        self.assertFalse(metadata.wanted(novel))


if __name__ == "__main__":
    unittest.main()
