from pathlib import Path
import socket
import tempfile
import unittest
from unittest import mock

from lncrawl.services import offline


class OfflineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        marker = Path(self.dir.name) / offline.MARKER
        patcher = mock.patch.object(offline, "_marker", return_value=marker)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.dir.cleanup)
        offline.guard()

    def test_local_names_and_addresses(self) -> None:
        for host in [
            "localhost",
            "127.0.0.1",
            "192.168.1.20",
            "10.0.0.5",
            "::1",
            "0.0.0.0",
            "nas.local",
            None,
        ]:
            self.assertTrue(offline.is_local(host), host)
        for host in ["nhentai.net", "8.8.8.8", "v3-cinemeta.strem.io"]:
            self.assertFalse(offline.is_local(host), host)

    def test_switch_stops_internet_lookups_only(self) -> None:
        offline.turn(True)
        self.assertTrue(offline.is_on())
        with self.assertRaises(socket.gaierror) as raised:
            socket.getaddrinfo("example.com", 443)
        self.assertIn("Offline mode", str(raised.exception))
        self.assertTrue(socket.getaddrinfo("127.0.0.1", 80))
        offline.turn(False)
        self.assertFalse(offline.is_on())

    def test_guard_installs_once(self) -> None:
        first = socket.getaddrinfo
        offline.guard()
        self.assertIs(socket.getaddrinfo, first)


if __name__ == "__main__":
    unittest.main()


class DeploymentCheckTests(unittest.TestCase):
    def test_reports_what_works_with_no_internet(self) -> None:
        import importlib
        from types import SimpleNamespace

        from sqlmodel import Session, SQLModel, create_engine

        from lncrawl.dao import Job, Novel
        from lncrawl.enums import JobStatus, JobType

        admin = importlib.import_module("lncrawl.server.api.admin")
        from lncrawl.services import hls, mirror, unfinished
        from lncrawl.services.binder import calibre

        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            session.add(Novel(id="a", title="A", url="https://e.com/a", domain="e.com"))
            session.add(Job(id="j", user_id="u", type=JobType.NOVEL, status=JobStatus.PENDING))
            session.commit()
        with tempfile.TemporaryDirectory() as folder:
            fake = SimpleNamespace(
                db=SimpleNamespace(session=lambda: Session(engine)),
                config=SimpleNamespace(app=SimpleNamespace(app_dir=folder)),
            )
            with (
                mock.patch.object(admin, "ctx", fake),
                mock.patch.object(
                    unfinished, "find", return_value={"details_only": 0, "partial": 1}
                ),
                mock.patch.object(mirror, "status", return_value={"folder": ""}),
                mock.patch.object(calibre, "has_local_calibre", return_value=False),
                mock.patch.object(hls, "ffmpeg", return_value="ffmpeg"),
                mock.patch.object(offline, "is_on", return_value=True),
            ):
                got = admin.deployment_check(user=SimpleNamespace())  # type: ignore[arg-type]
        self.assertEqual(got["titles"], 1)
        self.assertEqual(got["downloads_waiting"], 1)
        self.assertEqual(got["partial"], 1)
        self.assertTrue(got["offline"])
        self.assertFalse(got["calibre"])
        self.assertTrue(got["ffmpeg"])
        self.assertFalse(got["second_copy"])
        self.assertIsNotNone(got["free"])
