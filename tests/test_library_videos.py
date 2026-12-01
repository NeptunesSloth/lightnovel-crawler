import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import zipfile

import sqlmodel as sq
import test_novel_repair

from lncrawl.dao import Chapter, Novel
from lncrawl.services import importer, library_books, library_videos
from lncrawl.services.library_export import VideoSeries, build_library_zip

MP4 = b"\0\0\0\x18ftypmp42" + b"v" * 4000


def player(serial: int) -> str:
    return (
        f'<p><video controls preload="metadata" src="videos/{serial:06}.mp4">'
        f'<track kind="subtitles" srclang="en" label="English" '
        f'src="videos/{serial:06}.en.vtt" default></video></p>'
    )


def series_in(folder: Path, title: str = "Frieren", episodes: int = 2, **more) -> VideoSeries:
    """A series kept in ``folder`` as the library keeps one."""
    folder.mkdir(parents=True)
    files = []
    listed = []
    for serial in range(1, episodes + 1):
        video = folder / f"{serial:06}.mp4"
        video.write_bytes(MP4)
        subtitles = folder / f"{serial:06}.en.vtt"
        subtitles.write_text("WEBVTT\n", encoding="utf-8")
        files += [subtitles, video]
        listed.append(
            {
                "serial": serial,
                "title": f"Episode {serial}",
                "url": f"https://anime.example/{title}/ep-{serial}",
                "volume": 1,
                "body": player(serial),
            }
        )
    manifest = {
        "format": "lncrawl-video-series",
        "version": 1,
        "title": title,
        "url": f"https://anime.example/{title}",
        "tags": ["Anime"],
        "volumes": [{"serial": 1, "title": "Season 1"}],
        "episodes": listed,
    }
    values = dict(
        novel_id=title,
        title=title,
        manifest=manifest,
        files=files,
        size=sum(file.stat().st_size for file in files),
        tags=["Anime"],
        complete=True,
    )
    values.update(more)
    return VideoSeries(**values)


def ebook(text: str) -> bytes:
    from io import BytesIO

    output = BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("chapter.xhtml", text)
    return output.getvalue()


