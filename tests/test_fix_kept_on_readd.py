"""Repro: a title/kind put right with novel_fix is undone when the own-video folder is added
again (importer._upsert_novel overwrites title and tags; keep_fixes is never applied there).

Expected: after re-adding, the title stays "Ben 10 (2005)" and the kind stays Anime.
Actual (bug): title back to "Show", tags back to ["TV Show"].
"""

from unittest.mock import patch

import test_own_videos as t

from lncrawl.services import novel_fix, own_videos


class FixLostOnReAdd(t.IntoTheLibraryTests):
    def test_fixed_title_and_kind_survive_readd(self) -> None:
        t.files(self.mine, "Show/S01E01.mp4", "Show/S01E02.mp4")
        own_videos.add(self.mine / "Show")
        novel_id = self.novel("Show").id
        with patch.object(novel_fix, "ctx", self.ctx), patch.object(novel_fix, "save_cover"):
            novel_fix.fix(novel_id, title="Ben 10 (2005)", kind="anime")
        t.files(self.mine, "Show/S01E03.mp4")
        own_videos.add(self.mine / "Show")
        novel = self.ctx.novels.get(novel_id)
        self.assertEqual((novel.title, novel.tags), ("Ben 10 (2005)", ["Anime"]))
