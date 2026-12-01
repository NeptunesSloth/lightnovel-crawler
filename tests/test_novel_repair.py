from concurrent.futures import Future
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from lncrawl.core import Crawler
from lncrawl.dao import Chapter, Job, Novel, User, Volume
from lncrawl.enums import JobPriority, JobStatus, JobType
from lncrawl.exceptions import AbortedException
from lncrawl.server.api.jobs import router as jobs_router
from lncrawl.server.api.novels import router
from lncrawl.server.security import ensure_user
from lncrawl.services.artifacts import ArtifactService
from lncrawl.services.binder.service import BinderService
from lncrawl.services.chapters import ChapterService
from lncrawl.services.crawler import CrawlerService
from lncrawl.services.file import FileService
from lncrawl.services.images import ChapterImageService
from lncrawl.services.jobs.service import JobService
from lncrawl.services.novels import NovelService
from lncrawl.services.scheduler.handlers import run_job
from lncrawl.services.scheduler.handlers.export_source import ExportStalledError
from lncrawl.services.scheduler.workers import DownloadWorkers
from lncrawl.services.volumes import VolumeService
from lncrawl.utils.chapter_content import NOVELFIRE_LOGIN_NOTICE


def _sqlite_pragmas(connection, _record) -> None:
    cursor = connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA busy_timeout=15000")
    cursor.close()


