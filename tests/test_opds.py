"""The OPDS catalog lists the titles that have a book, with a link to each format's newest file."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from sqlmodel import Session, SQLModel, create_engine

from lncrawl.dao import Artifact, Novel, artifact as artifact_dao, novel as novel_dao
from lncrawl.enums import OutputFormat
from lncrawl.server import opds

A = "{http://www.w3.org/2005/Atom}"


class OpdsCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        self.missing: set = set()
        ctx = SimpleNamespace(
            db=SimpleNamespace(session=lambda: Session(self.engine, expire_on_commit=False)),
            files=SimpleNamespace(exists=lambda path: path not in self.missing),
        )
        for module in (opds, artifact_dao, novel_dao):
            patcher = patch.object(module, "ctx", ctx)
            patcher.start()
            self.addCleanup(patcher.stop)

    def add(self, novel_id: str, *books: tuple, authors: str = "") -> None:
        with Session(self.engine) as session:
            session.add(
                Novel(
                    id=novel_id,
                    title=f"Title {novel_id}",
                    authors=authors,
                    url=f"https://example.com/{novel_id}",
                    domain="example.com",
                )
            )
            for book_id, fmt, updated_at in books:
                session.add(
                    Artifact(
                        id=book_id,
                        novel_id=novel_id,
                        format=fmt,
                        file_name=f"{book_id}.{fmt}",
                        updated_at=updated_at,
                    )
                )
            session.commit()

    def test_a_stray_control_character_does_not_break_the_page(self) -> None:
        self.add("a", ("a-epub", OutputFormat.epub, 1), authors="A\x08nn \U0001f30a")
        self.assertIn(
            "<name>Ann \U0001f30a</name>", opds.catalog(q="", page=0, _=None).body.decode()
        )

    def entries(self, q: str = "", page: int = 0) -> dict:
        feed = ET.fromstring(opds.catalog(q=q, page=page, _=None).body)
        return {
            entry.findtext(f"{A}title"): [
                link.get("href")
                for link in entry.findall(f"{A}link")
                if link.get("rel") == "http://opds-spec.org/acquisition"
            ]
            for entry in feed.findall(f"{A}entry")
        }

    def test_newest_file_of_each_format_and_nothing_without_a_book(self) -> None:
        self.add(
            "a",
            ("old", OutputFormat.epub, 100),
            ("new", OutputFormat.epub, 200),
            ("comic", OutputFormat.cbz, 50),
            ("data", OutputFormat.json, 300),  # not something a reader opens
        )
        self.add("video-only")
        self.assertEqual(self.entries(), {"Title a": ["/opds/file/new", "/opds/file/comic"]})

    def test_a_book_whose_file_is_gone_is_left_out(self) -> None:
        self.add("a", ("gone", OutputFormat.epub, 100))
        self.missing.add("novels/a/artifacts/gone.epub")
        self.assertEqual(self.entries(), {})

    def test_search_by_title_or_author(self) -> None:
        self.add("a", ("x", OutputFormat.epub, 1), authors="Ann Lee")
        self.add("b", ("y", OutputFormat.epub, 1))
        self.assertEqual(list(self.entries(q="ann")), ["Title a"])
        self.assertEqual(list(self.entries(q="title b")), ["Title b"])

    def test_pages_link_to_the_next_one(self) -> None:
        with patch.object(opds, "PAGE", 1):
            self.add("a", ("x", OutputFormat.epub, 1))
            self.add("b", ("y", OutputFormat.epub, 1))
            first = ET.fromstring(opds.catalog(q="", page=0, _=None).body)
            last = ET.fromstring(opds.catalog(q="", page=1, _=None).body)
        rels = lambda feed: {link.get("rel") for link in feed.findall(f"{A}link")}  # noqa: E731
        self.assertIn("next", rels(first))
        self.assertNotIn("next", rels(last))
        self.assertIn("previous", rels(last))


if __name__ == "__main__":
    unittest.main()
