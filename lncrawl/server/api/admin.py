import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import NamedTemporaryFile
from threading import Event
import time
from typing import Annotated, Any, Callable, Dict, List, Literal, Optional, Set, Union
import zipfile

from fastapi import APIRouter, Body, Query, Security
from fastapi.responses import FileResponse, Response
from sqlalchemy.engine import make_url
from starlette.background import BackgroundTask

from ...context import ctx
from ...dao import User
from ...exceptions import ServerError, ServerErrors
from ...utils.file_tools import format_size, writable_folder
from ..first_password import MAX_PASSWORD, set_admin_password
from ..models import (
    ConfigSection,
    ConfigUpdateRequest,
)
from ..models.activity import (
    DailyActiveUsers,
    DailyTypeCount,
    GlobalActivitySummary,
    TopUserActivity,
)
from ..models.library import (
    ImportFileRequest,
    ImportVideosRequest,
    LibraryExportRequest,
    LibraryMoveRequest,
    LibraryUseRequest,
    LibraryZipRequest,
    NewFolderRequest,
)
from ..security import DEFAULT_PASSWORD, ensure_admin

# The root router
router = APIRouter()


def _build_library(
    output: Path,
    nsfw: Literal["include", "exclude", "only"],
    complete_only: bool,
    left_out: List[str],
    progress: Optional[Callable[..., None]] = None,
    stop: Optional[Event] = None,
    unreadable: Optional[List[str]] = None,
    per_part: Optional[int] = None,
    part_path: Optional[Callable[[int, int], Path]] = None,
    written: Optional[List[Path]] = None,
    video: Literal["include", "exclude", "only"] = "include",
    kinds: Optional[Set[str]] = None,
    only_ids: Optional[Set[str]] = None,
) -> int:
    """Write the library zip to ``output``, or in parts; the number of books written."""
    from ...dao import Novel
    from ...services.library_export import build_library_zip

    def tags_for(novel_id: str) -> List[str]:
        with ctx.db.session() as sess:
            novel = sess.get(Novel, novel_id)
            return list(novel.tags) if novel else []

    def full_length(novel_id: Optional[str], url: Optional[str]) -> Optional[int]:
        if not novel_id and url:
            novel = ctx.novels.find_by_url(url)
            novel_id = novel.id if novel else None
        if not novel_id:
            return None
        report = ctx.chapters.completeness(novel_id)
        return report.total if report.complete else None

    from ...services.library_books import make_missing_books
    from ...services.library_videos import collect_series

    # a library-only download makes no e-books: without this the ZIP held only
    # the novels that happened to have one (189 of 571)
    made, failed = make_missing_books(complete_only, progress, stop, kinds, only_ids)
    if made or failed:
        ctx.logger.info(f"Library ZIP: made {made} e-book(s), {failed} could not be made")
    drive = ctx.books.folder() if ctx.books.plugged() else None
    # looked for even when they are left out: a series' old e-book (players
    # with no video behind them) is known by it, and kept out of the ZIP
    series = collect_series()
    return build_library_zip(
        ctx.files.resolve("."),
        output,
        more_novels=(drive / "novels",) if drive is not None else (),
        nsfw=nsfw,
        tags_for=tags_for,
        full_length=full_length if complete_only else None,
        left_out=left_out,
        progress=progress,
        stop=stop,
        unreadable=unreadable,
        per_part=per_part,
        part_path=part_path,
        written=written,
        series=series,
        video=video,
        kinds=kinds,
        only_ids=only_ids,
    )


@router.get(
    "/library/export",
    summary="Download all saved EPUBs and CBZs with an offline index, one copy per novel",
)
def export_library(
    nsfw: Literal["include", "exclude", "only"] = Query(
        default="include",
        description="Keep NSFW novels (include), leave them out (exclude), or export only them",
    ),
    complete_only: bool = Query(
        default=False,
        description="Only novels with every chapter downloaded, in a book that holds them all",
    ),
) -> FileResponse:
    # Built in the data folder, which can be moved to a roomier drive: the
    # system's temp folder is on the system drive, and a library zip is about
    # as big as every book in the library.
    exports = ctx.files.resolve("exports")
    exports.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=exports, prefix="library-", suffix=".zip", delete=False) as temp:
        output = Path(temp.name)
    try:
        left_out: List[str] = []
        count = _build_library(output, nsfw, complete_only, left_out)
        if not count:
            raise ServerErrors.no_books_to_export
        return FileResponse(
            output,
            media_type="application/zip",
            filename="library.zip",
            headers={"X-Books": str(count), "X-Left-Out": str(len(left_out))},
            background=BackgroundTask(output.unlink, missing_ok=True),
        )
    except BaseException:
        output.unlink(missing_ok=True)
        raise