class SeriesInTheZipTests(unittest.TestCase):
    """An anime or a film goes into the library ZIP as its videos, not as an e-book."""

    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        book = self.root / "data" / "novels" / "read" / "artifacts" / "A Novel.epub"
        book.parent.mkdir(parents=True)
        book.write_bytes(ebook("a story"))
        # the e-book an earlier version made of the series: players, no video
        stale = self.root / "data" / "novels" / "Frieren" / "artifacts" / "Frieren.epub"
        stale.parent.mkdir(parents=True)
        stale.write_bytes(ebook("players"))
        self.series = series_in(self.root / "kept" / "Frieren")

    def zip(self, **options) -> zipfile.ZipFile:
        output = self.root / f"out-{len(list(self.root.glob('out-*')))}.zip"
        self.count = build_library_zip(self.root / "data", output, series=[self.series], **options)
        archive = zipfile.ZipFile(output)
        self.addCleanup(archive.close)
        return archive

    def test_a_series_is_a_folder_of_its_videos_and_what_says_what_they_are(self) -> None:
        archive = self.zip()
        self.assertEqual(self.count, 2)  # the novel and the series; not the series' e-book
        names = set(archive.namelist())
        self.assertEqual(
            {name for name in names if name.startswith("videos/")},
            {
                f"videos/Frieren/{name}"
                for name in (
                    "000001.mp4",
                    "000001.en.vtt",
                    "000002.mp4",
                    "000002.en.vtt",
                    "series.json",
                    "watch.html",
                )
            },
        )
        self.assertEqual({n for n in names if n.startswith("books/")}, {"books/A Novel.epub"})
        self.assertEqual(archive.read("videos/Frieren/000002.mp4"), MP4)
        said = json.loads(archive.read("videos/Frieren/series.json"))
        self.assertEqual([e["serial"] for e in said["episodes"]], [1, 2])
        # watched from the folder it was extracted to: the files are beside the page
        self.assertIn('src="000001.mp4"', archive.read("videos/Frieren/watch.html").decode())
        self.assertIn("videos/Frieren/watch.html", archive.read("index.html").decode())

    def test_videos_can_be_left_out_or_be_all_there_is(self) -> None:
        books_only = self.zip(video="exclude")
        self.assertEqual(self.count, 1)
        # left out, and still no e-book of players in its place
        self.assertEqual({n for n in books_only.namelist() if "/" in n}, {"books/A Novel.epub"})
        only = self.zip(video="only")
        self.assertEqual(self.count, 1)
        self.assertFalse([n for n in only.namelist() if n.startswith("books/")])
        self.assertIn("videos/Frieren/000001.mp4", only.namelist())

    def test_only_the_kinds_asked_for_go_in(self) -> None:
        manga = self.root / "data" / "novels" / "drawn" / "artifacts" / "A Manga.cbz"
        manga.parent.mkdir(parents=True)
        manga.write_bytes(ebook("pages"))
        self.series.tags = ["TV Show"]
        only_books = self.zip(kinds={"novel", "manga"})
        self.assertEqual(
            {n for n in only_books.namelist() if "/" in n},
            {"books/A Novel.epub", "books/A Manga.cbz"},
        )
        shows = self.zip(kinds={"tv"})
        self.assertEqual(self.count, 1)
        self.assertIn("videos/Frieren/series.json", shows.namelist())
        self.zip(kinds={"anime", "movie"})  # it is a TV show: neither
        self.assertEqual(self.count, 0)

    def test_only_the_titles_chosen_go_in(self) -> None:
        archive = self.zip(only_ids={"read"})
        self.assertEqual({n for n in archive.namelist() if "/" in n}, {"books/A Novel.epub"})
        archive = self.zip(only_ids={"Frieren"})
        self.assertEqual(self.count, 1)
        self.assertFalse([n for n in archive.namelist() if n.startswith("books/")])

    def test_a_series_counts_as_one_title_of_a_part(self) -> None:
        parts = []
        count = build_library_zip(
            self.root / "data",
            self.root / "unused.zip",
            series=[self.series],
            per_part=1,
            part_path=lambda i, n: self.root / f"part-{i}-of-{n}.zip",
            written=parts,
        )
        self.assertEqual(
            (count, [p.name for p in parts]), (2, ["part-1-of-2.zip", "part-2-of-2.zip"])
        )
        with zipfile.ZipFile(parts[1]) as archive:  # by title: "A Novel", then "Frieren"
            self.assertIn("videos/Frieren/series.json", archive.namelist())

    def test_a_partly_downloaded_series_is_left_out_of_a_complete_only_zip(self) -> None:
        self.series.complete = False
        left_out = []
        self.zip(full_length=lambda novel_id, url: None, left_out=left_out)
        self.assertEqual(self.count, 0)
        self.assertIn("Frieren", left_out)


