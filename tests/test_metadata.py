"""Details for films, shows and anime: matched as Plex matches, kept with the title."""

import io
import json
from types import SimpleNamespace
from typing import Any, Dict, List
import unittest
from unittest.mock import patch

from PIL import Image
import sqlmodel as sq
import test_novel_repair

from lncrawl.dao import Chapter, Novel
from lncrawl.services import metadata


def _jpeg(width: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, width // 2), "navy").save(out, "JPEG")
    return out.getvalue()


SEARCH = {
    "metas": [
        {"id": "tt9", "name": "Sea Show Revisited", "releaseInfo": "2020"},
        {"id": "tt1", "name": "The Sea Show", "releaseInfo": "2011–2019", "poster": "p1"},
        {"id": "tt2", "name": "Sea Show", "releaseInfo": "1990"},
    ]
}
SERIES = {
    "meta": {
        "name": "Sea Show",
        "releaseInfo": "2011–2019",
        "imdbRating": "8.4",
        "runtime": "50 min",
        "genres": ["Drama"],
        "cast": ["A Actor", "Judith O&apos;Dea"],
        "writer": ["C Writer"],
        "description": "<b>Boats</b>, mostly.",
        "background": "https://img.example/bg.jpg",
        "videos": [
            {"season": 0, "episode": 1, "name": "Preview"},
            {"season": 1, "episode": 2, "name": "Storm", "overview": "It rains."},
            {
                "season": 1,
                "episode": 1,
                "name": "Harbour",
                "overview": "They leave.",
                "thumbnail": "https://img.example/e1.jpg",
            },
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
                "canonicalTitle": "Uchuu Cowboys",
                "titles": {"en": "Space Cowboys"},
                "startDate": "1998-04-03",
            },
        },
    ]
}
KITSU_ANIME = {
    "data": {
        "id": "1",
        "attributes": {
            "slug": "space-cowboys",
            "startDate": "1998-04-03",
            "averageRating": "82.28",
            "episodeLength": 25,
            "ageRatingGuide": "17+",
            "synopsis": "Bounty hunters.",
            "coverImage": {},
        },
    },
    "included": [{"type": "genres", "id": "g1", "attributes": {"name": "Sci-Fi"}}],
}


def _episodes(names: List[str]) -> Dict[str, Any]:
    return {
        "data": [
            {"attributes": {"number": n, "canonicalTitle": name, "synopsis": "S."}}
            for n, name in enumerate(names, start=1)
        ],
        "links": {},
    }


