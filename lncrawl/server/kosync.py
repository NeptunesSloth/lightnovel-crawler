"""KOReader's progress sync, answered by the library.

KOReader keeps the place in a book on a sync server, so a second device opens
it where the first stopped. Pointed at ``http://<this computer>:<port>/kosync``
(Progress sync → Custom sync server) it keeps them here instead, and for a book
downloaded from the library's catalog (``/opds``) the chapter reached is also
written to the Reader's own reading positions: the book read on an e-reader is
continued in the Reader where it was left.

KOReader does not send the password but its MD5, which says nothing against
the stored hash of the account's password. So the sign-in is the account's
email with a sync key made for it in Tools: a random one, kept as its MD5.
"""

import hashlib
import hmac
from pathlib import Path
import re
import secrets
import time
from typing import Any, Callable, Dict, Optional
from xml.etree import ElementTree as ET
import zipfile

from fastapi import APIRouter, Body, Header, Security
from fastapi.responses import JSONResponse
import sqlmodel as sq

from ..context import ctx
from ..dao import Artifact, Chapter, User
from ..dao.user import EXTRA_LOCK
from ..services import reader_state
from .security import ensure_user

router = APIRouter(prefix="/kosync", include_in_schema=False)

# what a user's ``extra`` keeps of all this: the key's MD5, the books downloaded
# from the catalog (by KOReader's name for the file) and the places KOReader sent
SECTION = "kosync"
# shortcut: a user's places are kept in their own row, newest MAX_DOCS of them;
# give them a table if anyone syncs more books than that
MAX_DOCS = 2000

_RE_FRAGMENT = re.compile(r"^/body/DocFragment\[(\d+)\]")
_RE_CHAPTER = re.compile(r"chapter_(\d+)\.xhtml$")
_UNAUTHORIZED = JSONResponse({"code": 2001, "message": "Unauthorized"}, status_code=401)


def document_id(file: Path) -> str:
    """KOReader's name for a file: the MD5 of 1 KB samples taken at 0, 1 KB, 4 KB, 16 KB…"""
    digest = hashlib.md5()
    with open(file, "rb") as stream:
        for offset in [0] + [1024 << (2 * i) for i in range(11)]:
            stream.seek(offset)
            sample = stream.read(1024)
            if not sample:
                break
            digest.update(sample)
    return digest.hexdigest()


def _edit(user_id: str, change: Callable[[Dict[str, Any], Dict[str, Any]], None]) -> None:
    """Let ``change(section, extra)`` alter what is kept for the user, and save it."""
    with EXTRA_LOCK, ctx.db.session() as sess:
        user = sess.get(User, user_id)
        if not user:
            return
        extra = dict(user.extra or {})
        section = dict(extra.get(SECTION) or {})
        change(section, extra)
        extra[SECTION] = section
        user.extra = extra
        sess.add(user)
        sess.commit()


def new_key(user_id: str) -> str:
    """A fresh sync key for the user (the one before stops working); only its MD5 is kept."""
    key = secrets.token_urlsafe(12)
    md5 = hashlib.md5(key.encode()).hexdigest()
    _edit(user_id, lambda section, _: section.update(key=md5))
    return key


def remember(user_id: str, book: Artifact) -> None:
    """Note which book a file handed to the user's e-reader is, for the places it sends back."""
    try:
        document = document_id(ctx.files.resolve(book.output_file))
    except OSError:
        return
    _edit(
        user_id,
        lambda section, _: section.update(
            books={**(section.get("books") or {}), document: book.id}
        ),
    )


def chapter_at(book: Artifact, progress: str) -> Optional[Chapter]:
    """The chapter a KOReader position (``/body/DocFragment[7]/…``) is in.

    The number is the place in the EPUB's reading order; the books made here
    name each chapter's file after its serial (``chapter_00012.xhtml``).
    """
    found = _RE_FRAGMENT.match(progress or "")
    if not found:
        return None
    try:
        with zipfile.ZipFile(ctx.files.resolve(book.output_file)) as epub:
            container = ET.fromstring(epub.read("META-INF/container.xml"))
            opf = next(
                el.attrib["full-path"] for el in container.iter() if "full-path" in el.attrib
            )
            package = ET.fromstring(epub.read(opf))
    except (OSError, KeyError, StopIteration, zipfile.BadZipFile, ET.ParseError):
        return None
    hrefs: Dict[str, str] = {}
    spine = []
    for el in package.iter():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "item":
            hrefs[el.get("id", "")] = el.get("href", "")
        elif tag == "itemref":
            spine.append(el.get("idref", ""))
    index = int(found.group(1)) - 1
    if not 0 <= index < len(spine):
        return None
    named = _RE_CHAPTER.search(hrefs.get(spine[index], ""))
    if not named:
        return None  # the cover, the contents or a volume's title page
    with ctx.db.session() as sess:
        return sess.exec(
            sq.select(Chapter).where(
                Chapter.novel_id == book.novel_id, Chapter.serial == int(named.group(1))
            )
        ).first()


