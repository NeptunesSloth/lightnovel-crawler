"""Reference books (Kiwix .zim): the list, searching them, and getting more."""

from typing import Any, Dict, List

from fastapi import APIRouter, Body, Path, Query, Security
from fastapi.responses import Response

from ...dao import User
from ...exceptions import ServerError
from ...services import reference
from ..security import ensure_admin, ensure_user

router = APIRouter()


@router.get("", summary="The reference books in the library")
def list_books(user: User = Security(ensure_user)) -> Dict[str, Any]:
    return {
        "available": reference.available(),
        "folder": str(reference.folder()),
        "books": reference.books(),
    }


@router.get("/search", summary="Search the reference books")
def search_books(
    q: str = Query(min_length=1, max_length=200),
    book: str = Query(default=""),
    user: User = Security(ensure_user),
) -> List[Dict[str, str]]:
    if not reference.available():
        return []
    return reference.search(q, book)


@router.get("/catalog", summary="Books in the Kiwix catalog (needs a connection)")
def kiwix_catalog(
    q: str = Query(default="", max_length=200),
    lang: str = Query(default="", max_length=20),
    user: User = Security(ensure_admin),
) -> List[Dict[str, Any]]:
    try:
        return reference.catalog(q, lang)
    except Exception as error:
        raise ServerError(502, f"The Kiwix catalog could not be reached: {error}") from error


@router.get("/download", summary="How the reference download is going")
def download_status(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    return reference.status()


@router.post("/download", summary="Download a reference book from Kiwix")
def download_book(
    url: str = Body(embed=True), user: User = Security(ensure_admin)
) -> Dict[str, Any]:
    if not reference.available():
        raise ServerError(400, "Reference books cannot be read by this build")
    try:
        return reference.fetch(url)
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.delete("/download", summary="Stop the reference download (it carries on later)")
def stop_download(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    reference.stop()
    return reference.status()


@router.delete("/{book}", summary="Delete a reference book")
def delete_book(book: str = Path(), user: User = Security(ensure_admin)) -> Dict[str, bool]:
    try:
        reference.remove(book)
    except (KeyError, FileNotFoundError) as error:
        raise ServerError(404, "No such reference book") from error
    return {"ok": True}


@router.get("/{book}/icon", summary="A reference book's icon")
def book_icon(book: str = Path(), user: User = Security(ensure_user)) -> Response:
    picture = reference.icon(book)
    if picture is None:
        raise ServerError(404, "No icon")
    return Response(
        picture, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"}
    )
