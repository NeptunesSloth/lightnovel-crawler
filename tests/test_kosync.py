"""KOReader's progress sync: its sign-in, the places it keeps, and the Reader's place following."""

import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from sqlmodel import Session, SQLModel, create_engine

from lncrawl.dao import Artifact, Chapter, Novel, User
from lncrawl.dao.user import EXTRA_LOCK
from lncrawl.enums import OutputFormat
from lncrawl.server import kosync

_CONTAINER = (
    '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
    '<rootfile full-path="EPUB/content.opf"/></rootfiles></container>'
)
# the reading order the binder gives a book: cover, intro, contents, volume page, chapters
_OPF = (
    '<package xmlns="http://www.idpf.org/2007/opf"><manifest>'
    '<item id="cover" href="cover.xhtml"/><item id="intro" href="intro.xhtml"/>'
    '<item id="nav" href="nav.xhtml"/><item id="v1" href="volume_001.xhtml"/>'
    '<item id="c1" href="chapter_00001.xhtml"/><item id="c2" href="chapter_00002.xhtml"/>'
    '</manifest><spine><itemref idref="cover"/><itemref idref="intro"/><itemref idref="nav"/>'
    '<itemref idref="v1"/><itemref idref="c1"/><itemref idref="c2"/></spine></package>'
)


class KosyncTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        ctx = SimpleNamespace(
            db=SimpleNamespace(session=lambda: Session(self.engine, expire_on_commit=False)),
            files=SimpleNamespace(resolve=lambda path: self.root / path),
        )
        patcher = patch.object(kosync, "ctx", ctx)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.book = Artifact(id="b", novel_id="n", format=OutputFormat.epub, file_name="b.epub")
        file = self.root / self.book.output_file
        file.parent.mkdir(parents=True)
        with zipfile.ZipFile(file, "w") as epub:
            epub.writestr("META-INF/container.xml", _CONTAINER)
            epub.writestr("EPUB/content.opf", _OPF)
        with Session(self.engine, expire_on_commit=False) as session:
            session.add(User(id="u", email="ann", password="x", name="Ann"))
            session.add(Novel(id="n", title="N", url="https://e.com/n", domain="e.com"))
            for serial in (1, 2):
                session.add(
                    Chapter(
                        id=f"c{serial}",
                        novel_id="n",
                        serial=serial,
                        title=f"Chapter {serial}",
                        url=f"https://e.com/n/{serial}",
                    )
                )
            session.add(self.book)
            session.commit()
        self.key = hashlib.md5(kosync.new_key("u").encode()).hexdigest()

    def test_a_place_is_not_saved_over_another_being_saved(self) -> None:
        kosync._edit("u", lambda section, _: self.assertTrue(EXTRA_LOCK.locked()))

    def extra(self) -> dict:
        with Session(self.engine) as session:
            return dict(session.get(User, "u").extra)

    def put(self, document: str, progress: str) -> int:
        body = {"document": document, "progress": progress, "percentage": 0.5, "device": "kobo"}
        return kosync.put_progress(body=body, x_auth_user="ann", x_auth_key=self.key).status_code

    def test_document_id_is_koreaders_partial_md5(self) -> None:
        file = self.root / "big.bin"
        data = bytes(range(256)) * 80  # 20480 bytes: samples at 0, 1024, 4096 and 16384
        file.write_bytes(data)
        samples = b"".join(data[at : at + 1024] for at in (0, 1024, 4096, 16384))
        self.assertEqual(kosync.document_id(file), hashlib.md5(samples).hexdigest())

    def test_only_the_sync_key_signs_in(self) -> None:
        ok = kosync.authorize(x_auth_user="ann", x_auth_key=self.key)
        self.assertEqual(ok.status_code, 200)
        for user, key in (("ann", "0" * 32), ("bob", self.key), (None, None)):
            self.assertEqual(kosync.authorize(x_auth_user=user, x_auth_key=key).status_code, 401)
        kosync.new_key("u")  # a new key puts the old one out
        self.assertEqual(kosync.authorize(x_auth_user="ann", x_auth_key=self.key).status_code, 401)

    def test_a_place_is_kept_and_given_back(self) -> None:
        self.assertEqual(self.put("d" * 32, "/body/DocFragment[3]/body/p[1]"), 200)
        got = kosync.get_progress("d" * 32, x_auth_user="ann", x_auth_key=self.key)
        place = json.loads(got.body)
        self.assertEqual(place["progress"], "/body/DocFragment[3]/body/p[1]")
        self.assertEqual(place["device"], "kobo")
        other = kosync.get_progress("e" * 32, x_auth_user="ann", x_auth_key=self.key)
        self.assertEqual(json.loads(other.body), {})
        self.assertNotIn("reader_state", self.extra())  # not a book the library knows

    def test_the_readers_place_follows_a_book_from_the_catalog(self) -> None:
        kosync.remember("u", self.book)
        document = kosync.document_id(self.root / self.book.output_file)
        self.put(document, "/body/DocFragment[6]/body/div/p[4]/text().0")
        at = self.extra()["reader_state"]["pos"]["n"]
        self.assertEqual((at["id"], at["serial"]), ("c2", 2))

    def test_a_page_that_is_no_chapter_moves_nothing(self) -> None:
        kosync.remember("u", self.book)
        document = kosync.document_id(self.root / self.book.output_file)
        for progress in ("/body/DocFragment[4]/body/h1", "/body/DocFragment[99]/body", "page 3"):
            self.put(document, progress)
        self.assertNotIn("reader_state", self.extra())
        self.assertIn(document, self.extra()["kosync"]["docs"])  # the place itself is still kept


if __name__ == "__main__":
    unittest.main()
