from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import sqlmodel as sq
import test_novel_repair

from lncrawl.dao import Chapter, Novel, Volume
from lncrawl.services import importer, library_videos, own_videos

MP4 = b"\0\0\0\x18ftypmp42" + b"v" * 4000


def files(root: Path, *names: str) -> None:
    for name in names:
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(MP4 + name.encode())


class WhatIsAtAPathTests(unittest.TestCase):
    """A film or a show is told from its files' names and folders."""

    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_one_video_is_a_film_named_from_its_file(self) -> None:
        files(self.root, "The.Big.Sleep.1946.1080p.BluRay.x264.mkv")
        film = own_videos.plan(self.root / "The.Big.Sleep.1946.1080p.BluRay.x264.mkv")
        self.assertEqual(
            (film.kind, film.title, len(film.episodes)), ("movie", "The Big Sleep 1946", 1)
        )

    def test_a_film_in_a_folder_with_its_sample_and_subtitles(self) -> None:
        files(self.root, "Night (1968)/night.mp4", "Night (1968)/sample.mp4")
        (self.root / "Night (1968)" / "night.en.srt").write_text(
            "1\n00:00:01,000 --> 00:00:02,000\nHi\n"
        )
        (self.root / "Night (1968)" / "poster.jpg").write_bytes(b"jpg")
        film = own_videos.plan(self.root / "Night (1968)")
        self.assertEqual((film.kind, film.title), ("movie", "Night (1968)"))
        self.assertEqual(film.episodes[0].file.name, "night.mp4")  # not the sample
        self.assertEqual([lang for lang, _ in film.episodes[0].subtitles], ["en"])
        self.assertEqual(film.cover, self.root / "Night (1968)" / "poster.jpg")

    def test_a_show_is_put_in_order_by_season_and_episode_however_it_is_named(self) -> None:
        files(
            self.root / "Show",
            "Season 2/Show - 2x01 - Back.mp4",
            "Season 1/Show.S01E10.The.End.720p.mkv",
            "Season 1/Show.S01E02.mkv",
            "Season 1/Show.S01E01.Pilot.mkv",
            "Specials/Behind the scenes.mp4",
        )
        show = own_videos.plan(self.root / "Show")
        self.assertEqual((show.kind, show.title, show.seasons), ("tv", "Show", [0, 1, 2]))
        self.assertEqual(
            [(e.season, e.number, e.title) for e in show.episodes],
            [
                (1, 1, "Season 1 Episode 1: Pilot"),
                (1, 2, "Season 1 Episode 2"),
                (1, 10, "Season 1 Episode 10: The End"),
                (2, 1, "Season 2 Episode 1: Back"),
                (0, 1, "Special 1"),
            ],
        )

    def test_episodes_with_no_numbers_go_by_their_names_in_natural_order(self) -> None:
        files(self.root / "Lectures", "Part 10.mp4", "Part 2.mp4", "Part 1.mp4")
        show = own_videos.plan(self.root / "Lectures")
        self.assertEqual(
            [e.file.name for e in show.episodes], ["Part 1.mp4", "Part 2.mp4", "Part 10.mp4"]
        )
        self.assertEqual([e.number for e in show.episodes], [1, 2, 3])

    def test_an_episode_never_takes_the_subtitles_of_one_named_like_it(self) -> None:
        files(self.root / "Show", "Episode 1.mp4", "Episode 10.mp4")
        (self.root / "Show" / "Episode 10.en.srt").write_text(
            "1\n00:00:01,000 --> 00:00:02,000\nTen\n"
        )
        (self.root / "Show" / "Episode 1.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nOne\n")
        show = own_videos.plan(self.root / "Show")
        first, tenth = show.episodes
        self.assertEqual([f.name for _, f in first.subtitles], ["Episode 1.srt"])
        self.assertEqual([f.name for _, f in tenth.subtitles], ["Episode 10.en.srt"])

    def test_a_film_with_its_extras_and_a_subs_folder_is_the_film(self) -> None:
        files(
            self.root / "Inception (2010)",
            "Inception.2010.1080p.mkv",
            "Featurettes/Making Of.mkv",
            "Sample/sample-clip.mkv",
        )
        (self.root / "Inception (2010)" / "Subs").mkdir()
        (self.root / "Inception (2010)" / "Subs" / "2_English.srt").write_text("1\n")
        (film,) = own_videos.plans(self.root / "Inception (2010)")
        self.assertEqual((film.kind, film.title), ("movie", "Inception (2010)"))
        self.assertEqual([e.file.name for e in film.episodes], ["Inception.2010.1080p.mkv"])
        self.assertEqual([lang for lang, _ in film.episodes[0].subtitles], ["en"])

    def test_a_folder_of_films_nested_deep_is_one_title_per_film(self) -> None:
        files(
            self.root / "Movies",
            "Action/Die Hard (1988)/Die.Hard.1988.mkv",
            "Action/Heat (1995)/Heat.mkv",
            "Old/Night (1968)/Disc 1/VIDEO/a.mkv",
            "Old/Night (1968)/Disc 2/VIDEO/b.mkv",
        )
        found = own_videos.plans(self.root / "Movies")
        self.assertEqual(
            [(t.kind, t.title, [e.title for e in t.episodes]) for t in found],
            [
                ("movie", "Die Hard (1988)", ["Die Hard (1988)"]),
                ("movie", "Heat (1995)", ["Heat (1995)"]),
                ("movie", "Night (1968)", ["Part 1", "Part 2"]),  # one film on two discs
            ],
        )
        with self.assertRaisesRegex(ValueError, "holds 3 films"):
            own_videos.plan(self.root / "Movies")

    def test_a_folder_of_shows_is_each_show_and_loose_episodes_are_named_by_their_files(
        self,
    ) -> None:
        files(
            self.root / "Shows",
            "Bleach TYBW/Season 1/Bleach.S01E01.mkv",
            "Bleach TYBW/Season 2/Bleach.S02E01.mkv",
            "Other Show/Other.Show.S01E01.mkv",
        )
        self.assertEqual(
            [(t.title, len(t.episodes)) for t in own_videos.plans(self.root / "Shows")],
            [("Bleach TYBW", 2), ("Other Show", 1)],
        )
        files(
            self.root / "Anime",
            "Bleach.Thousand-Year.Blood.War.S01E01.1080p.x264.BluRay.Hindi.Esubs.MoviesMod.org.mkv",
            "Bleach.Thousand-Year.Blood.War.S01E02.1080p.x264.BluRay.Hindi.Esubs.MoviesMod.org.mkv",
        )
        (show,) = own_videos.plans(self.root / "Anime")
        self.assertEqual(show.title, "Bleach Thousand-Year Blood War")
        self.assertEqual([e.title for e in show.episodes], ["Episode 1", "Episode 2"])

    def test_a_film_loose_beside_folders_of_films_is_named_by_its_file(self) -> None:
        files(self.root / "Movies", "Loose.Film.2001.1080p.mkv", "Heat (1995)/heat.mkv")
        self.assertEqual(
            sorted(t.title for t in own_videos.plans(self.root / "Movies")),
            ["Heat (1995)", "Loose Film 2001"],
        )

    def test_a_folder_of_a_series_films_is_each_film_not_one_or_a_show(self) -> None:
        films = (
            "Star.Wars.Episode.IV.A.New.Hope.1977.1080p.10Bit.Remasterd.BRRip.mkv",
            "Star.Wars.Episode.V.The.Empire.Strikes.Back.1980.1080p.10Bit.Remasterd.mkv",
            "Star Wars - Episode Vii - The Force Awakens 2015 1080p BluRay Hindi ESubs - MoviesMod.mkv",
        )
        files(self.root / "Movies" / "Star wars", *films)
        files(self.root / "Movies", "Fight.Club.1999.1080p.Hindi-English.MoviesFlixPro.in.mkv")
        expected = [
            "Fight Club 1999",
            "Star Wars - Episode Vii - The Force Awakens 2015",
            "Star Wars Episode IV A New Hope 1977",
            "Star Wars Episode V The Empire Strikes Back 1980",
        ]
        found = own_videos.plans(self.root / "Movies")
        self.assertEqual(sorted(t.title for t in found), expected)
        self.assertEqual({t.kind for t in found}, {"movie"})
        # the folder chosen itself: loose files named with their year are films too
        found = own_videos.plans(self.root / "Movies" / "Star wars")
        self.assertEqual(sorted(t.title for t in found), expected[1:])

    def test_a_show_in_named_season_folders_or_numbered_between_dashes(self) -> None:
        files(
            self.root / "Ben 10 Original Series",
            "Ben 10 Season 1/Ben 10 - 01 - And Then There Were 10.mkv",
            "Ben 10 Season 1/Ben 10 - 02 - Washington B.C..mkv",
            "Ben 10 Season 2/Ben 10 - 01 - Lucky Girl.mkv",
        )
        files(
            self.root / "Coded",
            "Ben 10 - 101 - And Then There Were 10.mkv",
            "Ben 10 - 201 - Lucky Girl.mkv",
        )
        files(
            self.root / "Ben 10 Classic",
            "Ben.10.2005.S01.1080p.WEB-DL/Ben.10.2005.S01E01.1080p.mkv",
            "Ben.10.2005.S02.1080p.WEB-DL/Ben.10.2005.S02E01.1080p.mkv",
        )
        (show,) = own_videos.plans(self.root / "Ben 10 Original Series")
        self.assertEqual(
            (show.kind, show.title, [(e.season, e.number, e.title) for e in show.episodes]),
            (
                "tv",
                "Ben 10 Original Series",
                [
                    (1, 1, "Season 1 Episode 1: And Then There Were 10"),
                    (1, 2, "Season 1 Episode 2: Washington B C"),
                    (2, 1, "Season 2 Episode 1: Lucky Girl"),
                ],
            ),
        )
        (coded,) = own_videos.plans(self.root / "Coded")  # "101": season 1, episode 1
        self.assertEqual([(e.season, e.number) for e in coded.episodes], [(1, 1), (2, 1)])
        (pack,) = own_videos.plans(self.root / "Ben 10 Classic")  # season packs, not the show
        self.assertEqual((pack.title, pack.seasons), ("Ben 10 Classic", [1, 2]))

    def test_what_cannot_be_added_says_why(self) -> None:
        files(self.root, "notes.txt")
        with self.assertRaisesRegex(ValueError, "not a video"):
            own_videos.plan(self.root / "notes.txt")
        (self.root / "Empty").mkdir()
        with self.assertRaisesRegex(ValueError, "No videos were found"):
            own_videos.plan(self.root / "Empty")