@router.post(
    "/library/export",
    summary="Write all saved EPUBs and CBZs with an offline index straight to a folder",
)
def export_library_to_folder(body: LibraryExportRequest = Body()) -> Dict[str, Any]:
    """The library zip, written into a folder chosen on this machine and nowhere else."""
    return _zip_into(
        _zip_folder(body.save_dir),
        body.nsfw,
        body.complete_only,
        per_part=body.per_part,
        video=body.video,
        kinds=_chosen(body.kinds),
        only_ids=_chosen(body.novel_ids),
    )


def _chosen(values: Optional[List[Any]]) -> Optional[Set[str]]:
    """What was chosen for a ZIP, or None for "everything" (nothing chosen means that too)."""
    return {str(value) for value in values} if values else None


@router.get("/library/titles", summary="The titles a library ZIP could hold, to choose from")
def library_titles() -> Dict[str, Any]:
    """Every novel, manga, anime, film and show with something downloaded.

    For the page that makes the ZIP: what there is of each kind, and each
    title to tick. A video's size is given, as that is what makes a ZIP big.
    """
    import sqlmodel as sq

    from ...dao import Chapter, Novel
    from ...services.library_export import is_nsfw, kind_of_tags
    from ...services.library_videos import _video_files

    with ctx.db.session() as sess:
        novels = sess.exec(sq.select(Novel.id, Novel.title, Novel.manga, Novel.tags)).all()
        counted = sess.exec(
            sq.select(
                Chapter.novel_id,
                sq.func.count(),
                sq.func.sum(sq.case((sq.col(Chapter.is_done).is_(True), 1), else_=0)),
            ).group_by(sq.col(Chapter.novel_id))
        ).all()
    chapters = {novel_id: (int(total or 0), int(done or 0)) for novel_id, total, done in counted}
    titles: List[Dict[str, Any]] = []
    for novel_id, title, manga, tags in novels:
        total, done = chapters.get(novel_id, (0, 0))
        if not done:
            continue  # nothing of it is here to take
        tags = list(tags or [])
        # Only a title tagged as watched has videos to look for: a look in the
        # folder of each of 3000 novels is seconds on a drive that spins.
        own = {tag.strip().lower() for tag in tags}
        watched = bool(own & {"movie", "tv show"}) or "anime" in " ".join(own).split()
        videos = (
            [file for file in _video_files(novel_id) if file.suffix == ".mp4"] if watched else []
        )
        if videos:
            kind = kind_of_tags(tags)
        else:
            kind = "manga" if manga else "novel"
        titles.append(
            {
                "id": novel_id,
                "title": title,
                "kind": kind,
                "nsfw": is_nsfw(tags),
                "complete": done >= total,
                "done": done,
                "total": total,
                "size": sum(file.stat().st_size for file in videos),
            }
        )
    titles.sort(key=lambda item: str(item["title"]).lower())
    return {"titles": titles}


def _zip_folder(save_dir: Optional[str]) -> Path:
    """The folder to write the library zip in: the one chosen, else the data folder's exports."""
    if not save_dir:
        exports = ctx.files.resolve("exports")
        exports.mkdir(parents=True, exist_ok=True)
        return exports
    try:
        return writable_folder(save_dir)
    except (OSError, ValueError) as error:
        raise ServerErrors.invalid_input.with_extra(
            f"Cannot save the zip to {save_dir}: {error}"
        ) from error


