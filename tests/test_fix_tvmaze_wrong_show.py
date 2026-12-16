"""Repro: episode_names._show falls back to TVmaze's first fuzzy hit when no show has the
title's name, so a home-video "show" gets another show's episode names (and posters).

Expected: "Family Trip" with only "Ben 10: Omniverse" found -> ValueError, nothing renamed.
Actual (bug): episodes renamed after Ben 10: Omniverse.
"""

from unittest import mock

import sqlmodel as sq
import test_episode_names as t

from lncrawl.dao import Chapter, Novel
from lncrawl.services import episode_names


class WrongShow(t.EpisodeNameTests):
    def test_unrelated_show_is_not_used(self) -> None:
        with sq.Session(self.engine) as s:
            n = s.get(Novel, "n")
            n.title = "Family Trip"
            s.add(n)
            s.commit()
        real = episode_names._get_json
        hits = [{"show": {"id": 9, "name": "Ben 10: Omniverse", "premiered": "2012-09-22"}}]
        fake = lambda url, sig: hits if "/search/" in url else real(url, sig)  # noqa: E731
        with mock.patch.object(episode_names, "_get_json", fake):
            try:
                episode_names.add("n")
            except ValueError:
                pass
        with sq.Session(self.engine) as s:
            titles = [c.title for c in s.exec(sq.select(Chapter).order_by(Chapter.serial))]
        self.assertEqual(titles[0], "Season 1 Episode 1")