def _signed_in(email: Optional[str], key: Optional[str]) -> Optional[User]:
    if not email or not key:
        return None
    with ctx.db.session() as sess:
        user = sess.exec(sq.select(User).where(User.email == email)).first()
    kept = ((user.extra or {}).get(SECTION) or {}).get("key") if user else None
    if not user or not user.is_active or not kept:
        return None
    return user if hmac.compare_digest(str(kept), key.lower()) else None


@router.post("/key")
def make_key(user: User = Security(ensure_user)) -> Dict[str, str]:
    return {"username": user.email, "key": new_key(user.id)}


@router.post("/users/create")
def register() -> JSONResponse:
    # accounts are made in the app; KOReader's "Register" has nothing to do here
    return JSONResponse(
        {"code": 2002, "message": "Make a sync key in the library's Tools, then use Login"},
        status_code=402,
    )


@router.get("/users/auth")
def authorize(
    x_auth_user: Optional[str] = Header(default=None),
    x_auth_key: Optional[str] = Header(default=None),
) -> JSONResponse:
    if not _signed_in(x_auth_user, x_auth_key):
        return _UNAUTHORIZED
    return JSONResponse({"authorized": "OK"})


@router.get("/syncs/progress/{document}")
def get_progress(
    document: str,
    x_auth_user: Optional[str] = Header(default=None),
    x_auth_key: Optional[str] = Header(default=None),
) -> JSONResponse:
    user = _signed_in(x_auth_user, x_auth_key)
    if not user:
        return _UNAUTHORIZED
    docs = ((user.extra or {}).get(SECTION) or {}).get("docs") or {}
    return JSONResponse(docs.get(document) or {})


@router.put("/syncs/progress")
def put_progress(
    body: Dict[str, Any] = Body(default={}),
    x_auth_user: Optional[str] = Header(default=None),
    x_auth_key: Optional[str] = Header(default=None),
) -> JSONResponse:
    user = _signed_in(x_auth_user, x_auth_key)
    if not user:
        return _UNAUTHORIZED
    document = str(body.get("document") or "")
    if not document or len(document) > 64:
        return JSONResponse({"code": 2003, "message": "Invalid request"}, status_code=403)
    now = int(time.time())
    place = {
        "document": document,
        "progress": str(body.get("progress") or "")[:512],
        "percentage": body.get("percentage")
        if isinstance(body.get("percentage"), (int, float))
        else 0,
        "device": str(body.get("device") or "")[:64],
        "device_id": str(body.get("device_id") or "")[:64],
        "timestamp": now,
    }

    book_id = (((user.extra or {}).get(SECTION) or {}).get("books") or {}).get(document)
    chapter: Optional[Chapter] = None
    if book_id:
        with ctx.db.session() as sess:
            book = sess.get(Artifact, book_id)
        chapter = chapter_at(book, place["progress"]) if book else None

    def keep(section: Dict[str, Any], extra: Dict[str, Any]) -> None:
        docs = dict(section.get("docs") or {})
        docs[document] = place
        newest = sorted(docs, key=lambda d: docs[d].get("timestamp", 0))[-MAX_DOCS:]
        section["docs"] = {d: docs[d] for d in newest}
        if chapter is None:
            return
        state = extra.get("reader_state") or {}
        at = (state.get("pos") or {}).get(chapter.novel_id)
        if isinstance(at, dict) and at.get("id") == chapter.id:
            return  # the Reader is in this chapter already: its place in it stays
        entry = {"id": chapter.id, "serial": chapter.serial, "ts": now * 1000, "scroll": 0}
        extra["reader_state"] = reader_state.merge(state, {"pos": {chapter.novel_id: entry}})

    _edit(user.id, keep)
    return JSONResponse({"document": document, "timestamp": now})