def _zip_into(
    folder: Path,
    nsfw: Literal["include", "exclude", "only"],
    complete_only: bool,
    progress: Optional[Callable[..., None]] = None,
    stop: Optional[Event] = None,
    per_part: Optional[int] = None,
    video: Literal["include", "exclude", "only"] = "include",
    kinds: Optional[Set[str]] = None,
    only_ids: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    output = folder / "library.zip"
    counter = 1
    while output.exists():  # an earlier library zip there is never replaced
        output = folder / f"library-{time.strftime('%Y%m%d-%H%M%S')}-{counter}.zip"
        counter += 1
    # written under a temporary name: a half-written zip never looks finished
    writing = output.with_name(f"{output.name}.part")
    left_out: List[str] = []
    unreadable: List[str] = []
    # earlier parts there are never replaced either
    prefix = "library"
    if any(folder.glob("library-part-*.zip")):
        prefix = f"library-{time.strftime('%Y%m%d-%H%M%S')}"

    def part_path(number: int, parts: int) -> Path:
        width = max(2, len(str(parts)))
        return folder / f"{prefix}-part-{number:0{width}d}-of-{parts:0{width}d}.zip"

    written: List[Path] = []
    try:
        count = _build_library(
            writing,
            nsfw,
            complete_only,
            left_out,
            progress,
            stop,
            unreadable,
            per_part=per_part,
            part_path=part_path,
            written=written,
            video=video,
            kinds=kinds,
            only_ids=only_ids,
        )
        if not count:
            raise ServerErrors.no_books_to_export
        if not written:
            os.replace(writing, output)
    except BaseException:
        writing.unlink(missing_ok=True)
        raise
    files = written or [output]
    return {
        "file": str(files[0]),
        "files": [str(file) for file in files],
        "parts": len(written),
        "size": sum(file.stat().st_size for file in files),
        "books": count,
        "left_out": len(left_out),
        "left_out_titles": sorted(left_out, key=str.lower)[:50],
        "unreadable": len(unreadable),
        "unreadable_titles": sorted(unreadable, key=str.lower)[:50],
    }


@router.post("/library/zip", summary="Start making the library ZIP in the background")
def start_library_zip(body: LibraryZipRequest = Body()) -> Dict[str, Any]:
    """Like `POST /library/export`, without waiting for it: follow it with `GET /library/zip`.

    With no folder given, the ZIP is kept in the data folder's exports, to be
    fetched from `GET /library/zip/file` when it is done.
    """
    folder = _zip_folder((body.save_dir or "").strip() or None)

    def work(progress: Callable[..., None], stop: Event) -> Dict[str, Any]:
        return _zip_into(
            folder,
            body.nsfw,
            body.complete_only,
            progress,
            stop,
            body.per_part,
            body.video,
            _chosen(body.kinds),
            _chosen(body.novel_ids),
        )

    try:
        return ctx.library_zip.start(work)
    except ValueError as error:
        raise ServerErrors.invalid_input.with_extra(str(error)) from error


@router.get("/library/zip", summary="How far the library ZIP has got")
def library_zip_status() -> Dict[str, Any]:
    return ctx.library_zip.status()


@router.delete("/library/zip", summary="Stop making the library ZIP")
def stop_library_zip() -> Dict[str, Any]:
    return ctx.library_zip.stop()


@router.get("/library/zip/file", summary="Download the library ZIP last made in the data folder")
def library_zip_file(
    part: Annotated[int, Query(ge=1, description="Which part, of a library made in parts")] = 1,
) -> FileResponse:
    status = ctx.library_zip.status()
    # the parts finished are there to fetch even when a later one stopped or failed
    files = status.get("files") or status.get("files_done") or [status.get("file") or ""]
    if part > len(files):
        raise ServerErrors.no_such_file
    file = Path(str(files[part - 1]))
    exports = ctx.files.resolve("exports")
    done = status.get("state") == "done" or bool(status.get("files_done"))
    if not done or file.parent != exports or not file.is_file():
        raise ServerErrors.no_such_file
    name = file.name if len(files) > 1 else "library.zip"
    return FileResponse(file, media_type="application/zip", filename=name)


@router.get("/library/location", summary="Where the library is, and any move under way")
def library_location() -> Dict[str, Any]:
    return ctx.library_move.status()


# Room wanted on the library's drive for an import, per byte of the file: each
# book is kept as it came as well as read into chapters and pages.
IMPORT_ROOM = 2.0


@router.post("/import-file", summary="Import a ZIP or e-book from this computer, where it is")
def import_file(
    body: ImportFileRequest = Body(),
    user: User = Security(ensure_admin),
) -> Any:
    """Import a file already on this computer without uploading it.

    An upload of a library ZIP of hundreds of gigabytes was copied twice on its
    way in (by the web server to the system's temp folder, then into the
    library) and refused past 8 GB. This reads the file where it is, and leaves
    it there.
    """
    from ...services.importer import format_of

    file = Path(body.path.strip()).expanduser()
    if not file.is_absolute() or not file.is_file():
        raise ServerErrors.invalid_input.with_extra(f"{file} cannot be found")
    if file.suffix.lower() != ".zip" and format_of(file.name) is None:
        raise ServerErrors.invalid_input.with_extra(f"{file.name} is not a ZIP or an e-book")
    size = file.stat().st_size
    library = ctx.config.app.app_dir
    try:
        free = shutil.disk_usage(library).free
    except OSError:
        free = None
    need = int(size * IMPORT_ROOM) + 1024 * 1024 * 1024
    books = getattr(ctx, "books", None)
    drive = books.new_books_folder() if books is not None else None
    if drive is not None:  # the books go to a drive of their own: that is where room is needed
        library = drive
        try:
            free = shutil.disk_usage(drive).free
        except OSError:
            free = None
    if free is not None and free < need:
        raise ServerErrors.invalid_input.with_extra(
            f"The library's drive ({library}) has {format_size(free)} free, and importing "
            f"{file.name} ({format_size(size)}) needs about {format_size(need)}. Move the "
            "library to a bigger drive first (Library and drives): an empty one moves in moments"
        )
    return ctx.jobs.import_archive(
        user,
        archive_file=str(file),
        archive_name=file.name,
        archive_size=size,
        keep_archive=True,
    )


@router.post("/import-videos", summary="Add a film or a show from this computer to the library")
def import_videos(
    body: ImportVideosRequest = Body(),
    user: User = Security(ensure_admin),
) -> Any:
    """Add a video file as a film, or a folder of them as a show, to watch in the Reader.

    An MP4 on the library's own drive is linked, not copied; another kind is
    put into an MP4. Followed like an import: `GET /job/{id}`.
    """
    from ...services.own_videos import PLAYS_AS_IS, plans

    path = Path(body.path.strip()).expanduser()
    if not path.is_absolute():
        raise ServerErrors.invalid_input.with_extra(f"{path} cannot be found")
    try:
        titles = plans(path, (body.title or "").strip() or None, body.kind)
    except ValueError as error:
        raise ServerErrors.invalid_input.with_extra(str(error)) from error
    library = ctx.files.resolve("novels")
    library.mkdir(parents=True, exist_ok=True)
    # room is needed for what cannot be linked: another drive, or another kind of video
    try:
        same_drive = os.stat(path).st_dev == os.stat(library).st_dev
        copied = sum(
            episode.file.stat().st_size
            for found in titles
            for episode in found.episodes
            if not same_drive or episode.file.suffix.lower() not in PLAYS_AS_IS
        )
        free = shutil.disk_usage(library).free
    except OSError:
        copied, free = 0, None
    if free is not None and copied and free < copied + 1024 * 1024 * 1024:
        raise ServerErrors.invalid_input.with_extra(
            f"The library's drive has {format_size(free)} free, and adding {path.name} "
            f"needs about {format_size(copied)}. Move the library to a bigger drive first "
            "(Library and drives)"
        )
    one = titles[0] if len(titles) == 1 else None
    return ctx.jobs.import_archive(
        user,
        archive_file=str(path),
        archive_name=one.title if one else f"{len(titles)} films from {path.name}",
        archive_size=sum(found.size for found in titles),
        keep_archive=True,
        videos={
            # a folder of films keeps each film's own name: no one title for all of them
            "title": one.title if one else None,
            "kind": one.kind if one else "movie",
            "titles": len(titles),
            "episodes": sum(len(found.episodes) for found in titles),
            "seasons": len(one.seasons) if one and one.kind == "tv" else 0,
            "delete_originals": body.delete_originals,
        },
    )


@router.get("/folders", summary="The folders in a folder on this computer, to pick one")
def list_folders(
    path: Optional[str] = Query(default=None, description="Blank: the drives and own folders"),
    files: Optional[str] = Query(
        default=None, description="List files ending so as well, e.g. .zip,.epub"
    ),
) -> Dict[str, Any]:
    from ...utils.folders import list_folder

    suffixes = tuple(s.strip() for s in (files or "").split(",") if s.strip())
    try:
        return list_folder(path, suffixes)
    except ValueError as error:
        raise ServerErrors.invalid_input.with_extra(str(error)) from error


@router.post("/folders", summary="Make a folder on this computer")
def make_folder(body: NewFolderRequest = Body()) -> Dict[str, Any]:
    from ...utils.folders import new_folder

    try:
        return {"path": new_folder(body.path, body.name)}
    except ValueError as error:
        raise ServerErrors.invalid_input.with_extra(str(error)) from error


@router.get("/library/places", summary="Drives the library could go to, and libraries on them")
def library_places() -> Dict[str, Any]:
    return ctx.library_move.places()


@router.post("/library/move", summary="Move the whole library to a folder on another drive")
def move_library(body: LibraryMoveRequest = Body()) -> Dict[str, Any]:
    """Copy the library to ``folder`` while downloads are paused.

    The library stays in use where it is until the copy is complete; the next
    start of the app switches to the new folder and removes the old copy.
    """
    try:
        return ctx.library_move.start(body.folder.strip())
    except (OSError, ValueError) as error:
        raise ServerErrors.invalid_input.with_extra(
            f"Cannot move the library to {body.folder}: {error}"
        ) from error


@router.post("/library/use", summary="Run from a library that is already in another folder")
def use_library(body: LibraryUseRequest = Body()) -> Dict[str, Any]:
    """From the next start, use the library already in ``folder``.

    For a library on a drive that outlived the computer it was made on. Nothing
    is copied, and the library in use now is left where it is.
    """
    try:
        return ctx.library_move.use_existing(body.folder.strip())
    except (OSError, ValueError) as error:
        raise ServerErrors.invalid_input.with_extra(
            f"Cannot use the library in {body.folder}: {error}"
        ) from error


@router.delete("/library/move", summary="Cancel a move; the library stays where it is")
def cancel_library_move() -> Dict[str, Any]:
    return ctx.library_move.cancel()


BACKUP_DESKTOP_LIMIT = 2 * 1024 * 1024 * 1024


@router.post("/backup", summary="Create a full backup zip (database + downloaded library)")
def create_backup() -> Dict[str, Any]:
    """Zip a consistent snapshot of the database plus the whole novels library.

    Stored (not compressed) for speed — chapter JSON and JPEGs barely compress.
    The zip lands in the exports folder and is also copied to the Desktop when
    one exists. Restore = extract into the data folder while the app is closed.
    """
    from ...services.scheduler.handlers.export_source import _copy_to_desktop

    exports = ctx.files.resolve("exports")
    exports.mkdir(parents=True, exist_ok=True)
    name = f"backup-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    final = exports / name
    # With the books on a drive of their own, the folder here holds only
    # covers for those novels: a "backup of the whole library" without the
    # drive plugged in would hold no books and say it had worked.
    drive = ctx.books.folder()
    if drive is not None and not ctx.books.plugged():
        raise ServerError(
            503, f"The books are on {drive}, which is not plugged in: plug it in to back them up"
        )
    # written under another name: one cut short (no room, a pulled cable) used
    # to be left as "the latest backup"
    out = final.with_name(f"{name}.part")

    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as zf:
        # a consistent DB snapshot via SQLite's online backup API (safe mid-run)
        if ctx.db.engine.dialect.name == "sqlite":
            db_path = make_url(ctx.config.db.url).database
            if db_path:
                tmp = out.with_suffix(".db-snapshot")
                src = sqlite3.connect(db_path)
                dst = sqlite3.connect(str(tmp))
                try:
                    with dst:
                        src.backup(dst)
                finally:
                    src.close()
                    dst.close()
                zf.write(tmp, arcname=f"database/{Path(db_path).name}")
                tmp.unlink()
        # every downloaded novel: chapters, images, covers
        written = set()
        folders = [ctx.files.resolve("novels")]
        if drive is not None:
            folders.append(drive / "novels")
        for novels_dir in folders:
            if not novels_dir.is_dir():
                continue
            for f in novels_dir.rglob("*"):
                arcname = f"novels/{f.relative_to(novels_dir).as_posix()}"
                if arcname not in written and f.is_file():
                    written.add(arcname)
                    zf.write(f, arcname=arcname)

    os.replace(out, final)
    size = final.stat().st_size
    # a copy on the Desktop only when it is small: the Desktop is on the system
    # drive (often synced), the one a big library was moved away from
    saved_to = _copy_to_desktop(final, name) if size < BACKUP_DESKTOP_LIMIT else None
    return {"file": name, "size": size, "saved_to": saved_to}


@router.get("/backup/file", summary="Download the most recent backup zip")
def download_backup() -> FileResponse:
    exports = ctx.files.resolve("exports")
    backups = sorted(exports.glob("backup-*.zip")) if exports.is_dir() else []
    if not backups:
        raise ServerErrors.no_such_file
    latest = backups[-1]
    return FileResponse(latest, media_type="application/zip", filename=latest.name)


# sync on purpose: downloads from the repository, so it runs in the thread pool
@router.post("/update-sources", summary="Update sources from the repository")
def update() -> int:
    return ctx.admin.update_sources()


@router.post("/soft-restart", summary="Reload application context and restart the scheduler")
def soft_restart() -> None:
    ctx.admin.soft_restart()


@router.get("/runner/status", summary="Get runner status")
def status() -> bool:
    return bool(ctx.scheduler.running)


@router.post("/runner/start", summary="Start the runner")
def start() -> bool:
    ctx.scheduler.start()
    return True


@router.post("/runner/stop", summary="Stops the runner")
def stop() -> bool:
    ctx.scheduler.stop()
    return True


@router.get(
    "/configs",
    summary="List application configs",
)
def list_configs() -> List[ConfigSection]:
    return ctx.admin.config_sections()


@router.patch(
    "/configs",
    summary="Update application configs",
)
def patch_configs(
    body: List[ConfigUpdateRequest] = Body(...),
) -> None:
    ctx.admin.update_config(body)


ActivityDataType = Literal["summary", "dau", "type-trend", "top-users"]


@router.get("/activity", summary="Get admin activity dashboard data", response_model=None)
def get_activity_data(
    type: ActivityDataType = Query(..., description="Which dataset to return"),
    days: int = Query(default=30, ge=1, le=365),
    limit: int = Query(default=20, ge=1, le=100),  # only used when type="top-users"
) -> Union[
    GlobalActivitySummary, List[DailyActiveUsers], List[DailyTypeCount], List[TopUserActivity]
]:
    if type == "summary":
        return ctx.activity.get_admin_summary(days)
    elif type == "dau":
        return ctx.activity.get_admin_dau(days)
    elif type == "type-trend":
        return ctx.activity.get_admin_type_trend(days)
    else:
        return ctx.activity.get_admin_top_users(days, limit)


@router.get("/extras", summary="Duplicate novels, old e-books and leftover files to clean up")
def find_extras(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import extras

    return extras.find()


@router.post("/extras", summary="Clean up the chosen kinds of extras, in the background")
def clean_extras(
    kinds: List[str] = Body(embed=True),
    user: User = Security(ensure_admin),
) -> Dict[str, Any]:
    from ...services import extras

    try:
        return extras.start(kinds)
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.get("/browse/sites", summary="The sites that can be searched, by kind")
def browse_sites(user: User = Security(ensure_admin)) -> List[Dict[str, Any]]:
    from ...services import browse

    return browse.sites()


@router.get("/browse/popular", summary="A page of what is popular on one site")
def browse_popular(
    site: str = Query(description="The site's domain"),
    page: int = Query(default=1, ge=1, le=500),
    kind: str = Query(default="", description="Only this kind, where the site sorts by it"),
    user: User = Security(ensure_admin),
) -> List[Dict[str, Any]]:
    from ...services import browse

    try:
        return browse.popular(user.id, site, page, kind)
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.get("/browse/search", summary="Search one site")
def browse_search(
    site: str = Query(description="The site's domain"),
    q: str = Query(description="What to search for"),
    user: User = Security(ensure_admin),
) -> List[Dict[str, Any]]:
    from ...services import browse

    try:
        return browse.search(user.id, site, q)
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.get("/browse/cover", summary="A cover picture, fetched the way its site asks for it")
def browse_cover(
    site: str = Query(description="The site's domain"),
    url: str = Query(description="The picture's address"),
    user: User = Security(ensure_admin),
) -> Response:
    from ...services import browse

    try:
        data = browse.cover(user.id, site, url)
    except Exception as error:
        raise ServerError(404, f"No cover: {error}") from error
    kind = (
        "image/webp"
        if data[8:12] == b"WEBP"
        else "image/png"
        if data[:4] == b"\x89PNG"
        else "image/jpeg"
    )
    return Response(
        content=data, media_type=kind, headers={"Cache-Control": "private, max-age=3600"}
    )


@router.get("/browse/look", summary="A series' details and everything it has, nothing added")
def browse_look(
    url: str = Query(description="The series' link"),
    user: User = Security(ensure_admin),
) -> Dict[str, Any]:
    from ...services import browse

    try:
        return browse.look(user.id, url)
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.post("/browse/get-many", summary="Download each of these series in full")
def browse_get_many(
    urls: List[str] = Body(embed=True),
    user: User = Security(ensure_admin),
) -> Dict[str, Any]:
    from ...services import browse

    try:
        return browse.get_many(user, urls)
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.post("/browse/get", summary="Download a series: all of it, or only the chapters named")
def browse_get(
    url: str = Body(embed=True),
    serials: Optional[List[int]] = Body(default=None, embed=True),
    user: User = Security(ensure_admin),
) -> Dict[str, Any]:
    from ...services import browse

    try:
        return browse.get(user, url, serials)
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.get("/peek", summary="A look at a novel's first chapter, nothing saved")
def peek(
    url: str = Query(description="The novel's link"),
    user: User = Security(ensure_admin),
) -> Dict[str, Any]:
    from ...services import peek as peeking

    try:
        return peeking.look(user.id, url)
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.get("/webp/preview", summary="Three pages of a manga as they are and as WebP")
def webp_preview(
    title: str = Query(description="Part of the manga's title"),
    user: User = Security(ensure_admin),
) -> Dict[str, Any]:
    from ...services import webp_pages

    try:
        return webp_pages.preview(title)
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.post("/webp", summary="Convert manga pages to WebP, in the background")
def webp_start(
    novel_id: str = Body(default="", embed=True),
    include_fileonly: bool = Body(default=False, embed=True),
    user: User = Security(ensure_admin),
) -> Dict[str, Any]:
    from ...services import webp_pages

    return webp_pages.start(novel_id, include_fileonly)


@router.delete("/webp", summary="Stop converting pages (what is done stays done)")
def webp_stop(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import webp_pages

    return webp_pages.stop()


@router.get("/webp/status", summary="How far converting pages has got")
def webp_status(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import webp_pages

    return webp_pages.status()


@router.get("/extras/status", summary="How far cleaning up extras has got")
def extras_status(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import extras

    return extras.status()


@router.get("/offline", summary="Whether offline mode is on (nothing is fetched from the internet)")
def offline_status(user: User = Security(ensure_admin)) -> Dict[str, bool]:
    from ...services import offline

    return {"on": offline.is_on()}


@router.put("/offline", summary="Turn offline mode on or off")
def offline_turn(
    on: bool = Body(embed=True), user: User = Security(ensure_admin)
) -> Dict[str, bool]:
    from ...services import offline

    offline.turn(on)
    return {"on": offline.is_on()}


@router.get("/deployment", summary="Is the library ready to be used with no internet?")
def deployment_check(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    import sqlmodel as sq

    from ...dao import Job, Novel
    from ...enums import JobStatus
    from ...services import hls, mirror, offline, unfinished
    from ...services.binder.calibre import has_local_calibre

    found = unfinished.find()
    with ctx.db.session() as sess:
        titles = sess.scalar(sq.select(sq.func.count()).select_from(Novel))
        waiting = sess.scalar(
            sq.select(sq.func.count())
            .select_from(Job)
            .where(
                Job.parent_job_id.is_(None),  # type: ignore[union-attr]
                Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),  # type: ignore[attr-defined]
            )
        )
    try:
        free: Optional[int] = shutil.disk_usage(ctx.config.app.app_dir).free
    except OSError:
        free = None
    copy = mirror.status()
    return {
        "offline": offline.is_on(),
        "calibre": has_local_calibre(),
        "ffmpeg": bool(hls.ffmpeg()),
        "titles": titles or 0,
        "details_only": found["details_only"],
        "partial": found["partial"],
        "downloads_waiting": waiting or 0,
        "free": free,
        "second_copy": bool(copy.get("folder")),
        "second_copy_last": copy.get("last"),
    }


@router.get("/swap", summary="How the swap with a USB stick is going")
def swap_status(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import swap

    return swap.status()


@router.post("/swap", summary="Swap titles and ratings with a USB stick")
def swap_start(
    folder: str = Body(),
    name: str = Body(),
    adult: bool = Body(default=False),
    user: User = Security(ensure_admin),
) -> Dict[str, Any]:
    from ...services import swap

    try:
        return swap.start(folder, name, adult, user.extra or {})
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.delete("/swap", summary="Stop the swap (what was copied stays)")
def swap_stop(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import swap

    swap.stop()
    return swap.status()


@router.get("/podcasts", summary="How getting podcasts is going")
def podcasts_status(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import podcasts

    return podcasts.status()


@router.post("/podcasts", summary="Follow a podcast by its feed address")
def podcasts_follow(
    url: str = Body(embed=True), user: User = Security(ensure_admin)
) -> Dict[str, Any]:
    from ...services import podcasts

    try:
        return podcasts.follow(url.strip())
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.get("/import-audio", summary="How adding music or audiobooks is going")
def import_audio_status(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import own_audio

    return own_audio.status()


@router.post("/import-audio", summary="Add music or audiobooks from this computer")
def import_audio(
    path: str = Body(),
    kind: str = Body(default="music"),
    user: User = Security(ensure_admin),
) -> Dict[str, Any]:
    from ...services import own_audio

    try:
        return own_audio.start(Path(path.strip()).expanduser(), kind)  # type: ignore[arg-type]
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.get("/games", summary="The games on this computer, each checked for playing offline")
def games_list(user: User = Security(ensure_admin)) -> List[Dict[str, Any]]:
    from ...services import own_games

    return own_games.listed()


@router.post("/games", summary="Add a game, or each game in a folder of them")
def games_add(path: str = Body(embed=True), user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import own_games

    try:
        return own_games.add(Path(path.strip()).expanduser())
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.delete("/games", summary="Take a game off the list (its files stay)")
def games_remove(
    folder: str = Body(embed=True), user: User = Security(ensure_admin)
) -> List[Dict[str, Any]]:
    from ...services import own_games

    return own_games.remove(folder)


@router.post("/games/play", summary="Start a game on this computer")
def games_play(folder: str = Body(embed=True), user: User = Security(ensure_admin)) -> bool:
    from ...services import own_games

    try:
        own_games.play(folder)
    except (ValueError, OSError) as error:
        raise ServerError(400, str(error)) from error
    return True


@router.get("/import-comics", summary="How adding comics is going")
def import_comics_status(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import own_comics

    return own_comics.status()


@router.post("/import-comics", summary="Add CBZ and CBR comics from this computer")
def import_comics(
    path: str = Body(embed=True),
    user: User = Security(ensure_admin),
) -> Dict[str, Any]:
    from ...services import own_comics

    try:
        return own_comics.start(Path(path.strip()).expanduser())
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.get("/watch", summary="The download folders being watched, and what was added lately")
def watch_list(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import watch_folders

    return watch_folders.status()


@router.post("/watch", summary="Watch a download folder: add what lands in it")
def watch_add(path: str = Body(embed=True), user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import watch_folders

    try:
        return watch_folders.add(Path(path.strip()).expanduser())
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.delete("/watch", summary="Stop watching a folder (its files stay)")
def watch_remove(
    path: str = Body(embed=True), user: User = Security(ensure_admin)
) -> Dict[str, Any]:
    from ...services import watch_folders

    return watch_folders.remove(path)


@router.get("/iphone", summary="How getting videos ready for the iPhone is going")
def iphone_status(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import iphone

    return {**iphone.status(), "has_itunes": iphone.itunes_folder() is not None}


@router.delete("/iphone", summary="Stop getting videos ready for the iPhone")
def iphone_stop(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import iphone

    iphone.stop()
    return iphone.status()


@router.get("/audiobook", summary="How making an audiobook is going")
def audiobook_status(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import audiobook

    return audiobook.status()


@router.delete("/audiobook", summary="Stop making the audiobook")
def audiobook_stop(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import audiobook

    audiobook.stop()
    return audiobook.status()


@router.post("/audiobook/folder", summary="Open the folder the audiobooks are saved in")
def audiobook_folder(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import audiobook

    audiobook.show_folder()
    return {"folder": str(audiobook.folder())}


@router.get("/grab-all", summary="How grabbing everything while there is a connection is going")
def grab_all_status(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import grab_all

    return grab_all.status()


@router.post("/grab-all", summary="Get everything that needs a connection, in one go")
def grab_all_start(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import grab_all

    try:
        return grab_all.start(user)
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.post("/deploy-plan", summary="Plan what to fetch to fill a deployment")
def deploy_plan(
    months: float = Body(default=6),
    hours: float = Body(default=2),
    kinds: List[str] = Body(default=["novel", "manga", "anime", "tv", "movie"]),
    space_gb: float = Body(default=0),
    adult: bool = Body(default=False),
    user: User = Security(ensure_admin),
) -> Dict[str, Any]:
    from ...services import deploy_plan

    try:
        return deploy_plan.plan(months, hours, kinds, space_gb, adult, user.extra or {})
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.get("/take-in", summary="How taking in another library's titles is going")
def take_in_status(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import library_merge

    return library_merge.status()


@router.post("/take-in", summary="Take in the titles another library has that this one lacks")
def take_in_start(
    folder: str = Body(embed=True), user: User = Security(ensure_admin)
) -> Dict[str, Any]:
    from ...services import library_merge

    try:
        return library_merge.start(folder)
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.delete("/take-in", summary="Stop taking in another library")
def take_in_stop(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import library_merge

    library_merge.stop()
    return library_merge.status()


def _other_devices() -> Dict[str, Any]:
    from .. import webview

    on = ctx.config.server.other_devices
    bound = webview.BOUND_HOST
    return {
        "on": on,
        "weak_password": ctx.config.app.admin_password == DEFAULT_PASSWORD,
        # the desktop app listens as it did when it started
        "restart_needed": bound is not None and on != (bound != "127.0.0.1"),
    }


@router.get("/other-devices", summary="Whether phones and other computers may open the app")
def other_devices_status(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    return _other_devices()


@router.put("/other-devices", summary="Let other devices in (needs a real admin password)")
def other_devices_turn(
    on: bool = Body(embed=True),
    password: str = Body(default="", embed=True),
    user: User = Security(ensure_admin),
) -> Dict[str, Any]:
    if on and ctx.config.app.admin_password == DEFAULT_PASSWORD:
        if not 8 <= len(password) <= MAX_PASSWORD or password == DEFAULT_PASSWORD:
            raise ServerError(
                422,
                f"Choose a password of 8 to {MAX_PASSWORD} characters "
                "before letting other devices in",
            )
        set_admin_password(ctx, password)
    ctx.config.server.other_devices = on
    return _other_devices()


@router.get("/second-copy", summary="The second copy of the library on another drive")
def second_copy_status(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import mirror

    return mirror.status()


@router.put("/second-copy", summary="Choose the folder for the second copy (empty: keep none)")
def second_copy_choose(
    folder: str = Body(embed=True), user: User = Security(ensure_admin)
) -> Dict[str, Any]:
    from ...services import mirror

    try:
        return mirror.choose(folder)
    except (ValueError, OSError) as error:
        raise ServerError(400, str(error)) from error


@router.post("/second-copy", summary="Bring the second copy up to date now, in the background")
def second_copy_start(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import mirror

    try:
        return mirror.start()
    except ValueError as error:
        raise ServerError(400, str(error)) from error


@router.get("/covers", summary="Novels whose cover the app drew because the real one failed")
def find_stand_in_covers(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import covers

    return covers.find()


@router.post("/covers", summary="Fetch those covers again from their sites, in the background")
def fetch_stand_in_covers(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import covers

    return covers.start(user.id)


@router.get("/covers/status", summary="How far fetching covers again has got")
def stand_in_covers_status(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import covers

    return covers.status()


@router.get("/ranks", summary="Sites whose ranking can be read, and how reading them goes")
def rank_status(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import ranking

    return {"sites": ranking.rankable_sites(), "reading": ranking.status()}


@router.post(
    "/ranks", summary="Read each site's popularity ranking into the library, in the background"
)
def read_ranks(user: User = Security(ensure_admin)) -> Dict[str, Any]:
    from ...services import ranking

    return ranking.start(user.id)