class IntoTheLibraryTests(unittest.TestCase):
    """A film or a show added is watched like an anime, and carried by the library ZIP."""

    def setUp(self) -> None:
        fixture = test_novel_repair.NovelRepairTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.ctx = fixture.ctx
        self.ctx.tags = SimpleNamespace(insert=MagicMock())
        for module in (importer, own_videos, library_videos):
            fixture.stack.enter_context(patch.object(module, "ctx", self.ctx))
        self.root = Path(self.ctx.config.app.app_dir)
        self.mine = self.root / "my videos"
        self.poster = fixture.stack.enter_context(
            patch.object(own_videos.posters, "fetch", return_value=None)
        )
        self.names = fixture.stack.enter_context(
            patch.object(own_videos.episode_names, "add", return_value={})
        )

    def novel(self, title: str) -> Novel:
        with self.ctx.db.session() as sess:
            return sess.exec(sq.select(Novel).where(Novel.title == title)).one()

    def test_a_film_with_no_poster_beside_it_gets_the_catalogues(self) -> None:
        files(self.mine, "Night (1999).mp4")
        self.poster.return_value = b"poster"
        own_videos.add(self.mine / "Night (1999).mp4")
        self.poster.assert_called_once()
        self.assertEqual(self.poster.call_args.args[:2], ("Night (1999)", False))
        cover = self.ctx.files.resolve(self.novel("Night (1999)").cover_file)
        self.assertEqual(cover.read_bytes(), b"poster")

    def test_originals_are_deleted_once_the_library_has_them(self) -> None:
        files(self.mine, "Show/S01E01.mp4", "Show/S01E02.mkv", "Show/S01E03.mp4")
        (self.mine / "Show" / "S01E01.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n")

        def into_mp4(source: Path, target: Path, signal) -> None:
            target.write_bytes(b"converted")

        def place(source: Path, target: Path, signal, moved, here: bool) -> None:
            if source.name == "S01E03.mp4":
                raise OSError("the drive went away")
            return placed(source, target, signal, moved, here)

        placed = own_videos._place
        with (
            patch.object(own_videos, "_into_mp4", into_mp4),
            patch.object(own_videos, "_place", place),
        ):
            stats = own_videos.add(self.mine / "Show", delete_originals=True)
        self.assertEqual(stats.failed, 1)
        left = sorted(f.name for f in (self.mine / "Show").iterdir())
        # the one that failed stays, and so do the subtitles
        self.assertEqual(left, ["S01E01.srt", "S01E03.mp4"])
        folder = self.root / "novels" / self.novel("Show").id / "videos"
        self.assertEqual((folder / "000001.mp4").read_bytes(), MP4 + b"Show/S01E01.mp4")
        self.assertEqual((folder / "000002.mp4").read_bytes(), b"converted")

    def test_a_better_copy_replaces_the_one_here_before_its_original_goes(self) -> None:
        def into_mp4(source: Path, target: Path, signal) -> None:
            converted.append(source.name)
            target.write_bytes(b"from " + source.read_bytes())

        converted: list = []
        film = self.mine / "Night (1968).mkv"
        files(self.mine, film.name)
        with patch.object(own_videos, "_into_mp4", into_mp4):
            own_videos.add(film)
            own_videos.add(film)  # the same one again: not converted again
            self.assertEqual(len(converted), 1)
            stored = self.root / "novels" / self.novel("Night (1968)").id / "videos" / "000001.mp4"
            stored.write_bytes(b"another film, from a run that was stopped")
            own_videos.add(film)
            self.assertEqual(len(converted), 2)
            film.write_bytes(b"the restored version")
            own_videos.add(film, delete_originals=True)
        self.assertFalse(film.exists())
        self.assertEqual(stored.read_bytes(), b"from the restored version")

    def test_originals_stay_unless_asked(self) -> None:
        files(self.mine, "Night.mp4")
        own_videos.add(self.mine / "Night.mp4")
        self.assertTrue((self.mine / "Night.mp4").is_file())

    def test_a_poster_beside_the_film_wins(self) -> None:
        files(self.mine, "Night/Night.mp4")
        (self.mine / "Night" / "poster.jpg").write_bytes(b"mine")
        own_videos.add(self.mine / "Night")
        self.poster.assert_not_called()
        cover = self.ctx.files.resolve(self.novel("Night").cover_file)
        self.assertEqual(cover.read_bytes(), b"mine")

    def test_a_film_is_one_video_to_watch_tagged_as_a_movie(self) -> None:
        files(self.mine, "Night.mp4")
        (self.mine / "Night.srt").write_text("1\n00:00:01,000 --> 00:00:02,500\nHello\n")
        stats = own_videos.add(self.mine / "Night.mp4")
        self.assertEqual((stats.novels, stats.chapters, stats.failed), (1, 1, 0))
        self.assertEqual(stats.size_read, stats.size)
        novel = self.novel("Night")
        self.assertEqual((novel.tags, novel.domain), (["Movie"], "videos.local"))
        folder = self.root / "novels" / novel.id / "videos"
        self.assertEqual(
            (folder / "000001.mp4").read_bytes(), (self.mine / "Night.mp4").read_bytes()
        )
        # on the library's own drive it is the same file under a second name, not a copy
        self.assertTrue((folder / "000001.mp4").samefile(self.mine / "Night.mp4"))
        subtitles = (folder / "000001.und.vtt").read_text()
        self.assertTrue(subtitles.startswith("WEBVTT"))
        self.assertIn("00:00:01.000 --> 00:00:02.500", subtitles)
        with self.ctx.db.session() as sess:
            (chapter,) = sess.exec(sq.select(Chapter).where(Chapter.novel_id == novel.id)).all()
        self.assertTrue(chapter.is_done)
        body = self.ctx.files.load_text(chapter.content_file)
        self.assertIn('src="videos/000001.mp4"', body)
        self.assertIn('src="videos/000001.und.vtt"', body)

    def test_a_show_has_its_seasons_and_added_again_takes_the_new_episode(self) -> None:
        files(
            self.mine / "Show", "Season 1/S01E01.mp4", "Season 1/S01E02.mp4", "Season 2/S02E01.mp4"
        )
        first = own_videos.add(self.mine / "Show")
        self.assertEqual((first.novels, first.chapters), (1, 3))
        novel = self.novel("Show")
        self.assertEqual(novel.tags, ["TV Show"])
        with self.ctx.db.session() as sess:
            seasons = sess.exec(
                sq.select(Volume).where(Volume.novel_id == novel.id).order_by(Volume.serial)
            ).all()
        self.assertEqual([s.title for s in seasons], ["Season 1", "Season 2"])
        self.names.assert_called_once()  # its episode names are looked up once it is in
        self.assertEqual(self.names.call_args.args[0], novel.id)

        files(self.mine / "Show", "Season 2/S02E02.mp4")
        again = own_videos.add(self.mine / "Show")
        self.assertEqual((again.novels, again.updated, again.chapters), (0, 1, 1))
        with self.ctx.db.session() as sess:
            rows = sess.exec(
                sq.select(Chapter).where(Chapter.novel_id == novel.id).order_by(Chapter.serial)
            ).all()
        self.assertEqual(
            [r.title for r in rows],
            [f"Season {s} Episode {e}" for s, e in ((1, 1), (1, 2), (2, 1), (2, 2))],
        )
        self.assertTrue(all(r.is_done for r in rows))

    def test_a_video_that_cannot_be_made_an_mp4_is_named_and_the_rest_come_in(self) -> None:
        files(self.mine / "Mixed", "Episode 1.mp4", "Episode 2.mkv")
        with patch.object(own_videos, "_into_mp4", side_effect=ValueError("no ffmpeg here")):
            stats = own_videos.add(self.mine / "Mixed")
        self.assertEqual((stats.chapters, stats.failed), (1, 1))
        (report,) = stats.fail_report()
        self.assertEqual(
            (report["said"], report["examples"]), ("no ffmpeg here", ["Episode 2.mkv"])
        )
        with self.ctx.db.session() as sess:
            rows = sess.exec(
                sq.select(Chapter)
                .where(Chapter.novel_id == self.novel("Mixed").id)
                .order_by(Chapter.serial)
            ).all()
        self.assertEqual([r.is_done for r in rows], [True, False])  # listed, to add again later

    def test_a_folder_of_films_is_added_as_each_film(self) -> None:
        files(self.mine / "Films", "Night (1968)/night.mp4", "Heat (1995)/heat.mp4")
        stats = own_videos.add(self.mine / "Films")
        self.assertEqual((stats.novels, stats.chapters, stats.failed), (2, 2, 0))
        self.assertEqual(self.novel("Heat (1995)").tags, ["Movie"])
        self.assertEqual(self.novel("Night (1968)").tags, ["Movie"])

    def test_the_same_folder_asked_for_twice_at_once_is_one_import(self) -> None:
        import threading
        import time

        from lncrawl.services.jobs import service as jobs_service

        files(self.mine / "Films", "Night (1968)/night.mp4")
        made = jobs_service.JobService._create

        def slow(service, *args, **kwargs):
            time.sleep(0.3)  # long enough for the other click to look before this is made
            return made(service, *args, **kwargs)

        jobs = []
        with (
            patch.object(jobs_service.JobService, "_create", slow),
            patch.object(jobs_service, "ctx", self.ctx),
        ):
            asked = [
                threading.Thread(
                    target=lambda: jobs.append(
                        self.ctx.jobs.import_archive(
                            SimpleNamespace(id="user", role=None),
                            archive_file=str(self.mine / "Films"),
                            archive_name="Films",
                            keep_archive=True,
                        )
                    )
                )
                for _ in range(2)
            ]
            for thread in asked:
                thread.start()
            for thread in asked:
                thread.join()
        self.assertEqual(len({job.id for job in jobs}), 1)

    def test_a_film_made_meanwhile_by_another_import_is_that_film_not_a_crash(self) -> None:
        files(self.mine, "Night.mp4")
        own_videos.add(self.mine / "Night.mp4")
        found = self.ctx.novels.find_by_url
        calls = []

        def not_yet(url):  # the other import made it just after this one looked
            calls.append(url)
            return None if len(calls) == 1 else found(url)

        with patch.object(self.ctx.novels, "find_by_url", not_yet):
            stats = own_videos.add(self.mine / "Night.mp4")
        self.assertEqual((stats.novels, stats.updated, stats.failed), (0, 1, 0))

    def test_what_was_added_goes_in_the_library_zip_as_a_series(self) -> None:
        files(self.mine / "Show", "S01E01.mp4", "S01E02.mp4")
        own_videos.add(self.mine / "Show")
        found = [s for s in library_videos.collect_series() if s.title == "Show"]
        self.assertEqual(len(found), 1)
        self.assertEqual(sorted(f.name for f in found[0].files), ["000001.mp4", "000002.mp4"])
        self.assertTrue(found[0].complete)


if __name__ == "__main__":
    unittest.main()
