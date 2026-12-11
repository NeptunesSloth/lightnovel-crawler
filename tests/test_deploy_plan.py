"""Planning a deployment pack: whole unfinished titles, in turn by kind, to the time and room."""

from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import List
import unittest
from unittest import mock

import sqlmodel as sq
from test_library_merge import _library

from lncrawl.dao import Chapter, Novel
from lncrawl.services import deploy_plan


class DeployPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.engine = _library(folder)
        self.addCleanup(self.engine.dispose)
        fake = SimpleNamespace(
            db=SimpleNamespace(session=lambda: sq.Session(self.engine)),
            config=SimpleNamespace(app=SimpleNamespace(app_dir=str(folder))),
        )
        patcher = mock.patch.object(deploy_plan, "ctx", fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def add(
        self,
        novel_id: str,
        total: int,
        done: int,
        tags: List[str] = [],
        manga: bool = False,
        rank: int = 0,
        url: str = "",
    ) -> None:
        with sq.Session(self.engine) as s:
            s.add(
                Novel(
                    id=novel_id,
                    title=novel_id,
                    url=url or f"https://e.com/{novel_id}",
                    domain="e.com",
                    tags=tags,
                    manga=manga,
                    extra={"rank": rank} if rank else {},
                )
            )
            for serial in range(1, total + 1):
                s.add(
                    Chapter(
                        id=f"{novel_id}-{serial}",
                        novel_id=novel_id,
                        serial=serial,
                        title=f"{serial}",
                        url=f"https://e.com/{novel_id}/{serial}",
                        is_done=serial <= done,
                        extra={},
                    )
                )
            s.commit()

    def test_mixes_kinds_and_puts_what_is_read_first(self) -> None:
        self.add("done", 3, 3)  # fully here: not in the plan
        self.add("n-top", 10, 0, rank=1)
        self.add("n-reading", 10, 2, rank=50)
        self.add("anime", 12, 0, tags=["Anime"])
        self.add("manga", 20, 0, manga=True)
        self.add("adult", 5, 0, tags=["Anime", "Hentai"])
        self.add("local", 5, 0, tags=["Movie"], url="file:///videos/x.mp4")
        extra = {"reader_state": {"pos": {"n-reading": {"serial": 2}}}}
        plan = deploy_plan.plan(6, 2, ["novel", "manga", "anime"], 1000, user_extra=extra)
        ids = [item["id"] for item in plan["items"]]
        self.assertEqual(ids, ["n-reading", "manga", "anime", "n-top"])
        reading = plan["items"][0]
        self.assertEqual(reading["missing"], 8)
        self.assertEqual(reading["hours"], round(8 * 12 / 60, 1))
        self.assertEqual(plan["by_kind"]["anime"], round(12 * 24 / 60, 1))

        with_adult = deploy_plan.plan(6, 2, ["anime"], 1000, adult=True)
        self.assertIn("adult", [item["id"] for item in with_adult["items"]])

    def test_stops_at_the_time_wanted(self) -> None:
        for n in range(5):
            self.add(f"show{n}", 10, 0, tags=["TV Show"])  # 7.5 hours each
        plan = deploy_plan.plan(0.1, 3, ["tv"], 1000)  # 9 hours wanted
        self.assertEqual(len(plan["items"]), 2)

    def test_leaves_out_what_does_not_fit(self) -> None:
        self.add("big", 10, 0, tags=["Movie"])  # 20 GB
        self.add("small", 1, 0, tags=["Movie"])  # 2 GB
        plan = deploy_plan.plan(6, 2, ["movie"], 5)
        self.assertEqual([item["id"] for item in plan["items"]], ["small"])
        self.assertEqual(plan["too_big"], 1)

    def test_needs_a_kind_and_a_time(self) -> None:
        with self.assertRaises(ValueError):
            deploy_plan.plan(6, 2, [], 10)
        with self.assertRaises(ValueError):
            deploy_plan.plan(0, 2, ["novel"], 10)


if __name__ == "__main__":
    unittest.main()
