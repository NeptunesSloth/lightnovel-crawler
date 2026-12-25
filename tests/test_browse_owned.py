"""Browsing a site says which of its titles the library has, from it or from another."""

import unittest
from unittest.mock import patch

import test_novel_repair

from lncrawl.dao import Chapter, Novel
from lncrawl.services import browse


class OwnedTests(unittest.TestCase):
    def setUp(self) -> None:
        fixture = test_novel_repair.NovelRepairTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.ctx = fixture.ctx
        fixture.stack.enter_context(patch.object(browse, "ctx", self.ctx))

    def add(self, title: str, domain: str, done: int, total: int, **more: object) -> None:
        url = f"https://{domain}/{title}"
        with self.ctx.db.session() as sess:
            novel = Novel(title=title, domain=domain, url=url, **more)
            sess.add(novel)
            sess.flush()
            for serial in range(1, total + 1):
                sess.add(
                    Chapter(
                        novel_id=novel.id,
                        serial=serial,
                        title=f"{serial}",
                        url=f"{url}/{serial}",
                        is_done=serial <= done,
                    )
                )
            sess.commit()

    def have(self, title: str, kind: str = "manga", url: str = "https://dex.org/x") -> object:
        return browse._owned([{"title": title, "url": url}], kind)[0]["have"]

    def test_the_same_title_from_another_site_is_owned(self) -> None:
        self.add("Solo Leveling", "weeb.com", 2, 3, manga=True, extra={"alt_titles": ["俺だけ"]})
        there = {"done": 2, "total": 3, "elsewhere": "weeb.com"}
        self.assertEqual(self.have("Solo-Leveling!"), there)
        self.assertEqual(self.have("俺だけ"), there)
        self.assertIsNone(self.have("Solo Leveling: Ragnarok"))
        self.assertIsNone(self.have("★"))  # a title of no letters is like no other
        self.assertIsNone(self.have("Solo Leveling", "novels"))  # the novel is another thing

    def test_this_sites_own_copy_comes_first_then_the_fullest(self) -> None:
        self.add("Berserk", "dex.org", 1, 3, manga=True)
        self.add("Berserk", "weeb.com", 2, 3, manga=True)
        self.add("Berserk", "fire.com", 3, 3, manga=True)
        self.add("Berserk", "show.com", 1, 1, tags=["Anime"])
        mine = self.have("Berserk", url="https://dex.org/Berserk")
        self.assertEqual(mine, {"done": 1, "total": 3, "elsewhere": ""})
        self.assertEqual(self.have("Berserk"), {"done": 3, "total": 3, "elsewhere": "fire.com"})
        self.assertEqual(
            self.have("Berserk", "anime"), {"done": 1, "total": 1, "elsewhere": "show.com"}
        )


if __name__ == "__main__":
    unittest.main()
