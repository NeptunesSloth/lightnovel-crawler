"""The library as an OPDS catalog, for e-reader apps.

KOReader, Moon+ Reader, KyBook, Librera and the like add a catalog by its
address (``http://<this computer>:<port>/opds``) and sign in with the same email
and password as the app. They then list the library's books, search them and
download one, with no browser. Only titles that have a book made (EPUB, CBZ,
PDF…) are listed: a video has nothing an e-reader can open.
"""

from datetime import datetime, timezone
import re
from typing import Dict, List, Optional
from urllib.parse import quote
from xml.etree import ElementTree as ET

from fastapi import APIRouter, Query, Request, Security
from fastapi.responses import FileResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
import sqlmodel as sq

from ..context import ctx
from ..dao import ActivityType, Artifact, Novel, User
from ..exceptions import ServerErrors
from . import kosync
from .models import LoginRequest
from .security import refuse_default_admin

router = APIRouter(prefix="/opds", include_in_schema=False)

PAGE = 50
ATOM = "http://www.w3.org/2005/Atom"
NAVIGATION = "application/atom+xml;profile=opds-catalog;kind=acquisition"
MIME: Dict[str, str] = {
    "epub": "application/epub+zip",
    "kepub": "application/kepub+zip",
    "cbz": "application/vnd.comicbook+zip",
    "pdf": "application/pdf",
    "mobi": "application/x-mobipocket-ebook",
    "azw3": "application/vnd.amazon.ebook",
    "fb2": "application/x-fictionbook+xml",
    "txt": "text/plain",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}

# what no XML may hold, however it is written
_RE_NOT_XML = re.compile("[^\\t\\n\\r\\x20-\\ud7ff\\ue000-\\ufffd\\U00010000-\\U0010ffff]")

# auto_error: a 401 that names Basic, which is what makes a reader app send the password
_basic = HTTPBasic(realm="Library")


def _user(request: Request, basic: HTTPBasicCredentials = Security(_basic)) -> User:
    user = ctx.users.verify(LoginRequest(email=basic.username, password=basic.password))
    refuse_default_admin(user, request)
    return user