class NovelRepairTests(unittest.TestCase):
    def test_export_stall_is_reported_as_failure_not_retried_in_fresh_pools(self) -> None:
        with patch(
            "lncrawl.services.scheduler.handlers.export_source._download_novel",
            side_effect=ExportStalledError("No downloads completed; resume checkpoint retained"),
        ):
            job = self.export_novel()
        self.assertEqual(job.status, JobStatus.FAILED)
        self.assertIn("resume checkpoint retained", job.error)
        self.assertNotIn("Traceback", job.error)
        self.assertIn("stall_diagnostics", job.extra)
        self.assertTrue(self.ctx.files.exists(job.extra["stall_diagnostics"]))
        diagnostic = self.client.get(f"/api/job/{job.id}/stall-diagnostics")
        self.assertEqual(diagnostic.status_code, 200)
        self.assertIn("no local variable values", diagnostic.text)
        other_user = User(id="other-user", email="other@example.com", password="test-only")
        self.client.app.dependency_overrides[ensure_user] = lambda: other_user
        self.assertEqual(self.client.get(f"/api/job/{job.id}/stall-diagnostics").status_code, 403)
        self.client.app.dependency_overrides[ensure_user] = lambda: self.user
        self.assertEqual(job.extra["urls"], ["https://novelfire.net/book/example"])
        self.source.taskman.init_executor.assert_called_once()

    def export_novel(self, discover: bool = False, check_discovery: bool = True, **options) -> Job:
        with self.ctx.db.session() as session:
            novel = session.get(Novel, "novel")
            novel.synopsis = "A known novel."
            session.add(novel)
            session.commit()

        def submit(function, *args, **kwargs):
            future = Future()
            try:
                future.set_result(function(*args, **kwargs))
            except Exception as error:
                future.set_exception(error)
            return future

        self.source.taskman = SimpleNamespace(
            init_executor=MagicMock(), use_limiter=MagicMock(), submit_task=submit
        )
        self.ctx.sources.get_source = MagicMock(
            return_value=SimpleNamespace(url="https://novelfire.net/")
        )
        url = "https://novelfire.net/book/example"
        data = {"domain": "novelfire.net", "retries": 0, "dedupe": False, "auto_tune": False}
        data.update(options)
        if not discover:
            data["urls"] = [url]
        job = self.ctx.jobs._create(self.user, JobType.EXPORT_SOURCE, data)
        module = "lncrawl.services.scheduler.handlers.export_source"
        with (
            patch(f"{module}.ctx", self.ctx),
            patch(f"{module}._copy_to_desktop", return_value=None),
            patch(f"{module}.ExportSourceHandler._notify_finish"),
            patch.object(self.ctx.crawler, "discover_novels", return_value=[url]) as discovery,
        ):
            run_job(job, Event())
            if check_discovery:
                self.assertEqual(discovery.call_count, int(discover))
        return self.ctx.jobs.get(job.id)

    def test_a_check_for_new_chapters_reads_each_chapter_list_again_once(self) -> None:
        read = []
        fetch = self.ctx.crawler.fetch_novel

        def counted(user_id, url, *args, **kwargs):
            read.append(url)
            return fetch(user_id, url, *args, **kwargs)

        with patch.object(self.ctx.crawler, "fetch_novel", side_effect=counted):
            self.export_novel(library_only=True)  # the list is here: not read again
            self.assertEqual(read, [])
            self.export_novel(library_only=True, refresh_lists=True)
        self.assertEqual(read, ["https://novelfire.net/book/example"])  # once, not per pass

    def test_a_site_that_ranks_its_novels_is_downloaded_from_its_ranking(self) -> None:
        url = "https://novelfire.net/book/example"
        walked = []

        def popular():
            # the ranking writes the address another way than the library has it
            for found in (
                "https://www.novelfire.net/book/example/",
                "https://novelfire.net/book/less-popular",
            ):
                walked.append(found)
                yield found

        self.source.can_rank = True
        self.source.popular = popular
        job = self.export_novel(discover=True, check_discovery=False, limit=1)
        self.assertEqual(job.extra["urls"], [url])  # the top 1, not a search's first
        self.assertEqual(len(walked), 1)  # a limit stops reading the ranking
        self.assertEqual(job.extra.get("discovered"), 1)

    def test_a_download_resumed_from_before_rankings_is_put_in_ranking_order(self) -> None:
        url = "https://novelfire.net/book/example"
        other = "https://novelfire.net/book/unranked"
        self.source.can_rank = True
        self.source.popular = lambda: iter(["https://novelfire.net/book/top", url + "/"])
        self.stack.enter_context(patch("lncrawl.services.ranking.ctx", self.ctx))
        job = self.export_novel(
            discover=True,  # (keeps the list given here)
            check_discovery=False,
            urls=[other, url],
            found_by_discovery=True,
            discovery_done=True,
        )
        self.assertEqual(job.extra["urls"], [url, other])  # ranked first, the rest after
        self.assertTrue(job.extra["ranked_order"])
        with self.ctx.db.session() as session:
            self.assertEqual(session.get(Novel, "novel").extra.get("rank"), 2)

    def test_export_reuses_zip_after_individual_ebook_and_chapters_are_removed(self) -> None:
        first = self.export_novel(discover=True)
        self.assertEqual(first.status, JobStatus.SUCCESS, first.error)
        self.assertEqual(first.extra["urls"], ["https://novelfire.net/book/example"])
        self.assertTrue(self.ctx.files.exists(first.extra["export_file"]))
        artifact = self.ctx.artifacts.get_latest("novel", "epub")
        self.ctx.files.resolve(artifact.output_file).unlink()
        for chapter in self.ctx.chapters.list(novel_id="novel"):
            self.ctx.files.resolve(chapter.content_file).unlink()
        self.downloads.clear()
        resumed = self.export_novel()
        self.assertEqual(resumed.status, JobStatus.SUCCESS, resumed.error)
        self.assertEqual(resumed.extra["resumed"], 1)
        self.assertEqual(self.downloads, [])
        with ZipFile(self.ctx.files.resolve(resumed.extra["export_file"])) as archive:
            self.assertIn("Test Novel.epub", archive.namelist())

    def test_partial_book_is_retried_when_deduplication_is_enabled(self) -> None:
        download = self.source.download_chapter
        attempts = []

        def fail_once(chapter):
            attempts.append(chapter.id)
            if chapter.id == 2 and attempts.count(2) == 1:
                raise ValueError("Temporary source failure")
            download(chapter)

        self.source.download_chapter = fail_once
        module = "lncrawl.services.scheduler.handlers.export_source"
        with patch(f"{module}.RETRY_BACKOFF", 0), patch(f"{module}.ADAPTIVE_STEP", 0):
            job = self.export_novel(dedupe=True, retries=1)
        self.assertEqual(job.status, JobStatus.SUCCESS, job.error)
        self.assertEqual(job.extra["complete"], 1)
        self.assertEqual(job.extra["incomplete"], 0)
        self.assertEqual(attempts.count(2), 2)

    def other_copy(self, chapters: int) -> None:
        """The same title from another site, with this many chapters, all downloaded."""
        with self.ctx.db.session() as session:
            session.add(
                Novel(id="other", title="Test Novel", url="https://o.com/n", domain="o.com")
            )
            for serial in range(1, chapters + 1):
                session.add(
                    Chapter(
                        id=f"other-{serial}",
                        novel_id="other",
                        serial=serial,
                        title=f"Chapter {serial}",
                        url=f"https://o.com/n/{serial}",
                        is_done=True,
                    )
                )
            session.commit()

    def test_a_stub_of_the_title_from_another_site_does_not_count_as_having_it(self) -> None:
        self.other_copy(1)  # one chapter of four: not the story
        job = self.export_novel(discover=True, check_discovery=False, dedupe=True)
        self.assertEqual(job.extra["complete"], 1, job.extra)
        self.assertEqual(job.extra.get("skipped", 0), 0)

    def test_a_full_copy_from_another_site_is_not_downloaded_again_by_a_site_download(self) -> None:
        self.other_copy(4)
        job = self.export_novel(discover=True, check_discovery=False, dedupe=True)
        self.assertEqual(job.extra.get("skipped"), 1, job.extra)
        self.assertEqual(self.downloads, [])

    def test_a_novel_asked_for_by_its_link_is_downloaded_whatever_else_is_there(self) -> None:
        self.other_copy(4)
        job = self.export_novel(dedupe=True)  # named: its address was given
        self.assertEqual(job.extra["complete"], 1, job.extra)
        self.assertEqual(job.extra.get("skipped", 0), 0)

    def test_sample_export_does_not_satisfy_later_full_export(self) -> None:
        sample = self.export_novel(max_chapters=2)
        self.assertEqual(sample.status, JobStatus.SUCCESS, sample.error)
        self.downloads.clear()
        complete = self.export_novel()
        self.assertEqual(complete.status, JobStatus.SUCCESS, complete.error)
        self.assertEqual(complete.extra["complete"], 1)
        self.assertCountEqual(self.downloads, [3, 4])
        self.assertTrue(self.ctx.chapters.completeness("novel").complete)

    def test_completed_reader_job_does_not_prevent_fetching_a_gap(self) -> None:
        old = self.ctx.jobs.fetch_chapter(self.user, "chapter-3")
        with self.ctx.db.session() as session:
            self.ctx.jobs._success(session, old.id)
            session.commit()
        self.ctx.history = SimpleNamespace(add=MagicMock())
        response = self.ctx.chapters.read(self.user, "chapter-3", auto_fetch=True)
        self.assertIsNone(response.content)
        self.assertIsNotNone(response.job)
        self.assertNotEqual(response.job.id, old.id)
        self.assertFalse(response.job.is_done)

    def test_legacy_sample_checkpoint_is_not_mistaken_for_complete_book(self) -> None:
        self.export_novel(max_chapters=2)
        file = self.ctx.files.resolve("exports/manifest/novelfire.net.json")
        data = json.loads(file.read_text())
        data["novels"]["https://novelfire.net/book/example"].pop("chapter_limit")
        file.write_text(json.dumps(data))
        self.downloads.clear()
        result = self.export_novel()
        self.assertEqual(result.status, JobStatus.SUCCESS, result.error)
        self.assertCountEqual(self.downloads, [3, 4])
        self.assertTrue(self.ctx.chapters.completeness("novel").complete)

    def test_partial_export_is_checkpointed_and_resumed_without_redownloading_good_chapters(
        self,
    ) -> None:
        download = self.source.download_chapter

        def fail_one(chapter):
            if chapter.id == 2:
                raise ValueError("Chapter temporarily unavailable")
            download(chapter)

        self.source.download_chapter = fail_one
        first = self.export_novel()
        self.assertEqual(first.status, JobStatus.SUCCESS, first.error)
        self.assertEqual(first.extra["incomplete"], 1)

        manifest = json.loads(
            self.ctx.files.resolve("exports/manifest/novelfire.net.json").read_text()
        )
        self.assertEqual(manifest["novels"]["https://novelfire.net/book/example"]["missing"], 1)
        self.source.download_chapter = download
        self.downloads.clear()
        second = self.export_novel()
        self.assertEqual(second.status, JobStatus.SUCCESS, second.error)
        self.assertEqual(second.extra["complete"], 1)
        self.assertEqual(self.downloads, [2])

    def test_cached_login_notice_is_reported_as_gap_and_repaired(self) -> None:
        self.ctx.files.save_text(
            "novels/novel/chapters/000002.zst", f"<p>{NOVELFIRE_LOGIN_NOTICE}</p>"
        )
        report = self.client.get("/api/novel/novel/completeness").json()
        self.assertFalse(report["complete"])
        self.assertEqual(report["downloaded"], 1)
        self.assertEqual(report["empty"], 1)
        job = self.repair()
        self.assertEqual(job.status, JobStatus.SUCCESS, job.error)
        self.assertIn(2, self.downloads)
        self.assertTrue(job.extra["completeness"]["complete"])

    def setUp(self) -> None:
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        root = Path(self.stack.enter_context(TemporaryDirectory()))
        # A file, not one shared in-memory connection: batch jobs run their
        # chapters on several threads at once, as the app's own database allows.
        self.engine = create_engine(
            f"sqlite:///{root / 'repair.sqlite'}",
            connect_args={"check_same_thread": False, "timeout": 15},
        )
        event.listen(self.engine, "connect", _sqlite_pragmas)
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        self.user = User(id="user", email="reader@example.com", password="test-only")
        self.novel = Novel(
            id="novel",
            title="Test Novel",
            url="https://novelfire.net/book/example",
            domain="novelfire.net",
            chapter_count=4,
        )
        volume = Volume(id="volume", novel_id="novel", serial=1, title="Volume 1")
        with Session(self.engine, expire_on_commit=False) as session:
            session.add_all([self.user, self.novel, volume])
            session.add_all(
                [
                    Chapter(
                        id=f"chapter-{i}",
                        novel_id="novel",
                        volume_id="volume",
                        serial=i,
                        title=f"Chapter {i}",
                        url=f"https://novelfire.net/book/example/chapter-{i}",
                        is_done=i in (1, 2),
                        extra={"crawler_version": 1},
                    )
                    for i in range(1, 5)
                ]
            )
            session.commit()
        self.ctx = SimpleNamespace(
            config=SimpleNamespace(
                app=SimpleNamespace(app_dir=root),
                crawler=SimpleNamespace(
                    ignore_images=True,
                    runner_concurrency=5,
                    download_concurrency=4,
                    worker_processes=0,  # in-process: worker processes need a real app
                ),
            ),
            db=SimpleNamespace(session=lambda: Session(self.engine, expire_on_commit=False)),
            users=SimpleNamespace(get=lambda user_id: self.user),
            tier=SimpleNamespace(
                max_active_jobs=lambda user: None,
                max_active_search_jobs=lambda user: None,
                job_priority=lambda user: JobPriority.NORMAL,
            ),
            logger=SimpleNamespace(info=MagicMock(), debug=MagicMock()),
            activity=SimpleNamespace(record=MagicMock()),
            job_notifier=SimpleNamespace(notify=MagicMock()),
            download_workers=DownloadWorkers(),
            files=FileService(),
            chapters=ChapterService(),
            crawler=CrawlerService(),
            jobs=JobService(),
            novels=NovelService(),
            volumes=VolumeService(),
            images=ChapterImageService(),
            binder=BinderService(),
            artifacts=ArtifactService(),
        )
        self.source = SimpleNamespace(
            version=1,
            scraper=SimpleNamespace(signal=Event()),
            close=MagicMock(),
            _extract_images=lambda chapter: None,
        )
        self.downloads = []

        def download(chapter):
            self.downloads.append(chapter.id)
            chapter.body = f"<p>Recovered story text for chapter {chapter.id}.</p>"

        self.source.download_chapter = download
        self.source.format_chapter = lambda chapter: Crawler.format_chapter(self.source, chapter)
        self.ctx.sources = SimpleNamespace(init_crawler=MagicMock(return_value=self.source))
        modules = [
            "dao.chapter",
            "dao.novel",
            "dao.chapter_image",
            "dao.artifact",
            "services.file",
            "services.chapters",
            "services.crawler",
            "services.jobs.service",
            "services.novels",
            "services.volumes",
            "services.images",
            "services.artifacts",
            "services.binder.service",
            "services.binder.epub",
            "server.api.novels",
            "server.api.jobs",
            "services.scheduler.handlers._base",
            "services.scheduler.handlers.fetch_missing",
            "services.scheduler.handlers.chapter_batch",
            "services.scheduler.handlers.chapter",
            "services.scheduler.workers",
            "services.scheduler.handlers.artifact",
        ]
        for module in modules:
            self.stack.enter_context(patch(f"lncrawl.{module}.ctx", self.ctx))
        self.ctx.files.save_text("novels/novel/chapters/000001.zst", "<p>Existing chapter one.</p>")
        self.ctx.files.save_text("novels/novel/chapters/000002.zst", "<p>&nbsp;</p>")
        app = FastAPI()
        app.include_router(router, prefix="/api/novel", dependencies=[Depends(ensure_user)])
        app.include_router(jobs_router, prefix="/api/job", dependencies=[Depends(ensure_user)])
        app.dependency_overrides[ensure_user] = lambda: self.user
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def drain_jobs(self) -> None:
        signal = MagicMock(spec=Event)
        signal.is_set.return_value = False
        signal.wait.return_value = False
        for _ in range(100):
            job = self.ctx.jobs._pending()
            if job is None:
                return
            run_job(job, signal)
        self.fail("Repair job did not finish")

    def repair(self) -> Job:
        response = self.client.post("/api/novel/novel/repair")
        self.assertEqual(response.status_code, 200, response.text)
        job_id = response.json()["id"]
        self.drain_jobs()
        return self.ctx.jobs.get(job_id)

    def test_completeness_distinguishes_actual_files_from_stale_flags(self) -> None:
        report = self.client.get("/api/novel/novel/completeness")
        self.assertEqual(report.status_code, 200)
        data = report.json()
        self.assertEqual(
            (data["downloaded"], data["missing"], data["failed"], data["empty"]), (1, 2, 0, 1)
        )
        self.assertFalse(data["complete"])
        self.assertEqual([gap["serial"] for gap in data["gaps"]], [2, 3, 4])

    def test_a_chapter_here_but_not_marked_downloaded_is_marked_when_the_novel_is_opened(
        self,
    ) -> None:
        with self.ctx.db.session() as session:
            chapter = session.get(Chapter, "chapter-1")  # its text is there
            chapter.is_done = False
            session.add(chapter)
            session.commit()
        self.ctx.chapters.completeness("novel")
        with self.ctx.db.session() as session:
            self.assertTrue(session.get(Chapter, "chapter-1").is_done)
            self.assertFalse(session.get(Chapter, "chapter-3").is_done)  # not here: not marked

    def test_chapters_here_but_not_marked_are_marked_for_the_whole_library_at_once(self) -> None:
        with self.ctx.db.session() as session:
            first = session.get(Chapter, "chapter-1")  # its text is there
            keep = first.is_done
            first.is_done = False
            session.add(first)
            session.commit()
        if not keep:
            self.skipTest("the fixture's first chapter is not a downloaded one")
        with self.ctx.db.session() as session:  # something of the novel is marked
            other = session.get(Chapter, "chapter-3")
            other.is_done = True
            session.add(other)
            session.commit()
        self.assertGreaterEqual(self.ctx.chapters.mark_all_downloaded(), 1)
        with self.ctx.db.session() as session:
            self.assertTrue(session.get(Chapter, "chapter-1").is_done)

    def test_a_series_its_site_no_longer_hosts_is_told_from_a_download_that_stopped(self) -> None:
        self.assertEqual(self.ctx.novels.gone_at_source(), {})
        with self.ctx.db.session() as session:
            for chapter_id in ("chapter-2", "chapter-3", "chapter-4"):
                chapter = session.get(Chapter, chapter_id)
                chapter.is_done = False
                chapter.extra = {**chapter.extra, "not_here": {"upload": "x", "at": "https://p"}}
                session.add(chapter)
            session.commit()
        gone = self.ctx.novels.gone_at_source()
        self.assertEqual(gone["novel"]["not_here"], 3)
        self.assertGreaterEqual(gone["novel"]["total"], 4)

    def test_chapters_of_another_site_are_matched_by_number(self) -> None:
        from types import SimpleNamespace

        from lncrawl.services.scheduler.handlers import heal_novel

        number = heal_novel.chapter_number
        self.assertEqual(number("Chapter 12: The Duel"), "12")
        self.assertEqual(number("Ch.012"), "12")
        self.assertEqual(number("Episode 7.50"), "7.5")
        self.assertIsNone(number("Oneshot"))
        rows = [
            SimpleNamespace(title=t) for t in ("Chapter 1", "Chapter 2: A", "Chapter 2: B", "End")
        ]
        self.assertEqual(list(heal_novel._by_number(rows)), ["1"])  # a number shared is left out

    def test_a_download_does_not_rest_for_chapters_the_site_only_gives_empty(self) -> None:
        from lncrawl.services.scheduler.handlers import export_source

        url = "https://novelfire.net/book/example"
        with patch.object(export_source, "ctx", self.ctx):
            self.assertFalse(export_source._only_empty_left([url]))  # 3 and 4 never tried
            with self.ctx.db.session() as session:
                for chapter_id in ("chapter-2", "chapter-3", "chapter-4"):
                    chapter = session.get(Chapter, chapter_id)
                    chapter.extra = {**chapter.extra, "download_status": "empty"}
                    session.add(chapter)
                session.commit()
            self.assertTrue(export_source._only_empty_left([url]))
            with self.ctx.db.session() as session:
                chapter = session.get(Chapter, "chapter-4")
                chapter.extra = {**chapter.extra, "download_status": "failed"}  # a block, say
                session.add(chapter)
                session.commit()
            self.assertFalse(export_source._only_empty_left([url]))

    def test_a_download_does_not_rest_for_a_title_its_site_lists_nothing_of(self) -> None:
        from lncrawl.services.scheduler.handlers import export_source

        url = "https://animeheaven.me/anime.php?kd7in"  # a page that names no episode
        with self.ctx.db.session() as session:
            session.add(
                Novel(id="empty", title="Listed, no episodes", url=url, domain="animeheaven.me")
            )
            session.commit()
        with patch.object(export_source, "ctx", self.ctx):
            self.assertTrue(export_source._only_empty_left([url]))
            # one never read at all may yet be: that is still waited for
            self.assertFalse(export_source._only_empty_left([url, "https://animeheaven.me/x"]))

    def test_chapters_that_cannot_be_had_can_be_done_without(self) -> None:
        # chapter 3 failed on the site, chapter 2 is empty; chapter 4 was never tried
        with self.ctx.db.session() as session:
            chapter = session.get(Chapter, "chapter-3")
            chapter.extra = {**chapter.extra, "download_status": "failed", "download_error": "x"}
            session.add(chapter)
            session.commit()
        data = self.client.post("/api/novel/novel/skip-unavailable").json()
        self.assertEqual(data["skipped"], 2)  # the failed and the empty one
        self.assertEqual([gap["serial"] for gap in data["gaps"]], [4])  # never tried: kept
        self.assertEqual(self.ctx.novels.skipped_serials("novel"), [2, 3])
        # a refresh of the novel's details keeps the choice
        with self.ctx.db.session() as session:
            novel = session.get(Novel, "novel")
            novel.extra = {**novel.extra, "status": "ongoing"}
            session.add(novel)
            session.commit()
        self.assertEqual(self.ctx.novels.skipped_serials("novel"), [2, 3])
        data = self.client.delete("/api/novel/novel/skip-unavailable").json()
        self.assertEqual((data["skipped"], len(data["gaps"])), (0, 3))

    def test_repair_downloads_only_gaps_and_rebuilds_real_epub(self) -> None:
        job = self.repair()
        self.assertEqual(job.status, JobStatus.SUCCESS, job.error)
        self.assertCountEqual(self.downloads, [2, 3, 4])
        # The three chapters download at once, each on a pooled crawler: never
        # more crawlers than chapters in flight, and none built twice for one.
        self.assertLessEqual(self.ctx.sources.init_crawler.call_count, 3)
        self.assertTrue(job.extra["completeness"]["complete"])
        artifact = self.ctx.artifacts.get(job.extra["artifact_id"])
        with ZipFile(self.ctx.files.resolve(artifact.output_file)) as book:
            for serial in range(1, 5):
                chapter_file = next(
                    name for name in book.namelist() if name.endswith(f"chapter_{serial:05}.xhtml")
                )
                text = book.read(chapter_file)
                expected = (
                    b"Existing chapter one."
                    if serial == 1
                    else f"Recovered story text for chapter {serial}.".encode()
                )
                self.assertIn(expected, text)
        self.downloads.clear()
        self.repair()
        self.assertEqual(self.downloads, [])

    def test_failed_download_propagates_and_existing_epub_is_preserved(self) -> None:
        successful_download = self.source.download_chapter
        old_epub = self.ctx.files.save("novels/novel/artifacts/Test Novel.epub", b"existing ebook")

        def download(chapter):
            self.downloads.append(chapter.id)
            raise ValueError("Source unavailable")

        self.source.download_chapter = download
        job = self.repair()
        self.assertEqual(job.status, JobStatus.FAILED)
        self.assertEqual(job.extra["completeness"]["failed"], 2)
        self.assertEqual(job.extra["completeness"]["empty"], 1)
        self.assertNotIn("artifact_id", job.extra)
        self.assertEqual(old_epub.read_bytes(), b"existing ebook")
        self.assertEqual(
            self.ctx.chapters.get("chapter-3").extra["download_error"], "Source unavailable"
        )
        self.source.download_chapter = successful_download
        repaired = self.repair()
        self.assertEqual(repaired.status, JobStatus.SUCCESS, repaired.error)
        self.assertTrue(repaired.extra["completeness"]["complete"])
        self.assertNotIn("download_error", self.ctx.chapters.get("chapter-3").extra)

    def test_a_chapter_job_stopped_before_it_fetched_is_run_again(self) -> None:
        # A job stopped part-way stays "running" with nothing counted. Picked
        # up again, it was called done because it had no child jobs left to
        # wait for, without its chapter ever being downloaded: the batch said
        # success with a chapter missing, and the EPUB was not rebuilt.
        recover = self.source.download_chapter
        stopped = []

        def download(chapter):
            if chapter.id == 3 and not stopped:
                stopped.append(chapter.id)
                raise AbortedException()
            recover(chapter)

        self.source.download_chapter = download
        job = self.repair()
        self.assertEqual(stopped, [3])
        self.assertEqual(job.status, JobStatus.SUCCESS, job.error)
        self.assertTrue(job.extra["completeness"]["complete"])
        self.assertEqual(self.downloads.count(3), 1)  # fetched once it was run again

    def test_empty_downloads_stay_empty_and_do_not_create_epub(self) -> None:
        self.source.download_chapter = lambda chapter: setattr(chapter, "body", "<div></div>")
        job = self.repair()
        self.assertEqual(job.status, JobStatus.FAILED)
        self.assertEqual(job.extra["completeness"]["empty"], 3)
        self.assertNotIn("artifact_id", job.extra)

    def test_canceled_repair_is_not_scheduled(self) -> None:
        job = self.ctx.jobs.fetch_missing_chapters(self.user, "novel", rebuild_epub=True)
        self.ctx.jobs.cancel(job.id)
        self.assertIsNone(self.ctx.jobs._pending())
        self.assertEqual(self.ctx.jobs.get(job.id).status, JobStatus.CANCELED)

    def test_zero_chapters_are_not_reported_complete(self) -> None:
        with Session(self.engine) as session:
            session.add(
                Novel(
                    id="empty", title="Empty", url="https://example.com/empty", domain="example.com"
                )
            )
            session.commit()
        report = self.client.get("/api/novel/empty/completeness").json()
        self.assertEqual(report["total"], 0)
        self.assertFalse(report["complete"])

    def test_unknown_novel_is_rejected(self) -> None:
        self.assertEqual(self.client.get("/api/novel/unknown/completeness").status_code, 404)


if __name__ == "__main__":
    unittest.main()
