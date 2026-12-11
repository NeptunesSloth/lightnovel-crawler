"""Repro: own_videos._placed reads a dashed number >= 100 as season*100+episode always, so a
long single-season anime numbered "Naruto - 099", "Naruto - 100", "Naruto - 101" gets
episodes 100/101 turned into (1, 0) and (1, 1) -- colliding with episode 1 / a bogus ep 0.

Expected: numbers 1, 99, 100, 101 in one run of episodes (no duplicate (season, number)).
Actual (bug): duplicate/odd placements.
"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_own_videos import files

from lncrawl.services import own_videos


class Dashed100(unittest.TestCase):
    def test_episode_numbers_past_99(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)
            names = [f"Naruto - {n:03} - Title {n}.mkv" for n in (1, 2, 99, 100, 101)]
            files(root / "Naruto", *names)
            (show,) = own_videos.plans(root / "Naruto")
            got = [(e.season, e.number, e.file.name[9:12]) for e in show.episodes]
        self.assertEqual([g[1] for g in got], [1, 2, 99, 100, 101], got)
