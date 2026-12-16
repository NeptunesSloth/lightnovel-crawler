"""Grab everything: each step runs, one failing does not stop the rest, queued ones are skipped."""

from types import SimpleNamespace
from typing import Any, Dict, List
import unittest
from unittest import mock

from lncrawl.services import grab_all, metadata, podcasts


class GrabAllTests(unittest.TestCase):
    def run_grab(self, update: Any = lambda: "") -> Dict[str, Any]:
        queued: List[List[str]] = []
        plan = {
            "items": [
                {"id": "a", "url": "https://a.com/1"},
                {"id": "b", "url": "https://b.com/2"},  # already downloading
                {"id": "c", "url": "https://c.com/3"},  # its site is being downloaded
            ],
            "hours": 10,
            "bytes": 2 * 1024**3,
            "too_big": 1,
        }
        looked: List[str] = []

        def fetch(user_id: str, url: str) -> None:
            looked.append(url)
            if "gone" in url:
                raise ValueError("This channel does not exist")

        fake = SimpleNamespace(
            jobs=SimpleNamespace(bulk_download=lambda user, urls: queued.append(urls) or [1]),
            crawler=SimpleNamespace(fetch_novel=fetch),
        )
        channels = ["https://www.youtube.com/@one", "https://www.youtube.com/@gone"]
        with (
            mock.patch.multiple(
                grab_all,
                ctx=fake,
                _shows_unnamed=lambda: ["s1", "s2"],
                _channels=lambda: channels,
            ),
            mock.patch.object(grab_all.ytdlp_update, "update", update),
            mock.patch.multiple(
                grab_all.covers, find=lambda: {"count": 3}, start=lambda user_id: {}
            ),
            mock.patch.object(
                grab_all.episode_names, "add", side_effect=[{"named": 4}, ValueError("unknown")]
            ),
            mock.patch.object(grab_all.deploy_plan, "plan", return_value=plan),
            mock.patch.object(
                grab_all.unfinished, "_kept_by_downloads", return_value=({"b"}, set(), {"c.com"})
            ),
            mock.patch.object(grab_all.offline, "is_on", return_value=False),
            mock.patch.object(podcasts, "refresh", return_value={"got": 5, "failed": 1, "new": 5}),
            mock.patch.object(podcasts, "_followed", return_value=["https://e.com/feed"]),
            mock.patch.object(grab_all.time, "sleep"),
            mock.patch.object(metadata, "titles_wanting", return_value=["m1", "m2"]),
            mock.patch.object(metadata, "apply", side_effect=[{"found": True}, {"found": False}]),
        ):
            grab_all._run(SimpleNamespace(id="u"))  # type: ignore[arg-type]
        state = grab_all.status()
        state["queued"] = queued
        state["looked"] = looked
        return state

    def test_every_step(self) -> None:
        state = self.run_grab()
        steps = state["steps"]
        self.assertEqual(steps["ytdlp"], "Up to date.")
        self.assertEqual(steps["covers"], "Fetching 3 in the background.")
        self.assertEqual(steps["names"], "4 episode(s) named in 2 show(s); 1 not found on TVmaze.")
        self.assertEqual(steps["podcasts"], "5 new episode(s) downloaded; 1 could not be.")
        self.assertEqual(
            state["looked"], ["https://www.youtube.com/@one", "https://www.youtube.com/@gone"]
        )
        self.assertEqual(
            steps["channels"],
            "1 channel(s) looked at; new uploads download next; 1 could not be reached.",
        )
        self.assertEqual(
            steps["details"],
            "Details for 1 of 2 title(s); 1 not found (rename them in Fix details).",
        )
        self.assertEqual(state["queued"], [["https://a.com/1"]])
        self.assertIn("1 title(s) queued", steps["downloads"])
        self.assertIn("1 left out for want of room", steps["downloads"])

    def test_a_failing_step_does_not_stop_the_rest(self) -> None:
        def broken() -> str:
            raise OSError("no route to host")

        state = self.run_grab(update=broken)
        self.assertTrue(state["steps"]["ytdlp"].startswith("Failed: no route to host"))
        self.assertEqual(state["queued"], [["https://a.com/1"]])

    def test_not_in_offline_mode(self) -> None:
        with mock.patch.object(grab_all.offline, "is_on", return_value=True):
            with self.assertRaises(ValueError):
                grab_all.start(SimpleNamespace(id="u"))  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
