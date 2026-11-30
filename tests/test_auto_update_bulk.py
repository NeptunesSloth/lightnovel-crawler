"""The daily check for new chapters: one download per site, no e-books."""

from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, Iterator, List
import unittest
from unittest.mock import patch

from sqlmodel import Session, SQLModel, create_engine

from lncrawl.dao import Novel, User
from lncrawl.services import auto_update


class AutoUpdateTests(unittest.TestCase):
    def test_new_chapters_are_fetched_in_one_bulk_download_not_a_job_per_novel(self) -> None:
        engine = create_engine("sqlite://")
        SQLModel.metadata.create_all(engine)
        with Session(engine) as sess:
            sess.add(
                User(
                    id="u",
                    email="u@example.com",
                    password="x",
                    extra={
                        "reader_state": {
                            "autoupdate": {
                                "data": {"enabled": True, "scope": "all", "download": True}
                            }
                        }
                    },
                )
            )
            for i in range(3):
                sess.add(
                    Novel(
                        id=f"n{i}",
                        url=f"https://site.example/n/{i}",
                        title=f"N{i}",
                        domain="site.example",
                    )
                )
            sess.commit()

        @contextmanager
        def session() -> Iterator[Session]:
            with Session(engine) as sess:
                yield sess

        bulk: List[Any] = []
        per_novel: List[Any] = []
        fake = SimpleNamespace(
            db=SimpleNamespace(session=session),
            jobs=SimpleNamespace(
                bulk_download=lambda user, urls, **data: bulk.append((urls, data)) or [],
                fetch_latest=lambda *a, **k: per_novel.append(a),
            ),
        )
        with patch.object(auto_update, "ctx", fake):
            self.assertEqual(auto_update.run(), 3)
        self.assertEqual(per_novel, [])
        self.assertEqual(len(bulk), 1)
        urls, data = bulk[0]
        self.assertEqual(sorted(urls), [f"https://site.example/n/{i}" for i in range(3)])
        self.assertEqual(data, {"refresh_lists": True})


if __name__ == "__main__":
    unittest.main()
