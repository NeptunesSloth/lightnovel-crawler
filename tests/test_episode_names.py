import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import sqlmodel as sq

from lncrawl.dao import Chapter, Novel, Volume
from lncrawl.services import episode_names

SEARCH = [
    {"show": {"id": 9, "name": "Ben 10: Omniverse", "premiered": "2012-09-22"}},
    {"show": {"id": 1, "name": "Ben 10", "premiered": "2016-04-10"}},
    {"show": {"id": 2, "name": "Ben 10", "premiered": "2005-12-27"}},
]
EPISODES = [
    {"season": 1, "number": 1, "name": "And Then There Were Ten"},
    {"season": 1, "number": 2, "name": "Washington B.C."},
    {"season": 2, "number": 1, "name": "Truth"},
]
SEASONS = [{"number": 1, "image": {"original": "https://img/s1.jpg"}}, {"number": 2, "image": None}]


class EpisodeNameTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = sq.create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        sq.SQLModel.metadata.create_all(self.engine)
        with sq.Session(self.engine) as s:
            s.add(Novel(id="n", title="Ben 10 (2005)", url="https://own/tv/ben-10", domain="own"))
            s.add(Volume(id="v1", novel_id="n", serial=1, title="Season 1"))
            s.add(Volume(id="v2", novel_id="n", serial=2, title="Season 2"))
            for serial, (vol, title) in enumerate(
                [
                    ("v1", "Season 1 Episode 1"),
                    ("v1", "Season 1 Episode 2: Named Already"),
                    ("v2", "Season 2 Episode 1"),
                    ("v2", "Special 1"),
                ],
                start=1,
            ):
                s.add(
                    Chapter(
                        id=f"c{serial}",
                        novel_id="n",
                        volume_id=vol,
                        serial=serial,
                        title=title,
                        url=f"u{serial}",
                        extra={},
                    )
                )
            s.commit()
        self.asked: list = []

        def get(url: str, signal: object = None) -> bytes:
            self.asked.append(url)
            if "/search/" in url:
                return json.dumps(SEARCH).encode()
            if url.endswith("/episodes"):
                return json.dumps(EPISODES).encode()
            if url.endswith("/seasons"):
                return json.dumps(SEASONS).encode()
            return b"picture"

        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        root = Path(self.dir.name)

        def save(path: str, content: bytes) -> None:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_bytes(content)

        def novel(novel_id: str) -> Novel:
            with sq.Session(self.engine) as s:
                return s.get(Novel, novel_id)  # type: ignore[return-value]

        fake = SimpleNamespace(
            db=SimpleNamespace(session=lambda: sq.Session(self.engine)),
            http=SimpleNamespace(get=get),
            novels=SimpleNamespace(get=novel),
            files=SimpleNamespace(save=save),
        )
        patcher = mock.patch.object(episode_names, "ctx", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = root

    def test_unnamed_episodes_get_names_by_season_and_number(self) -> None:
        got = episode_names.add("n")
        self.assertEqual(got, {"named": 2, "posters": 1})
        with sq.Session(self.engine) as s:
            titles = [c.title for c in s.exec(sq.select(Chapter).order_by(Chapter.serial)).all()]
        self.assertEqual(
            titles,
            [
                "Season 1 Episode 1: And Then There Were Ten",
                "Season 1 Episode 2: Named Already",
                "Season 2 Episode 1: Truth",
                "Special 1",
            ],
        )
        # the year picks the 2005 show among those of the same name
        self.assertTrue(any(u.endswith("/shows/2/episodes") for u in self.asked))
        self.assertEqual((self.root / "novels/n/seasons/1.jpg").read_bytes(), b"picture")

    def test_a_second_time_changes_nothing(self) -> None:
        episode_names.add("n")
        self.assertEqual(episode_names.add("n")["named"], 0)

    def test_an_unknown_show_is_said(self) -> None:
        with mock.patch.object(episode_names, "_get_json", return_value=[]):
            with self.assertRaises(ValueError):
                episode_names.add("n")


if __name__ == "__main__":
    unittest.main()
