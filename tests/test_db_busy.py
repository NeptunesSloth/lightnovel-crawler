import unittest
from unittest.mock import patch

from sqlalchemy.exc import OperationalError
from starlette.requests import Request

from lncrawl.exceptions import get_exception_handlers
from lncrawl.utils import db_busy


def locked() -> OperationalError:
    return OperationalError("INSERT INTO jobs", {}, Exception("database is locked"))


class BusyDatabaseTests(unittest.TestCase):
    """Another task writing to the library is waited for, not a crash."""

    def setUp(self) -> None:
        patcher = patch.object(db_busy, "BUSY_WAIT", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_work_is_done_again_until_the_database_is_free(self) -> None:
        tries = []

        def work() -> str:
            tries.append(1)
            if len(tries) < 3:
                raise locked()
            return "made"

        self.assertEqual(db_busy.while_busy(work, "a test"), "made")
        self.assertEqual(len(tries), 3)

    def test_it_gives_up_with_the_error_and_other_errors_are_not_waited_on(self) -> None:
        def always() -> None:
            raise locked()

        with self.assertRaises(OperationalError):
            db_busy.while_busy(always, "a test", tries=2)

        tries = []

        def broken() -> None:
            tries.append(1)
            raise OperationalError("SELECT", {}, Exception("no such table: jobs"))

        with self.assertRaises(OperationalError):
            db_busy.while_busy(broken, "a test")
        self.assertEqual(len(tries), 1)

    def test_a_busy_library_is_said_in_plain_words_not_as_a_server_error(self) -> None:
        handler = get_exception_handlers()[Exception]
        request = Request({"type": "http", "client": ("203.0.113.9", 1), "headers": []})
        response = handler(request, locked())
        self.assertEqual(response.status_code, 503)
        self.assertIn(b"The library is busy", response.body)
        self.assertNotIn(b"INSERT", response.body)


if __name__ == "__main__":
    unittest.main()
