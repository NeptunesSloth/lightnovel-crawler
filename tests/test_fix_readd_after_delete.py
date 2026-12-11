"""Repro: after adding a show with delete_originals=True, adding the next episode later
(the folder now holds only the new file) overwrites episode 1's video in the library.

Expected: S01E03 becomes serial 3; 000001.mp4 still holds S01E01.
Actual (bug): enumerate(found.episodes, start=1) gives S01E03 serial 1 -> 000001.mp4 replaced.
"""

import unittest

import test_own_videos as t

from lncrawl.services import own_videos


class ReAddAfterDelete(t.IntoTheLibraryTests):
    def test_new_episode_does_not_replace_episode_one(self) -> None:
        t.files(self.mine, "Show/S01E01.mp4", "Show/S01E02.mp4")
        own_videos.add(self.mine / "Show", delete_originals=True)
        self.assertEqual(list((self.mine / "Show").iterdir()), [])
        t.files(self.mine, "Show/S01E03-longer-name.mp4")
        own_videos.add(self.mine / "Show", delete_originals=True)
        folder = self.root / "novels" / self.novel("Show").id / "videos"
        self.assertEqual((folder / "000001.mp4").read_bytes(), t.MP4 + b"Show/S01E01.mp4")
        self.assertEqual(len(self.chapters()), 3, "episode 3 should be a third chapter")

    def test_same_size_new_episode_is_not_deleted_unkept(self) -> None:
        t.files(self.mine, "Show/S01E01.mp4")
        own_videos.add(self.mine / "Show", delete_originals=True)
        t.files(self.mine, "Show/S01E02.mp4")  # same size as S01E01
        own_videos.add(self.mine / "Show", delete_originals=True)
        folder = self.root / "novels" / self.novel("Show").id / "videos"
        kept = sorted(f.read_bytes()[-15:] for f in folder.glob("*.mp4"))
        gone = not (self.mine / "Show" / "S01E02.mp4").exists()
        self.assertIn(b"Show/S01E02.mp4", kept, f"original deleted={gone}, library has {kept}")

    def chapters(self):
        import sqlmodel as sq

        from lncrawl.dao import Chapter

        with self.ctx.db.session() as sess:
            q = sq.select(Chapter).where(Chapter.novel_id == self.novel("Show").id)
            return [c.title for c in sess.exec(q).all()]


del t.IntoTheLibraryTests, t.WhatIsAtAPathTests
if __name__ == "__main__":
    unittest.main()
