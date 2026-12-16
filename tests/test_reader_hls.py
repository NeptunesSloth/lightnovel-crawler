import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from lncrawl.server.reader import _READER_HTML, router


class ReaderHlsTests(unittest.TestCase):
    def test_hls_is_served_by_the_app_not_a_website(self) -> None:
        app = FastAPI()
        app.include_router(router)
        got = TestClient(app).get("/reader/hls.js")
        self.assertEqual(got.status_code, 200)
        self.assertGreater(len(got.content), 100000)
        self.assertNotIn("cdn.jsdelivr.net", _READER_HTML)


if __name__ == "__main__":
    unittest.main()