class SeriesOfTheLibraryTests(unittest.TestCase):
    """The library's own series, found, zipped and imported again."""

    def setUp(self) -> None:
        fixture = test_novel_repair.NovelRepairTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.ctx = fixture.ctx
        self.ctx.tags = SimpleNamespace(insert=MagicMock())
        for module in (importer, library_books, library_videos):
            fixture.stack.enter_context(patch.object(module, "ctx", self.ctx))
        self.root = Path(self.ctx.config.app.app_dir)
        # the fixture's novel, as an anime: episodes 1 and 2 of 4 are downloaded
        for serial in (1, 2):
            video = self.ctx.files.resolve(f"novels/novel/videos/{serial:06}.mp4")
            video.parent.mkdir(parents=True, exist_ok=True)
            video.write_bytes(MP4)
            video.with_name(f"{serial:06}.en.vtt").write_text("WEBVTT\n", encoding="utf-8")
            self.ctx.files.save_text(f"novels/novel/chapters/{serial:06}.zst", player(serial))

    def test_no_e_book_is_made_of_a_series(self) -> None:
        self.assertEqual(library_books.novels_needing_books(False), [])
        (self.root / "novels" / "novel" / "videos" / "000001.mp4").unlink()
        (self.root / "novels" / "novel" / "videos" / "000002.mp4").unlink()
        self.assertEqual(
            [novel["id"] for novel in library_books.novels_needing_books(False)], ["novel"]
        )

    def test_the_series_found_lists_every_episode_and_takes_those_that_are_here(self) -> None:
        (series,) = library_videos.collect_series()
        self.assertEqual(series.title, "Test Novel")
        self.assertFalse(series.complete)  # 2 of 4
        self.assertEqual([e["serial"] for e in series.manifest["episodes"]], [1, 2, 3, 4])
        self.assertEqual(
            [bool(e["body"]) for e in series.manifest["episodes"]], [True, True, False, False]
        )
        self.assertEqual(
            sorted(file.name for file in series.files),
            ["000001.en.vtt", "000001.mp4", "000002.en.vtt", "000002.mp4"],
        )

    def import_zip(self, series: VideoSeries) -> importer.ImportStats:
        output = self.root / "carried.zip"
        build_library_zip(self.root / "nothing", output, series=[series])
        return importer.import_archive(output, "carried.zip")

    def test_a_series_from_a_zip_is_a_series_to_watch_again(self) -> None:
        series = series_in(self.root / "elsewhere" / "Frieren")
        series.manifest["episodes"].append(
            {
                "serial": 3,
                "title": "Episode 3",
                "url": "https://anime.example/Frieren/ep-3",
                "body": None,
            }
        )
        stats = self.import_zip(series)
        self.assertEqual((stats.novels, stats.updated, stats.chapters, stats.failed), (1, 0, 2, 0))
        self.assertEqual((stats.books, stats.read), (1, 1))
        self.assertEqual(stats.size_read, stats.size)
        with self.ctx.db.session() as sess:
            novel = sess.exec(sq.select(Novel).where(Novel.title == "Frieren")).one()
            rows = sess.exec(
                sq.select(Chapter).where(Chapter.novel_id == novel.id).order_by(Chapter.serial)
            ).all()
        self.assertEqual(novel.url, "https://anime.example/Frieren")
        self.assertEqual(novel.tags, ["Anime"])  # what the Reader knows an anime by
        self.assertEqual([row.is_done for row in rows], [True, True, False])
        self.assertEqual(rows[0].url, "https://anime.example/Frieren/ep-1")
        folder = self.root / "novels" / novel.id / "videos"
        self.assertEqual((folder / "000002.mp4").read_bytes(), MP4)
        self.assertTrue((folder / "000002.en.vtt").is_file())
        self.assertEqual(self.ctx.files.load_text(rows[1].content_file), player(2))
        # no e-book is filed for it, and none is wanted of it
        self.assertFalse((self.root / "novels" / novel.id / "artifacts").exists())

        again = self.import_zip(series)  # the same ZIP again: the same series, not a second
        self.assertEqual((again.novels, again.updated, again.chapters), (0, 1, 0))

    def test_a_region_coded_subtitle_goes_with_its_episode(self) -> None:
        # as yt-dlp names an English (US) track the page grabber fetched
        self.ctx.files.resolve("novels/novel/videos/000001.en-US.vtt").write_text(
            "WEBVTT\n", encoding="utf-8"
        )
        (series,) = library_videos.collect_series()
        self.assertIn("000001.en-US.vtt", [file.name for file in series.files])

    def test_only_an_episodes_own_files_are_taken_from_a_series_folder(self) -> None:
        series = series_in(self.root / "elsewhere" / "Frieren", episodes=1)
        stray = self.root / "elsewhere" / "run-me.mp4.exe"
        stray.write_bytes(b"no")
        series.files.append(stray)
        self.import_zip(series)
        with self.ctx.db.session() as sess:
            novel = sess.exec(sq.select(Novel).where(Novel.title == "Frieren")).one()
        folder = self.root / "novels" / novel.id / "videos"
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["000001.en.vtt", "000001.mp4"])


if __name__ == "__main__":
    unittest.main()
