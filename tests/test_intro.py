import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest import mock

from lncrawl.services import intro


def _levels(seed: int, steps: int) -> list:
    rng = random.Random(seed)
    return [rng.uniform(3, 8) for _ in range(steps)]


class IntroTests(unittest.TestCase):
    def setUp(self) -> None:
        song = _levels(0, 160)  # 40 s at a quarter second a step
        self.first = _levels(1, 120) + song + _levels(2, 240)  # intro at 30 s
        self.second = _levels(3, 40) + song + _levels(4, 240)  # intro at 10 s

    def test_the_same_song_is_found_in_both(self) -> None:
        found = intro.match(self.first, self.second)
        assert found is not None
        start_a, start_b, length = found
        self.assertAlmostEqual(start_a, 30, delta=1)
        self.assertAlmostEqual(start_b, 10, delta=1)
        self.assertAlmostEqual(length, 40, delta=1.5)

    def test_louder_or_quieter_is_still_the_same_song(self) -> None:
        quieter = [level - 0.5 for level in self.second]
        self.assertIsNotNone(intro.match(self.first, quieter))

    def test_nothing_alike_is_no_intro(self) -> None:
        self.assertIsNone(intro.match(_levels(5, 600), _levels(6, 600)))

    def test_silence_is_not_an_intro(self) -> None:
        self.assertIsNone(intro.match([0.0] * 400, [0.0] * 400))

    def test_found_once_and_kept_for_both_episodes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            show = Path(folder)
            videos = {1: show / "000001.mp4", 2: show / "000002.mp4"}
            heard = {videos[1]: self.first, videos[2]: self.second}
            with mock.patch.object(intro, "loudness", side_effect=heard.__getitem__) as listen:
                first = intro.find(show, videos, 1)
                second = intro.find(show, videos, 2)
            self.assertEqual(listen.call_count, 2)  # the second came from what was kept
            assert first is not None and second is not None
            self.assertAlmostEqual(first[0], 30, delta=1)
            self.assertAlmostEqual(second[0], 10, delta=1)
            self.assertEqual(set(json.loads((show / intro.FILE).read_text())), {"1", "2"})

    def test_a_show_of_one_episode_has_nothing_to_compare(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(intro.find(Path(folder), {1: Path(folder) / "1.mp4"}, 1))


if __name__ == "__main__":
    unittest.main()