def _when(timestamp: int) -> str:
    # the tables keep milliseconds
    return datetime.fromtimestamp(timestamp / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _link(parent: ET.Element, rel: str, href: str, kind: str) -> None:
    ET.SubElement(parent, "link", rel=rel, href=href, type=kind)


def _books(search: str, page: int) -> List[Novel]:
    """One page of the titles that have a book, newest first (and one more, if there is a next)."""
    with ctx.db.session() as sess:
        stmt = sq.select(Novel).where(sq.col(Novel.id).in_(sq.select(Artifact.novel_id)))
        if search:
            pattern = f"%{search}%"
            stmt = stmt.where(
                sq.or_(sq.col(Novel.title).ilike(pattern), sq.col(Novel.authors).ilike(pattern))
            )
        stmt = stmt.order_by(sq.desc(Novel.updated_at)).offset(page * PAGE).limit(PAGE + 1)
        return list(sess.exec(stmt).all())


def _latest(novel_ids: List[str]) -> Dict[str, List[Artifact]]:
    """Each title's newest book of every format it has, where the file is there."""
    with ctx.db.session() as sess:
        rows = sess.exec(
            sq.select(Artifact)
            .where(sq.col(Artifact.novel_id).in_(novel_ids))
            .order_by(sq.asc(Artifact.updated_at))
        ).all()
    newest: Dict[str, Dict[str, Artifact]] = {}
    for row in rows:
        if str(row.format) in MIME:
            newest.setdefault(row.novel_id, {})[str(row.format)] = row
    # in MIME's order: an app that takes the first link gets the EPUB
    return {
        novel_id: [formats[f] for f in MIME if f in formats and formats[f].is_available]
        for novel_id, formats in newest.items()
    }


@router.get("")
def catalog(
    q: str = Query(default=""),
    page: int = Query(default=0, ge=0),
    _: User = Security(_user),
) -> Response:
    novels = _books(q.strip(), page)
    more = len(novels) > PAGE
    novels = novels[:PAGE]
    files = _latest([novel.id for novel in novels])
    here = f"/opds?q={quote(q)}&page="

    feed = ET.Element("feed", xmlns=ATOM)
    ET.SubElement(feed, "id").text = f"urn:lncrawl:opds:{quote(q)}:{page}"
    ET.SubElement(feed, "title").text = f"Library: {q}" if q else "Library"
    ET.SubElement(feed, "updated").text = _when(max([n.updated_at for n in novels], default=0))
    _link(feed, "self", f"{here}{page}", NAVIGATION)
    _link(feed, "start", "/opds", NAVIGATION)
    _link(feed, "search", "/opds/search.xml", "application/opensearchdescription+xml")
    if page:
        _link(feed, "previous", f"{here}{page - 1}", NAVIGATION)
    if more:
        _link(feed, "next", f"{here}{page + 1}", NAVIGATION)

    for novel in novels:
        books = files.get(novel.id)
        if not books:
            continue  # its book's file is gone (or on a drive that is not plugged in)
        entry = ET.SubElement(feed, "entry")
        ET.SubElement(entry, "id").text = f"urn:lncrawl:novel:{novel.id}"
        ET.SubElement(entry, "title").text = novel.title
        ET.SubElement(entry, "updated").text = _when(novel.updated_at)
        for name in (novel.authors or "").split(","):
            if name.strip():
                ET.SubElement(ET.SubElement(entry, "author"), "name").text = name.strip()
        if novel.synopsis:
            ET.SubElement(entry, "content", type="html").text = novel.synopsis
        for tag in novel.tags or []:
            ET.SubElement(entry, "category", term=str(tag), label=str(tag))
        if novel.cover_available:
            _link(entry, "http://opds-spec.org/image", f"/opds/cover/{novel.id}", "image/jpeg")
        for book in books:
            link = ET.SubElement(
                entry,
                "link",
                rel="http://opds-spec.org/acquisition",
                href=f"/opds/file/{book.id}",
                type=MIME[str(book.format)],
            )
            link.set("length", str(book.file_size))

    # a stray control character in one synopsis made the whole page unreadable to the app
    xml = _RE_NOT_XML.sub("", ET.tostring(feed, encoding="unicode"))
    return Response(f"<?xml version='1.0' encoding='utf-8'?>\n{xml}", media_type=NAVIGATION)


@router.get("/search.xml")
def search_description(request: Request) -> Response:
    # no sign-in: it says only how to ask, and some apps fetch it without the password
    base = str(request.base_url).rstrip("/")
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">'
        "<ShortName>Library</ShortName><Description>Search the library</Description>"
        f'<Url type="{NAVIGATION}" template="{base}/opds?q={{searchTerms}}"/>'
        "</OpenSearchDescription>"
    )
    return Response(xml, media_type="application/opensearchdescription+xml")


@router.get("/cover/{novel_id}")
def cover(novel_id: str, _: User = Security(_user)) -> FileResponse:
    file = ctx.files.resolve(ctx.novels.get(novel_id).cover_file)
    if not file.is_file():
        raise ServerErrors.not_found
    return FileResponse(file, media_type="image/jpeg")


@router.get("/file/{artifact_id}")
def download(artifact_id: str, user: User = Security(_user)) -> FileResponse:
    book: Optional[Artifact] = ctx.artifacts.get(artifact_id)
    if not book or not book.is_available:
        raise ServerErrors.not_found
    ctx.activity.record(user.id, ActivityType.ARTIFACT, book.output_file)
    kosync.remember(user.id, book)  # so the place KOReader sends back finds its chapter
    return FileResponse(
        ctx.files.resolve(book.output_file),
        media_type=MIME.get(str(book.format), "application/octet-stream"),
        filename=book.file_name,
    )