class MetadataTests(unittest.TestCase):
    def setUp(self) -> None:
        fixture = test_novel_repair.NovelRepairTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.ctx = fixture.ctx
        self.pages: Dict[str, Any] = {
            "catalog/series/top/search=Sea%20Show": SEARCH,
            "catalog/movie/top/search=Sea%20Show": {"metas": []},
            "meta/series/tt1.json": SERIES,
            "anime?filter%5Btext%5D=Space%20Cowboys": KITSU_SEARCH,
            "anime/1?include=genres": KITSU_ANIME,
            "anime/1/media-relationships": {
                "included": [{"type": "anime", "id": "2", "attributes": {"subtype": "TV"}}]
            },
            "anime/2/media-relationships": {"included": []},
            "anime/1/episodes": _episodes(["Asteroid Blues", "Stray Dog"]),
            "anime/2/episodes": _episodes(["Second Start"]),
        }

        def get(url: str, signal: Any = None) -> bytes:
            if url.endswith("e1.jpg"):
                return _jpeg(780)
            if url.endswith("bg.jpg"):
                return b"JPEG"
            for part, page in self.pages.items():
                if part in url:
                    return json.dumps(page).encode()
            raise AssertionError(url)

        self.ctx.http = SimpleNamespace(get=get)
        fixture.stack.enter_context(patch.object(metadata, "ctx", self.ctx))
        self.rename("Sea Show (2011)", ["TV Show"])
        with self.ctx.db.session() as sess:
            for chapter in sess.exec(sq.select(Chapter)).all():
                chapter.title = f"Episode {chapter.serial}"
                if chapter.serial == 2:
                    chapter.title = "Sea.Show.S01E02.1080p.WEB"  # named as its file was
                sess.add(chapter)
            sess.commit()

    def rename(self, title: str, tags: List[str]) -> None:
        with self.ctx.db.session() as sess:
            novel = sess.get(Novel, "novel")
            assert novel is not None
            novel.title, novel.tags, novel.synopsis = title, tags, ""
            sess.add(novel)
            sess.commit()

    def chapters(self) -> Dict[int, Chapter]:
        with self.ctx.db.session() as sess:
            return {c.serial: c for c in sess.exec(sq.select(Chapter)).all()}

    def test_matched_as_plex_matches(self) -> None:
        # "The Sea Show" of 2011 fits "Sea Show (2011)" best: not the one of 1990
        found = metadata.matches("novel")
        self.assertEqual(found[0]["id"], "series/tt1")
        self.assertGreaterEqual(float(found[0]["score"]), metadata.GOOD_MATCH)
        self.assertLess(float(found[1]["score"]), metadata.GOOD_MATCH)

    def test_a_show_gets_its_details_episode_names_and_pictures(self) -> None:
        done = metadata.apply("novel")
        self.assertEqual((done["source"], done["named"], done["pictured"]), ("IMDb", 3, 1))
        novel = self.ctx.novels.get("novel")
        meta = novel.extra["meta"]
        self.assertEqual(
            (meta["rating"], meta["cast"], meta["backdrop"]),
            ("8.4/10", ["A Actor", "Judith O'Dea"], True),
        )
        self.assertEqual(novel.synopsis, "Boats, mostly.")
        chapters = self.chapters()
        # one season in the library, two in the catalogue: numbered straight through
        self.assertEqual(chapters[1].title, "Episode 1: Harbour")
        self.assertEqual(chapters[2].title, "Episode 2: Storm")  # its file's name replaced
        self.assertEqual(chapters[3].title, "Episode 3: Ice")
        self.assertEqual(chapters[4].title, "Episode 4")
        self.assertTrue(chapters[1].extra["thumb"])
        thumb = self.ctx.files.resolve(metadata.thumb_file("novel", 1))
        with Image.open(thumb) as picture:
            self.assertEqual(picture.width, metadata.THUMB_WIDTH)
        self.assertFalse(metadata.wanted(novel))

    def test_an_anime_and_its_sequel_season(self) -> None:
        self.rename("Space Cowboys", ["Anime"])
        done = metadata.apply("novel")
        self.assertEqual((done["source"], done["named"]), ("Kitsu", 3))
        meta = self.ctx.novels.get("novel").extra["meta"]
        self.assertEqual(
            (meta["rating"], meta["genres"], meta["age"]), ("8.2/10", ["Sci-Fi"], "17+")
        )
        titles = [c.title for _, c in sorted(self.chapters().items())]
        self.assertEqual(
            titles[:3],
            ["Episode 1: Asteroid Blues", "Episode 2: Stray Dog", "Episode 3: Second Start"],
        )

    def test_the_match_chosen_is_kept(self) -> None:
        metadata.apply("novel", source="IMDb", ref="series/tt1")
        self.pages["catalog/series/top/search=Sea%20Show"] = {"metas": []}  # not searched again
        self.assertTrue(metadata.apply("novel")["found"])

    def test_nothing_alike_is_not_taken(self) -> None:
        self.rename("Sea Show Of Somewhere Else", ["TV Show"])
        self.pages["catalog/series/top/search=Sea%20Show%20Of%20Somewhere%20Else"] = SEARCH
        self.pages["catalog/movie/top/search=Sea%20Show%20Of%20Somewhere%20Else"] = {"metas": []}
        self.assertFalse(metadata.apply("novel")["found"])
        novel = self.ctx.novels.get("novel")
        later = novel.extra["meta"]["checked"] + (metadata.RETRY_DAYS + 1) * 86400
        self.assertFalse(metadata.wanted(novel))
        self.assertTrue(metadata.wanted(novel, later))

    def test_novels_and_manga_are_left_alone(self) -> None:
        novel = Novel(title="A Book", url="https://x/b", domain="x", tags=["Fantasy"])
        self.assertFalse(metadata.wanted(novel))


if __name__ == "__main__":
    unittest.main()
