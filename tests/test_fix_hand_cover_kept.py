"""Repro: a cover chosen by hand (PUT /novel/{id}/cover -> extra.fixed.cover=True) is listed
by covers._stand_ins as a film "with no poster" when the picture is landscape, so "Fetch
covers" replaces it with the catalogue's poster (crawler.py honours has_own_cover; covers.py
and own_videos re-add do not).

Expected: a novel with extra["fixed"]["cover"] is never in the posters-to-fetch list.
Actual (bug): it is listed.
"""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

from PIL import Image
import sqlmodel as sq

from lncrawl.dao import Novel
from lncrawl.services import covers


class HandCover(unittest.TestCase):
    def test_hand_chosen_cover_is_kept(self) -> None:
        engine = sq.create_engine("sqlite://")
        sq.SQLModel.metadata.create_all(engine)
        with sq.Session(engine) as s:
            s.add(
                Novel(
                    id="n",
                    title="Night (1968)",
                    url="https://own/movie/night",
                    domain="own",
                    tags=["Movie"],
                    extra={"fixed": {"cover": True}},
                )
            )
            s.commit()
        with TemporaryDirectory() as temp:
            cover = Path(temp) / "novels/n/cover.jpg"
            cover.parent.mkdir(parents=True)
            Image.new("RGB", (1280, 720), "red").save(cover, "JPEG")  # the user's own picture
            fake = SimpleNamespace(
                db=SimpleNamespace(session=lambda: sq.Session(engine)),
                files=SimpleNamespace(resolve=lambda p: Path(temp) / p),
            )
            with mock.patch.object(covers, "ctx", fake):
                _, videos, _ = covers._stand_ins()
        self.assertEqual(videos, [])


if __name__ == "__main__":
    unittest.main()
