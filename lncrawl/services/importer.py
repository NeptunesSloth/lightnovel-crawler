"""Read novels back in from archives someone already has.

An airgapped machine cannot download anything, so the ebooks carried over on a
USB stick are the only copy of a library there. This reads those files back into
the database: an export zip full of ebooks, a single ebook, or the nested zip a
json/text artifact comes as.

How much comes back depends on the format. An EPUB this app wrote carries
everything needed to rebuild the entry — the novel id as the package
identifier, the source URL on the intro page, one XHTML per chapter, and the
volume pages the chapters follow in the spine — so the novel is readable again
rather than merely on file. A json artifact carries the same thing as data and
is the most faithful of all. Manga comes back with its pages: the images an
EPUB's chapters show, and the pages of a CBZ (one chapter per folder, or per
chapter number in the page names this app writes), are stored as chapter images
so the Reader can show them. A PDF with text in it comes back as that text, cut
into chapters by its own list of contents. Formats whose text cannot be
recovered (mobi, a PDF of scanned pages)
are kept as artifacts against the novel they name, which at least puts them back
in the library and on the download list.

Imports are matched to existing novels by source URL, so re-importing an archive
updates what is already there instead of duplicating it. An import only adds to
a novel already in the library: chapters missing from the ebook (an older copy,
or one exported before every chapter was downloaded) are kept, not deleted.
"""

from collections import Counter
from dataclasses import dataclass, field
import hashlib
import html
import io
import json
import logging
from pathlib import Path
import posixpath
import re
import shutil
import tempfile
from threading import Event
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple, Union
import uuid
import xml.etree.ElementTree as ET
import zipfile

from sqlalchemy.exc import IntegrityError
import sqlmodel as sq

from ..context import ctx
from ..core import Chapter as CrawlerChapter, Volume as CrawlerVolume
from ..dao import Artifact, Chapter, ChapterImage, Novel, OutputFormat
from ..exceptions import AbortedException
from ..utils.file_tools import atomic_write, natural_key, safe_filename
from ..utils.url_tools import extract_host
from . import novel_fix
from .series_format import RE_VIDEO_FILE, SERIES_FILE, SERIES_FORMAT, VIDEO_DIR

logger = logging.getLogger(__name__)

# Where a novel with no recoverable source URL is filed. It has to be a URL
# because that column is the unique key every novel is matched on, and it has to
# be stable so a second import of the same book updates the first rather than
# landing beside it.
IMPORTED_HOST = "imported.local"
CBZ_ABOUT = "lncrawl.json"  # see binder/cbz.py

# Guard against an archive that expands far beyond its size. A manga EPUB or CBZ
# can run to gigabytes, so this matches the largest upload accepted.
MAX_MEMBER_BYTES = 8 * 1024 * 1024 * 1024

# Windows refuses a write for a moment while another program has the file (an
# antivirus scan of a new file, the search indexer): the working copy of a big
# book is tried this many times in a folder, a little longer apart each time.
SPOOL_TRIES = 3
SPOOL_WAIT = 0.5
# how long to wait before opening a ZIP again that stopped being readable
REOPEN_WAIT = 3.0
# reopens in a row that did not help, after which the rest of the books are not waited on
REOPEN_GIVE_UP = 2

# A member above this is copied to a temporary file and read from there rather
# than held in memory whole.
SPOOL_BYTES = 64 * 1024 * 1024

# Files an archive carries beside its books: the library export's README.txt
# would otherwise be read as a text ebook and filed as a novel called README.
_RE_NOT_A_BOOK = re.compile(r"^(readme|license|licence|changelog)\b", re.I)

_IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif")

# The page names this app's CBZ uses: chapter serial, then page number.
_RE_CBZ_PAGE = re.compile(r"^(\d{5})_(\d{4})\.\w+$")
_RE_IMAGE_ID = re.compile(r"^[0-9a-f]{32}$")

_CONTAINER = "META-INF/container.xml"
_NS = {
    "c": "urn:oasis:names:tc:opendocument:xmlns:container",
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
}

# formats whose title is, or may be, no more than the file's name
_NAMED_BY_FILE = (OutputFormat.cbz, OutputFormat.pdf)
# pages of an e-book that are not reading matter, whoever made it
_RE_NOT_READ = re.compile(
    r"^(front(_?cover|matter)?|cover(_?page)?|nav|toc)[\W_\d]*\.x?html?$", re.I
)
_RE_CHAPTER_FILE = re.compile(r"chapter_(\d+)\.x?html?$", re.I)
_RE_VOLUME_FILE = re.compile(r"volume_(\d+)\.x?html?$", re.I)

# `Title.json.zip` and `Title.txt.zip` are archives in their own right, so the
# last suffix alone does not say what they hold.
_DOUBLE_SUFFIX = {
    ".json.zip": OutputFormat.json,
    ".txt.zip": OutputFormat.text,
}
_SUFFIX_FORMAT = {f".{fmt.value}": fmt for fmt in OutputFormat}
_SUFFIX_FORMAT[".txt"] = OutputFormat.text


# A book as it was handed over: in memory, or spooled to a file when large.
Payload = Union[bytes, Path]


@dataclass
class ParsedChapter:
    serial: int
    title: str
    body: str
    volume: Optional[int] = None
    images: List[str] = field(default_factory=list)


@dataclass
class ParsedBook:
    """What could be recovered from one ebook."""

    title: str
    source_url: Optional[str] = None
    identifier: Optional[str] = None
    authors: Optional[str] = None
    synopsis: Optional[str] = None
    language: Optional[str] = None
    rtl: bool = False
    tags: List[str] = field(default_factory=list)
    cover: Optional[bytes] = None
    volumes: List[Tuple[int, str]] = field(default_factory=list)
    chapters: List[ParsedChapter] = field(default_factory=list)
    # image id -> member of the book's own zip that holds it
    images: Dict[str, str] = field(default_factory=dict)
    manga: bool = False
    # known by what is in it: its title is only a file's name, or what a program wrote
    by_content: bool = False
    # its chapters' numbers are their places in the book, not told by the book itself
    renumbered: bool = False


@dataclass
class ImportStats:
    novels: int = 0
    chapters: int = 0
    updated: int = 0
    attached: int = 0
    failed: int = 0
    books: int = 0  # books in the archive, once it has been looked through
    read: int = 0  # of those, the ones done with
    # bytes of the archive's books, and of those the bytes gone through: books
    # differ in size by thousands of times, so this is the truer measure of how
    # far a big archive has got
    size: int = 0
    size_read: int = 0
    size_now: int = 0  # bytes of the book being read now, added once it is done
    reasons: Dict[str, int] = field(default_factory=dict)
    # for each reason, the first few files it happened to and what the first
    # one's error said: "938 file(s) could not be read" told nobody which or why
    examples: Dict[str, List[str]] = field(default_factory=dict)
    said: Dict[str, str] = field(default_factory=dict)

    def fail(self, reason: str, name: str = "", why: str = "") -> None:
        self.failed += 1
        self.reasons[reason] = self.reasons.get(reason, 0) + 1
        names = self.examples.setdefault(reason, [])
        if name and len(names) < FAIL_EXAMPLES:
            names.append(name)
        if why and reason not in self.said:
            self.said[reason] = why[:300]

    def fail_report(self) -> List[Dict[str, Any]]:
        """Why files could not be read, most often first, in words for the page."""
        return [
            {
                "reason": reason,
                "count": count,
                "meaning": FAIL_MEANINGS.get(reason, ""),
                "said": self.said.get(reason, ""),
                "examples": self.examples.get(reason, []),
            }
            for reason, count in sorted(self.reasons.items(), key=lambda item: -item[1])
        ]


FAIL_EXAMPLES = 3
# what a reason means, for the ones that have a name of their own
FAIL_MEANINGS: Dict[str, str] = {
    "TooLarge": "bigger than 8 GB, too big to be an e-book",
    "Unreadable or empty": "not a book this app can read: cut short, empty, or a file of "
    "another kind that is only named like one",
    "NotImplementedError": "packed in a way this app cannot unpack (the ZIP was made by "
    "another program: unzip it and import the books themselves)",
    "BadZipFile": "damaged, or not the e-book its name says it is",
    "OperationalError": "the library's database was busy or could not be written",
    "PermissionError": "Windows would not let the app write it (in use, or no access)",
    # Windows gives a drive's read errors (bad sectors, CRC) as errno 13 or 22
    "ZipReadError": "the ZIP itself would not be read at that point: most often bad "
    "sectors on the drive it is on (Windows calls a read error 'Permission denied' or "
    "'Invalid argument'); back that drive up and check its health",
    "SpoolError": "too big to read in memory, and its working copy could not be made",
    "VideoNotStored": "a series some of whose episodes' videos could not be copied in "
    "(import the ZIP again once the drive has room)",
    "OSError": "could not be read or written on the drive (full, unplugged, or a path too long)",
}


ProgressFn = Callable[[str, "ImportStats"], None]


@dataclass
class SeriesInZip:
    """An anime or a film in a library ZIP: its folder there, read while the ZIP is open."""

    archive: zipfile.ZipFile
    folder: str  # "videos/<title>", as the ZIP names it
    members: List[zipfile.ZipInfo]  # every file in that folder


def _series_folder(info: zipfile.ZipInfo) -> Optional[str]:
    """The series folder a ZIP entry is in ("videos/<title>"), if it is in one."""
    parts = info.filename.replace("\\", "/").split("/")
    if len(parts) == 3 and parts[0] == VIDEO_DIR and parts[1] and not info.is_dir():
        return f"{parts[0]}/{parts[1]}"
    return None


# --------------------------------------------------------------------------- #
#                              Reading the archive                             #
# --------------------------------------------------------------------------- #


def format_of(name: str) -> Optional[OutputFormat]:
    """The output format a member name claims to be, if any."""
    low = name.lower()
    for suffix, fmt in _DOUBLE_SUFFIX.items():
        if low.endswith(suffix):
            return fmt
    dot = low.rfind(".")
    if dot < 0:
        return None
    return _SUFFIX_FORMAT.get(low[dot:])


def _iter_books(source: Payload, name: str, signal: Event, stats: "ImportStats"):
    """Yield every ebook in `source` as (member name, payload, format).

    An export zip holds the ebooks flat, so one level of unwrapping is enough —
    except for json and text artifacts, which are themselves zips and are handed
    over whole for their own parser to open.

    A path is read a member at a time rather than loaded whole: an archive of a
    whole source can be hundreds of megabytes, and only one novel is needed in
    memory at once. A member too big for that is spooled to a temporary file.
    """
    fmt = format_of(name)
    if fmt is not None:
        # The name already states its format, so this is the book itself.
        stats.books = 1
        stats.size = stats.size_now = _payload_size(source)
        yield name, source, fmt
        return

    opener: Union[Path, io.BytesIO]
    opener = source if isinstance(source, Path) else io.BytesIO(source)
    if not zipfile.is_zipfile(opener):
        return
    if isinstance(opener, io.BytesIO):
        opener.seek(0)

    reopened_in_vain = 0  # reopens in a row that did not mend the read
    with zipfile.ZipFile(opener) as zf, _Spool(ctx.files.resolve("imports")) as spool:
        members = [info for info in zf.infolist() if _is_book_member(info)]
        # anime and films: a folder each, known by the file that says what it is
        series: Dict[str, List[zipfile.ZipInfo]] = {}
        for info in zf.infolist():
            folder = _series_folder(info)
            if folder is not None:
                series.setdefault(folder, []).append(info)
        series = {
            folder: infos
            for folder, infos in series.items()
            if any(posixpath.basename(i.filename) == SERIES_FILE for i in infos)
        }
        stats.books = len(members) + len(series)
        names = Counter(posixpath.basename(m.filename.replace("\\", "/")).lower() for m in members)
        stats.size = sum(info.compress_size for info in members) + sum(
            info.compress_size for infos in series.values() for info in infos
        )
        for folder, infos in series.items():
            if signal.is_set():
                raise AbortedException()
            stats.size_read += stats.size_now
            stats.size_now = sum(info.compress_size for info in infos)
            yield posixpath.basename(folder), SeriesInZip(zf, folder, infos), None
        for index, info in enumerate(zf.infolist()):
            if signal.is_set():
                raise AbortedException()
            if info.is_dir():
                continue
            if _is_book_member(info):
                # one skipped as unreadable is done with all the same
                stats.size_read += stats.size_now
                stats.size_now = info.compress_size
            if not _is_book_member(info):
                continue
            member = posixpath.basename(info.filename.replace("\\", "/"))
            member_fmt = format_of(member)
            if not member_fmt:
                continue
            folder = posixpath.basename(posixpath.dirname(info.filename.replace("\\", "/")))
            if folder and names[member.lower()] > 1 and member_fmt in _NAMED_BY_FILE:
                member = f"{folder} {member}"  # "Bone/Vol 1.cbz" beside "Akira/Vol 1.cbz"
            # Past the limit only when packed small: a book stored as it is
            # (as this app's own library ZIP stores them) is no bigger than
            # the archive it is in, and a One Piece of 9 GB is a real book.
            packed = info.compress_type != zipfile.ZIP_STORED
            if info.file_size > MAX_MEMBER_BYTES and packed:
                logger.warning(f"Skipping {info.filename}: too large to be an ebook")
                stats.fail("TooLarge", info.filename)
                continue
            payload: Payload
            try:
                try:
                    payload = _read_member(zf, spool, info, index, signal)
                except Exception as first:
                    if isinstance(first, AbortedException) or not isinstance(opener, Path):
                        raise
                    if isinstance(first, SpoolError) and not first.reading:
                        raise  # the working copy, not the ZIP: reopening mends nothing
                    if reopened_in_vain >= REOPEN_GIVE_UP:
                        raise  # the drive is not coming back: no more waiting per book
                    # A drive that dropped off for a moment (a USB disk) leaves the
                    # open file dead: every later book failed at once. Opened again.
                    logger.info(f"Reading {info.filename} failed ({first}); opening the ZIP again")
                    if signal.wait(REOPEN_WAIT):
                        raise AbortedException() from first
                    zf.close()
                    reopened_in_vain += 1
                    zf = zipfile.ZipFile(opener)
                    payload = _read_member(zf, spool, info, index, signal)
                reopened_in_vain = 0
            except AbortedException:
                raise
            except Exception as e:
                # with where it happened: "Permission denied" alone, 936 times
                # over, did not say whether the ZIP or the library refused
                logger.warning(f"Could not read {info.filename}: {e}", exc_info=True)
                # only a working copy that could not be written is the library's fault
                wrote = isinstance(e, SpoolError) and not e.reading
                reason = "SpoolError" if wrote else "ZipReadError"
                stats.fail(reason, info.filename, f"{type(e).__name__}: {e}")
                continue
            yield member, payload, member_fmt
            if isinstance(payload, Path):
                payload.unlink(missing_ok=True)
        stats.size_read += stats.size_now
        stats.size_now = 0


def _read_member(
    zf: zipfile.ZipFile, spool: "_Spool", info: zipfile.ZipInfo, index: int, signal: Event
) -> Payload:
    """A book of the archive: in memory, or a working copy when it is big."""
    if info.file_size > SPOOL_BYTES:
        return spool.copy(zf, info, index, signal)
    return zf.read(info)


class SpoolError(OSError):
    """A big book's working copy could not be made; says which step failed, and where."""

    reading = False  # the archive would not be read: no other folder mends that


class _Spool:
    """Working copies of the big books of an archive, one at a time.

    In a folder of the library's ``imports`` made the plain way. It used to be
    made by ``tempfile``, which on Windows gives the folder access rules of its
    own (for this user alone), under the book's own name: every book over
    SPOOL_BYTES of a 240 GB library ZIP then failed with "Permission denied"
    (936 of 946), while the small ones, read in memory, came in. A copy is now
    named plainly (no ``.epub`` or ``.cbz`` for a scanner to open as an
    archive while it is written), tried again when Windows refuses, and made
    in the system's temporary folder when the library's will not take it.
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self.name = f"spool-{uuid.uuid4().hex[:12]}"
        self.made: List[Path] = []
        # times running each folder has refused: one that keeps refusing is
        # tried once a book, with no waiting, or 936 books wait 45 minutes
        self.refused: Dict[Path, int] = {}

    def __enter__(self) -> "_Spool":
        return self

    def __exit__(self, *exc: Any) -> None:
        for folder in self.made:
            shutil.rmtree(folder, ignore_errors=True)

    def _folders(self, size: int) -> Iterator[Path]:
        yield self.root / self.name
        # the system's temporary folder, when it has the room: it is on the
        # system drive, which a library is moved off for being full
        elsewhere = Path(tempfile.gettempdir())
        try:
            if shutil.disk_usage(elsewhere).free > size + 1024 * 1024 * 1024:
                yield elsewhere / f"lncrawl-{self.name}"
        except OSError:
            pass

    def copy(self, zf: zipfile.ZipFile, info: zipfile.ZipInfo, index: int, signal: Event) -> Path:
        """Copy a member out to a file of its own; SpoolError says what refused."""
        problem: Optional[SpoolError] = None
        for folder in self._folders(info.file_size):
            tries = SPOOL_TRIES if self.refused.get(folder, 0) < 2 else 1
            for attempt in range(tries):
                if attempt:
                    time.sleep(SPOOL_WAIT * attempt)
                try:
                    copied = self._copy_to(zf, info, folder / f"{index}.book", signal)
                    self.refused[folder] = 0
                    return copied
                except SpoolError as error:
                    problem = error
                    if error.reading:
                        raise
            self.refused[folder] = self.refused.get(folder, 0) + 1
        assert problem is not None
        raise problem

    def _copy_to(
        self, zf: zipfile.ZipFile, info: zipfile.ZipInfo, target: Path, signal: Event
    ) -> Path:
        step = f"making the folder {target.parent}"
        reading = False
        try:
            if target.parent not in self.made:
                target.parent.mkdir(parents=True, exist_ok=True)
                self.made.append(target.parent)
            reading = True  # opening a member reads the archive
            with zf.open(info) as src:
                reading = False
                step = f"making a working copy of it in {target.parent}"
                with target.open("wb") as dst:
                    while True:
                        if signal.is_set():
                            raise AbortedException()
                        reading = True
                        chunk = src.read(1024 * 1024)
                        reading = False
                        if not chunk:
                            break
                        step = f"writing a working copy of it in {target.parent}"
                        dst.write(chunk)
                    step = f"finishing a working copy of it in {target.parent}"
            return target
        except OSError as error:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            failed = SpoolError(f"{error} while {'reading it from the ZIP' if reading else step}")
            failed.reading = reading
            raise failed from error
        except BaseException:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise


def _is_book_member(info: zipfile.ZipInfo) -> bool:
    """Whether this entry of an archive is a book to import, by its name alone."""
    if info.is_dir():
        return False
    if info.filename.replace("\\", "/").startswith(f"{VIDEO_DIR}/"):
        return False  # a series' files: its series.json is no JSON e-book
    member = posixpath.basename(info.filename.replace("\\", "/"))
    if not member or member.startswith(".") or _RE_NOT_A_BOOK.match(member):
        return False
    return format_of(member) is not None


def _title_of(member: str) -> str:
    """A title from a file name, as the reader wrote it (cased and spaced)."""
    stem = posixpath.splitext(member)[0]
    for suffix in _DOUBLE_SUFFIX:
        if member.lower().endswith(suffix):
            stem = member[: -len(suffix)]
    return stem.replace("_", " ").strip() or member


def _open_zip(data: Payload) -> zipfile.ZipFile:
    return zipfile.ZipFile(data if isinstance(data, Path) else io.BytesIO(data))


def _payload_size(data: Payload) -> int:
    return data.stat().st_size if isinstance(data, Path) else len(data)


# --------------------------------------------------------------------------- #
#                                  EPUB                                        #
# --------------------------------------------------------------------------- #


def _text_of(node: Optional[ET.Element]) -> str:
    return (node.text or "").strip() if node is not None else ""


def _opf_path(zf: zipfile.ZipFile) -> Optional[str]:
    try:
        root = ET.fromstring(zf.read(_CONTAINER))
    except Exception:
        return None
    rootfile = root.find("c:rootfiles/c:rootfile", _NS)
    if rootfile is None:
        return None
    return rootfile.get("full-path")


def _strip_html(markup: str) -> str:
    from bs4 import BeautifulSoup

    return BeautifulSoup(markup, "html.parser").get_text(" ", strip=True)


def _chapter_body(markup: str) -> Tuple[str, str]:
    """The title and inner HTML of one chapter page.

    Our own pages wrap everything in `div#chapter` and open with the serial in
    an `h4` and the title in an `h1`; both are rebuilt on the way out, so they
    are dropped here rather than stored twice. Anything else is treated as a
    plain document and taken whole.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(markup, "html.parser")
    node = soup.find(id="chapter") or soup.body or soup
    title = ""

    heading = node.find(["h1", "h2"])  # type: ignore[union-attr]
    if heading:
        title = heading.get_text(" ", strip=True)
        heading.decompose()
    for serial_tag in node.find_all("h4", recursive=False):  # type: ignore[union-attr]
        if serial_tag.get_text(strip=True).startswith("#"):
            serial_tag.decompose()

    body = node.decode_contents().strip()  # type: ignore[union-attr]
    return title, body


def _source_url(markup: str) -> Optional[str]:
    """The source link the intro page carries.

    Ours puts it in the footer, after the synopsis. A synopsis can hold links of
    its own (a translator's site, a Discord invite) that many novels share, and
    taking one of those as the source would fold all of them into one novel —
    so the footer is read first and the rest of the page only as a fallback.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(markup, "html.parser")
    footer = soup.find(class_="footer")
    anchors = footer.find_all("a", href=True) if footer else []  # type: ignore[union-attr]
    for anchor in [*anchors, *soup.find_all("a", href=True)]:
        href = str(anchor["href"])
        if href.startswith("http") and "lightnovel-crawler" not in href.lower():
            return href
    return None


def parse_epub(data: Payload) -> Optional[ParsedBook]:
    """Rebuild what an EPUB holds, or None if it is not readable as one."""
    try:
        zf = _open_zip(data)
    except Exception:
        return None

    with zf:
        opf_name = _opf_path(zf)
        if not opf_name:
            return None
        try:
            opf = ET.fromstring(zf.read(opf_name))
        except Exception:
            return None

        base = posixpath.dirname(opf_name)
        meta = opf.find("opf:metadata", _NS)
        if meta is None:
            return None

        book = ParsedBook(title=_text_of(meta.find("dc:title", _NS)))
        book.identifier = _text_of(meta.find("dc:identifier", _NS)) or None
        book.authors = _text_of(meta.find("dc:creator", _NS)) or None
        book.synopsis = _text_of(meta.find("dc:description", _NS)) or None
        book.language = _text_of(meta.find("dc:language", _NS)) or None
        book.tags = [t for t in (_text_of(s) for s in meta.findall("dc:subject", _NS)) if t]

        spine_el = opf.find("opf:spine", _NS)
        if spine_el is not None:
            book.rtl = spine_el.get("page-progression-direction") == "rtl"

        manifest: Dict[str, Tuple[str, str, str]] = {}
        for item in opf.findall("opf:manifest/opf:item", _NS):
            item_id = item.get("id") or ""
            href = item.get("href") or ""
            if not item_id or not href:
                continue
            full = posixpath.normpath(posixpath.join(base, href)) if base else href
            manifest[item_id] = (full, item.get("media-type") or "", item.get("properties") or "")

        # cover, by the property the spec gives it or the id everyone uses
        for full, media, props in manifest.values():
            if media.startswith("image/") and "cover-image" in props:
                book.cover = _safe_read(zf, full)
                break
        if book.cover is None:
            for item_id, (full, media, _) in manifest.items():
                if media.startswith("image/") and "cover" in item_id.lower():
                    book.cover = _safe_read(zf, full)
                    break

        order = [i.get("idref") or "" for i in opf.findall("opf:spine/opf:itemref", _NS)]
        _read_spine(zf, book, manifest, order)

    if not book.title and book.chapters:
        book.title = book.chapters[0].title
    book.manga = _looks_like_manga(book)
    if (book.manga or book.source_url) and "Book" in book.tags:
        book.tags.remove("Book")  # a comic, or one this app made after all
    return book if book.title or book.chapters else None


def _content_id(title: str, content: str) -> str:
    return f"{title[:80]} {hashlib.md5(content.encode()).hexdigest()[:12]}"


def _image_id(book: ParsedBook, member: str) -> str:
    """The id a page image is stored under.

    Ours are already named by id; anything else gets one derived from the book
    and the member, so importing the same file again lands on the same id.
    """
    stem = posixpath.splitext(posixpath.basename(member))[0].lower()
    if _RE_IMAGE_ID.match(stem):
        return stem
    key = f"{book.identifier or book.title}:{member}"
    return hashlib.md5(key.encode()).hexdigest()


def _collect_images(
    book: ParsedBook,
    body: str,
    page: str,
    members: set,
) -> Tuple[str, List[str]]:
    """Point a chapter's images at the stored copies the Reader serves.

    Image sources are relative to the chapter page, so each is resolved against
    it to find the member it names. Each one found is renamed to
    `images/<id>.jpg`, the form stored chapters use for their images.
    """
    if "<img" not in body:
        return body, []
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(body, "html.parser")
    found: List[str] = []
    for img in soup.find_all("img", src=True):
        src = str(img["src"]).split("#")[0].split("?")[0]
        if src.startswith(("http:", "https:", "data:")):
            continue
        member = posixpath.normpath(posixpath.join(posixpath.dirname(page), src))
        if member not in members:
            continue
        image_id = _image_id(book, member)
        book.images[image_id] = member
        img["src"] = f"images/{image_id}.jpg"
        found.append(image_id)
    if not found:
        return body, []
    return soup.decode(), found


def _looks_like_manga(book: ParsedBook) -> bool:
    """Whether the chapters are pages of pictures rather than prose with art."""
    with_text = [c for c in book.chapters if c.body.strip()]
    if not with_text or not book.images:
        return False
    pictured = [c for c in with_text if c.images]
    if len(pictured) < 0.8 * len(with_text):
        return False
    words = sum(len(_strip_html(c.body)) for c in pictured[:20])
    return words < 300 * min(len(pictured), 20)


def _safe_read(zf: zipfile.ZipFile, name: str) -> Optional[bytes]:
    try:
        return zf.read(name)
    except Exception:
        return None


def _read_spine(
    zf: zipfile.ZipFile,
    book: ParsedBook,
    manifest: Dict[str, Tuple[str, str, str]],
    order: List[str],
) -> None:
    """Walk the reading order, collecting volumes and chapters.

    A chapter page does not record which volume it belongs to — the spine does,
    by putting each volume's page ahead of its chapters. So the last volume seen
    is the one the chapters that follow belong to.
    """
    current_volume: Optional[int] = None
    fallback_serial = 0
    members = set(zf.namelist())

    for idref in order:
        entry = manifest.get(idref)
        if not entry:
            continue
        full, media, _ = entry
        if "html" not in media:
            continue
        raw = _safe_read(zf, full)
        if raw is None:
            continue
        markup = raw.decode("utf-8", errors="replace")
        name = posixpath.basename(full)

        volume_match = _RE_VOLUME_FILE.search(name)
        if volume_match:
            current_volume = int(volume_match.group(1))
            title, _ = _chapter_body(markup)
            book.volumes.append((current_volume, title or f"Volume {current_volume}"))
            continue

        # this app's own first page; a published book's introduction is a chapter, and
        # a link in it (its publisher's site) is no address of the book
        if name.lower().startswith("intro") and 'id="intro"' in markup and "Source:" in markup:
            book.source_url = book.source_url or _source_url(markup)
            continue
        if _RE_NOT_READ.match(name):
            continue

        title, body = _chapter_body(markup)
        if not body and not title:
            continue
        body, images = _collect_images(book, body, full, members)

        chapter_match = _RE_CHAPTER_FILE.search(name)
        if chapter_match:
            serial = int(chapter_match.group(1))
        else:
            # not one of ours: number the documents in reading order
            fallback_serial += 1
            serial = fallback_serial
            # an e-book from elsewhere is a published book: it goes on that shelf
            if "Book" not in book.tags:
                book.tags.insert(0, "Book")

        book.chapters.append(
            ParsedChapter(
                serial=serial,
                title=title or f"Chapter {serial}",
                body=body,
                volume=current_volume,
                images=images,
            )
        )

    if book.source_url:
        return  # made by this app: its numbers are the chapters' own
    book.renumbered = fallback_serial > 0
    # "chapter_1" beside a prologue of no number: both were chapter 1, and one was lost
    if len({chapter.serial for chapter in book.chapters}) < len(book.chapters):
        book.renumbered = True
        for serial, chapter in enumerate(book.chapters, start=1):
            if chapter.title == f"Chapter {chapter.serial}":
                chapter.title = f"Chapter {serial}"
            chapter.serial = serial


# --------------------------------------------------------------------------- #
#                                   PDF                                        #
# --------------------------------------------------------------------------- #

# a PDF with no list of contents is cut into parts of this many pages
PDF_PART = 20


def _paragraphs(text: str) -> str:
    """A page's text as paragraphs: a PDF gives the lines as they were printed.

    A blank line ends a paragraph; so does a line that ends a sentence well
    short of the page's width. A word hyphenated across lines is joined.
    """
    lines = [line.strip() for line in text.splitlines()]
    width = max((len(line) for line in lines), default=0)
    paragraphs: List[str] = []
    current = ""
    for line in lines:
        if line:
            current = current[:-1] + line if current.endswith("-") else f"{current} {line}".strip()
        if current and (not line or (len(line) < width * 0.7 and line[-1] in '.!?"”’')):
            paragraphs.append(current)
            current = ""
    if current:
        paragraphs.append(current)
    return "".join(f"<p>{html.escape(paragraph)}</p>" for paragraph in paragraphs)


def parse_pdf(data: Payload, member: str) -> Optional[ParsedBook]:
    """The text of a PDF as chapters, or None when it has none to read (scanned pages).

    Chapters are the entries of the PDF's own list of contents; one without a
    list is cut every ``PDF_PART`` pages.

    shortcut: text only, in the order the PDF stores it. Pictures, tables and
    multi-column pages are not laid out; render pages as images if that matters.
    """
    from pypdf import PdfReader

    try:
        reader = PdfReader(data if isinstance(data, Path) else io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            return None
        # some fonts give half a character, which nothing can store
        pages = [
            _paragraphs((page.extract_text() or "").encode("utf-8", "replace").decode())
            for page in reader.pages
        ]
        about = reader.metadata
        starts: Dict[int, str] = {}
        for entry in reader.outline:
            if not isinstance(entry, list):  # a list is the entries under the one before
                number = reader.get_destination_page_number(entry)
                if number is not None and number >= 0:
                    starts.setdefault(number, str(entry.title or "").strip())
    except Exception as error:
        logger.info(f"Could not read {member} as a PDF: {error}")
        return None
    if sum(len(page) for page in pages) < 200:
        return None

    if len(starts) < 2:
        starts = {
            first: f"Pages {first + 1}–{min(first + PDF_PART, len(pages))}"
            for first in range(0, len(pages), PDF_PART)
        }
    elif 0 not in starts:
        starts[0] = "Front matter"
    name = str((about and about.title) or "").strip()
    if re.match(r"(untitled|microsoft \w+ - |document\d*$)", name, re.I):
        name = ""  # what the program that made it wrote, not a title
    book = ParsedBook(title=name or _title_of(member))
    # two PDFs may share a title, and the second was lost in the first
    book.by_content = True
    book.identifier = _content_id(book.title, "".join(pages))
    book.authors = str((about and about.author) or "").strip() or None
    book.tags = ["Book"]
    cuts = sorted(starts)
    for first, last in zip(cuts, cuts[1:] + [len(pages)]):
        body = "".join(pages[first:last])
        if body:
            serial = len(book.chapters) + 1
            book.chapters.append(
                ParsedChapter(serial=serial, title=starts[first] or f"Part {serial}", body=body)
            )
    return book


# --------------------------------------------------------------------------- #
#                                   CBZ                                        #
# --------------------------------------------------------------------------- #


def parse_cbz(data: Payload, member: str, by_content: bool = False) -> Optional[ParsedBook]:
    """Rebuild a comic archive as chapters of page images.

    Ours names each page `<chapter>_<page>.jpg`, so the chapters come back by
    number. Anything else is read the way comic readers do: pages in name
    order, one chapter per folder (or a single chapter when there are none).

    ``by_content``: one from elsewhere, which says no more than its file's name,
    is known by the pages it holds ("Vol 1.cbz" is many a comic).
    """
    try:
        zf = _open_zip(data)
    except Exception:
        return None

    with zf:
        pages = sorted(
            (
                info.filename
                for info in zf.infolist()
                if not info.is_dir()
                and info.filename.lower().endswith(_IMAGE_SUFFIXES)
                and not posixpath.basename(info.filename).startswith(".")
            ),
            key=natural_key,
        )
        if not pages:
            return None

        book = ParsedBook(title=_title_of(member))
        book.manga = True
        if "cover" in posixpath.basename(pages[0]).lower():
            book.cover = _safe_read(zf, pages[0])
            pages = pages[1:]
        held = [(info.filename, info.CRC, info.file_size) for info in zf.infolist()]
        # what an archive made by this app says about itself (see binder/cbz.py)
        about: Dict[str, Any] = {}
        try:
            raw = _safe_read(zf, CBZ_ABOUT)
            loaded = json.loads(raw.decode("utf-8")) if raw else {}
            about = loaded if isinstance(loaded, dict) else {}
        except (ValueError, UnicodeError):
            about = {}
    if about.get("title"):
        book.title = str(about["title"])
    if about.get("url"):
        book.source_url = str(about["url"])
    if about.get("authors"):
        book.authors = str(about["authors"])
    if about.get("language"):
        book.language = str(about["language"])
    if isinstance(about.get("tags"), list):
        book.tags = [str(tag) for tag in about["tags"]]
    chapters_said = about.get("chapters")
    pages_said = about.get("pages")
    named: Dict[str, Any] = chapters_said if isinstance(chapters_said, dict) else {}
    filed: Dict[str, Any] = pages_said if isinstance(pages_said, dict) else {}

    ours = all(_RE_CBZ_PAGE.match(posixpath.basename(p)) for p in pages)
    if by_content and not ours and not about:
        book.by_content = True
        book.identifier = _content_id(book.title, repr(held))
    groups: Dict[str, List[str]] = {}
    for page in pages:
        if ours:
            key = str(int(posixpath.basename(page)[:5]))
        else:
            key = posixpath.dirname(page)
        groups.setdefault(key, []).append(page)

    for index, (key, members) in enumerate(groups.items(), start=1):
        serial = int(key) if ours else index
        title = str(named.get(str(serial)) or f"Chapter {serial}")
        if not ours and key:
            title = posixpath.basename(key)
        # the ids the pages had in the library, when the archive says them
        ids = [
            str(filed[m]) if _RE_IMAGE_ID.match(str(filed.get(m) or "")) else _image_id(book, m)
            for m in members
        ]
        for image_id, page in zip(ids, members):
            book.images[image_id] = page
        body = "".join(f'<p><img src="images/{i}.jpg" alt="{i}"/></p>' for i in ids)
        book.chapters.append(ParsedChapter(serial=serial, title=title, body=body, images=ids))

    return book if book.chapters else None


# --------------------------------------------------------------------------- #
#                              json artifact                                   #
# --------------------------------------------------------------------------- #


def parse_json_archive(data: Payload) -> Optional[ParsedBook]:
    """Rebuild from a json artifact, which stores the entry as data."""
    try:
        zf = _open_zip(data)
    except Exception:
        return None

    with zf:
        names = set(zf.namelist())
        if "meta.json" not in names:
            return None
        try:
            meta = json.loads(zf.read("meta.json").decode("utf-8"))
        except Exception:
            return None

        book = ParsedBook(title=str(meta.get("title") or ""))
        book.source_url = meta.get("url") or None
        book.identifier = meta.get("id") or None
        book.authors = meta.get("authors") or None
        book.synopsis = meta.get("synopsis") or None
        book.language = meta.get("language") or None
        book.rtl = bool(meta.get("rtl"))
        book.tags = [str(t) for t in (meta.get("tags") or [])]
        if "cover.jpg" in names:
            book.cover = _safe_read(zf, "cover.jpg")

        for volume in meta.get("volumes") or []:
            serial = volume.get("serial")
            if serial is None:
                continue
            book.volumes.append((int(serial), str(volume.get("title") or f"Volume {serial}")))

        for name in sorted(n for n in names if n.endswith(".json") and n != "meta.json"):
            raw = _safe_read(zf, name)
            if raw is None:
                continue
            try:
                chapter = json.loads(raw.decode("utf-8"))
            except Exception:
                continue
            serial = chapter.get("serial")
            if serial is None:
                continue
            volume_serial = None
            head = name.split("/")[0]
            if head.isdigit():
                volume_serial = int(head)
            book.chapters.append(
                ParsedChapter(
                    serial=int(serial),
                    title=str(chapter.get("title") or f"Chapter {serial}"),
                    body=str(chapter.get("content") or ""),
                    volume=volume_serial,
                )
            )

    return book if book.title or book.chapters else None


# --------------------------------------------------------------------------- #
#                               Writing it back                                #
# --------------------------------------------------------------------------- #


def _placeholder_url(book: ParsedBook, member: str) -> str:
    slug = safe_filename(book.identifier or book.title or member).strip().replace(" ", "-")
    return f"https://{IMPORTED_HOST}/{slug.lower() or 'novel'}"


def _filed_by_title(title: str, member: str, data: Payload, fmt: OutputFormat) -> Optional[Novel]:
    """The entry this very file made when books were known by their title alone."""
    novel = ctx.novels.find_by_url(_placeholder_url(ParsedBook(title=title), member))
    if novel is None:
        return None
    with ctx.db.session() as sess:
        held = sess.exec(
            sq.select(Artifact.id)
            .where(sq.col(Artifact.novel_id) == novel.id)
            .where(sq.col(Artifact.format) == fmt)
            .where(sq.col(Artifact.file_name) == member)
            .where(sq.col(Artifact.file_size) == _payload_size(data))
        ).first()
    return novel if held else None


def _named_like(member: str, serials: Optional[Set[int]] = None) -> Optional[Novel]:
    """The one novel in the library whose e-book would be named like ``member``.

    For a book that says nothing of where it came from (a CBZ made before they
    did): e-book files are named from the novel's title, so the name leads
    back to the novel. None unless exactly one fits.

    ``serials``: the book's chapters. A book of this novel made here holds no
    chapter the novel does not list; one that does is the same title from
    somewhere else (a full Komi beside a MangaDex Komi of three chapters), and
    merging it in by place put its chapter 1 on the novel's chapter 288.
    """
    stem = _title_of(posixpath.basename(member)).casefold()
    with ctx.db.session() as sess:
        rows = sess.exec(sq.select(Novel.id, Novel.title, Novel.domain)).all()
    named = [
        (novel_id, domain)
        for novel_id, title, domain in rows
        if safe_filename(title or "").title().casefold() == stem
    ]
    # the novel from a site, over a copy an earlier import filed under the file's name
    fits = [novel_id for novel_id, domain in named if domain != IMPORTED_HOST] or [
        novel_id for novel_id, _ in named
    ]
    if len(fits) != 1:
        return None
    with ctx.db.session() as sess:
        novel = sess.get(Novel, fits[0])
        if novel is not None and serials:
            listed = set(
                sess.exec(sq.select(Chapter.serial).where(Chapter.novel_id == novel.id)).all()
            )
            if not serials <= listed:
                return None  # another copy of the title: kept as one of its own
        return novel


def _upsert_novel(book: ParsedBook, member: str) -> Tuple[Novel, bool]:
    url = book.source_url or _placeholder_url(book, member)
    novel = None
    if not book.source_url and book.manga and not book.by_content:
        novel = _named_like(member, {chapter.serial for chapter in book.chapters})
        if novel is not None:
            url = novel.url
            book.title = novel.title  # the name read off the file is the rougher one
    if novel is None:
        novel = ctx.novels.find_by_url(url)
    created = novel is None
    if novel is None:
        try:
            with ctx.db.session() as sess:
                novel = Novel(url=url, title=book.title or member, domain=extract_host(url))
                sess.add(novel)
                sess.commit()
        except IntegrityError:
            # made in the meantime by another import of the same title: that is this one
            novel = ctx.novels.find_by_url(url)
            if novel is None:
                raise
            created = False

    novel.title = book.title or novel.title or member
    novel.domain = extract_host(url) or IMPORTED_HOST
    if book.authors:
        novel.authors = book.authors
    if book.synopsis:
        novel.synopsis = book.synopsis
    if book.language:
        novel.language = book.language
    if book.tags:
        novel.tags = book.tags
    novel.rtl = novel.rtl or book.rtl
    novel.manga = novel.manga or book.manga

    extra = dict(**novel.extra)
    extra["imported_from"] = member
    if book.identifier:
        extra["imported_id"] = book.identifier
    novel.extra = extra
    novel_fix.keep_fixes(novel)  # a name or kind put right by hand outlasts adding it again

    with ctx.db.session() as sess:
        sess.merge(novel)
        sess.commit()
    return novel, created


def _sync_structure(novel: Novel, book: ParsedBook, created: bool) -> Dict[int, Chapter]:
    """Add the book's volumes and chapters to the novel, keeping what it had.

    The sync helpers replace a novel's list outright, which suits a crawl that
    always sees the whole table of contents. An ebook only holds the chapters
    that were downloaded when it was made, so for a novel already in the library
    its list is merged in rather than put in place of the existing one — an
    older or partial copy must not delete chapters. Returns the novel's
    chapters by serial.
    """
    volumes: Dict[int, str] = {}
    chapters: Dict[int, CrawlerChapter] = {}
    if not created:
        by_id: Dict[str, int] = {}
        for vol in ctx.volumes.list(novel.id):
            volumes[vol.serial] = vol.title
            by_id[vol.id] = vol.serial
        for old in ctx.chapters.list(novel_id=novel.id):
            chapters[old.serial] = CrawlerChapter(
                id=old.serial,
                title=old.title,
                url=old.url,
                volume=by_id.get(old.volume_id or ""),
            )

    for serial, title in book.volumes:
        volumes[serial] = title
    for parsed in book.chapters:
        old_chapter = chapters.get(parsed.serial)
        url = f"{novel.url}#{parsed.serial}"
        volume = parsed.volume
        if old_chapter:
            # a crawled chapter's own URL is what a later update re-fetches
            url = old_chapter.url
            if volume is None:
                volume = old_chapter.volume
        chapters[parsed.serial] = CrawlerChapter(
            id=parsed.serial,
            title=parsed.title,
            url=url,
            volume=volume,
        )

    if volumes:
        ctx.volumes.sync(
            novel.id,
            [CrawlerVolume(id=serial, title=title) for serial, title in sorted(volumes.items())],
        )
    if chapters:
        ctx.chapters.sync(novel.id, [chapters[s] for s in sorted(chapters)])

    with ctx.db.session() as sess:
        rows = sess.exec(sq.select(Chapter).where(sq.col(Chapter.novel_id) == novel.id)).all()
        novel.volume_count = len(volumes)
        novel.chapter_count = len(rows)
        sess.merge(novel)
        sess.commit()
    return {row.serial: row for row in rows}


def _write_chapters(
    novel: Novel,
    book: ParsedBook,
    rows: Dict[int, Chapter],
    signal: Event,
) -> int:
    """Store the recovered text and mark those chapters complete.

    A chapter the library already has is left as it is: it is the copy that was
    crawled, and the ebook's is at best the same text again.
    """
    written = 0
    done_serials: List[int] = []
    for parsed in book.chapters:
        if signal.is_set():
            raise AbortedException()
        if not parsed.body.strip():
            continue
        row = rows.get(parsed.serial)
        if row is not None and row.is_done and ctx.files.exists(row.content_file):
            continue
        chapter_file = f"novels/{novel.id}/chapters/{parsed.serial:06}.zst"
        ctx.files.save_text(chapter_file, parsed.body)
        done_serials.append(parsed.serial)
        written += 1

    if done_serials:
        with ctx.db.session() as sess:
            sess.exec(
                sq.update(Chapter)  # type: ignore[call-overload]
                .where(sq.col(Chapter.novel_id) == novel.id)
                .where(sq.col(Chapter.serial).in_(done_serials))
                .values(is_done=True)
            )
            sess.commit()
    return written


def _write_images(
    novel: Novel,
    book: ParsedBook,
    data: Payload,
    rows: Dict[int, Chapter],
    signal: Event,
) -> None:
    """Store the page images chapters show, where the Reader looks for them.

    Image ids are unique across the library, so one already filed under some
    other chapter is left there; the chapter's text still names it, and the
    Reader serves it from wherever it is filed.
    """
    wanted: Dict[str, Chapter] = {}
    for parsed in book.chapters:
        row = rows.get(parsed.serial)
        if row is None:
            continue
        for image_id in parsed.images:
            wanted.setdefault(image_id, row)
    if not wanted:
        return

    # A page already filed under this id is left where it is only while the
    # novel it is filed under still exists. Deleting a novel used to leave its
    # page rows behind (SQLite was never told to cascade), so a book imported
    # again found every page "taken" by a novel that was gone, stored none of
    # them, and the Reader showed "(image unavailable)" for the whole manga.
    # Those rows are handed to this novel, and the pages stored.
    #
    # Another import or a download can file the same pages between the look
    # and the insert: the insert then failed whole ("UNIQUE constraint failed:
    # chapter_images.id") and the book was given up on with its text already
    # stored. Looked at again and tried again with what is still not filed.
    ids = list(wanted)
    elsewhere: Set[str] = set()  # pages filed under another novel that still exists
    for attempt in range(4):
        with ctx.db.session() as sess:
            found: Dict[str, ChapterImage] = {}
            for offset in range(0, len(ids), 500):
                for image in sess.exec(
                    sq.select(ChapterImage).where(
                        sq.col(ChapterImage.id).in_(ids[offset : offset + 500])
                    )
                ).all():
                    found[image.id] = image
            others = {image.novel_id for image in found.values()} - {novel.id}
            alive: Set[str] = set()
            if others:
                alive = set(
                    sess.exec(sq.select(Novel.id).where(sq.col(Novel.id).in_(list(others)))).all()
                )
            elsewhere = set()
            for image_id, image in found.items():
                if image.novel_id == novel.id:
                    continue
                if image.novel_id in alive:
                    elsewhere.add(image_id)
                    continue
                image.novel_id = novel.id  # its novel is gone: this one takes it
                image.chapter_id = wanted[image_id].id
                image.is_done = True
                sess.add(image)
            fresh = [
                ChapterImage(
                    id=image_id,
                    url=f"{novel.url}#{book.images[image_id]}",
                    chapter_id=row.id,
                    novel_id=novel.id,
                    is_done=True,
                ).model_dump()
                for image_id, row in wanted.items()
                if image_id not in found
            ]
            try:
                if fresh:
                    sess.exec(sq.insert(ChapterImage), params=fresh)  # type: ignore[call-overload]
                sess.commit()
                break
            except IntegrityError:
                sess.rollback()
                if attempt == 3:
                    raise

    with _open_zip(data) as zf:
        for image_id, row in wanted.items():
            if signal.is_set():
                raise AbortedException()
            if image_id in elsewhere:
                continue  # filed under another novel in the library: served from there
            target = ctx.files.resolve(f"novels/{novel.id}/images/{image_id}.jpg")
            try:
                size = zf.getinfo(book.images[image_id]).file_size
                # a page cut short (the app closed, the drive unplugged) is stored again
                if target.is_file() and target.stat().st_size == size:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(book.images[image_id]) as src, atomic_write(target) as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
            except Exception as e:
                logger.warning(f"Could not store image {book.images[image_id]}: {e}")


def _attach_artifact(
    novel: Novel,
    member: str,
    data: Payload,
    fmt: OutputFormat,
    user_id: Optional[str],
) -> None:
    """Keep the file itself, so the library can hand it back unchanged.

    The file is stored under its own name, so importing it again replaces the
    copy rather than listing it twice.
    """
    with ctx.db.session() as sess:
        artifact = sess.exec(
            sq.select(Artifact)
            .where(sq.col(Artifact.novel_id) == novel.id)
            .where(sq.col(Artifact.format) == fmt)
            .where(sq.col(Artifact.file_name) == member)
        ).first()
    if artifact is None:
        artifact = Artifact(
            novel_id=novel.id,
            user_id=user_id,
            job_id=None,
            format=fmt,
            file_name=member,
        )
    artifact.file_size = _payload_size(data)

    if isinstance(data, Path):
        target = ctx.files.resolve(artifact.output_file)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not (target.exists() and target.samefile(data)):
            shutil.copyfile(data, target)
    else:
        ctx.files.save(artifact.output_file, data)
    with ctx.db.session() as sess:
        sess.merge(artifact)
        sess.commit()


def import_book(
    member: str,
    data: Payload,
    fmt: OutputFormat,
    user_id: Optional[str],
    stats: ImportStats,
    signal: Event,
) -> None:
    book: Optional[ParsedBook] = None
    if fmt == OutputFormat.epub:
        book = parse_epub(data)
    elif fmt == OutputFormat.json:
        book = parse_json_archive(data)
    elif fmt == OutputFormat.cbz:
        book = parse_cbz(data, member)
        if book and not book.source_url:
            if not _filed_by_title(book.title, member, data, fmt):
                book = parse_cbz(data, member, by_content=True)
    elif fmt == OutputFormat.pdf:
        book = parse_pdf(data, member)  # None for scanned pages: kept as a file, as before
        for title in (book.title, _title_of(member)) if book else ():
            filed = _filed_by_title(title, member, data, fmt)
            if book and filed:
                book.source_url = filed.url
                break

    if book is None and fmt in (OutputFormat.epub, OutputFormat.json, OutputFormat.cbz):
        # A format that is read, and this file could not be (cut short, no
        # pages): it used to become an empty novel named after the file,
        # counted as new, beside the real one.
        stats.fail("Unreadable or empty", member)
        return
    if book is None:
        # The text cannot be recovered from this format, but the file is still
        # the reader's copy of the novel — file it under the title it names.
        book = ParsedBook(title=_title_of(member))

    novel, created = _upsert_novel(book, member)
    if fmt == OutputFormat.pdf and not created and novel.chapter_count:
        # a PDF of a title that is here with its chapters: those are the better copy
        book.chapters = []

    if book.cover and not novel_fix.has_own_cover(novel):  # one picked by hand is never replaced
        try:
            ctx.files.save(novel.cover_file, book.cover)
        except Exception as e:
            logger.warning(f"Could not store the cover for {novel.title}: {e}")

    if book.tags:
        ctx.tags.insert(book.tags)

    if book.volumes or book.chapters:
        rows = _sync_structure(novel, book, created)
        if book.renumbered and novel.domain == IMPORTED_HOST:
            # added before, its places may have been counted another way: each text is
            # stored again, or it would stand under another chapter's title
            for row in rows.values():
                row.is_done = False
        stats.chapters += _write_chapters(novel, book, rows, signal)
        if book.images:
            _write_images(novel, book, data, rows, signal)

    # A manga's file is its pages a second time: not kept when the library is
    # set to do without those copies (and its pages did come out of it).
    keep = not (
        book.manga and book.images and not getattr(ctx.config.app, "keep_manga_ebooks", True)
    )
    if keep:
        _attach_artifact(novel, member, data, fmt, user_id)
    stats.attached += 1
    if created:
        stats.novels += 1
    else:
        stats.updated += 1


def import_series(member: str, series: SeriesInZip, stats: ImportStats, signal: Event) -> None:
    """File an anime or a film from a library ZIP: its episodes' videos, then the episodes.

    The videos are copied first: an episode is marked as here only once its
    video is, or the Reader would show a player with nothing to play.
    """
    by_name = {posixpath.basename(info.filename): info for info in series.members}
    try:
        manifest = json.loads(series.archive.read(by_name[SERIES_FILE]).decode("utf-8"))
    except (KeyError, ValueError, OSError):
        manifest = None
    if not isinstance(manifest, dict) or manifest.get("format") != SERIES_FORMAT:
        stats.fail("Unreadable or empty", member)
        return

    def text(key: str) -> Optional[str]:
        value = manifest.get(key)
        return value.strip() or None if isinstance(value, str) else None

    book = ParsedBook(
        title=text("title") or member,
        source_url=text("url"),
        authors=text("authors"),
        synopsis=text("synopsis"),
        language=text("language"),
        tags=[tag for tag in manifest.get("tags") or [] if isinstance(tag, str)],
    )
    for volume in manifest.get("volumes") or []:
        if isinstance(volume, dict) and isinstance(volume.get("serial"), int):
            book.volumes.append((volume["serial"], str(volume.get("title") or "")))
    addresses: Dict[int, str] = {}  # each episode's own address on its site
    for episode in manifest.get("episodes") or []:
        if not isinstance(episode, dict) or not isinstance(episode.get("serial"), int):
            continue
        serial = episode["serial"]
        # one listed whose video is not in the ZIP stays listed, to be fetched later
        body = str(episode.get("body") or "") if f"{serial:06}.mp4" in by_name else ""
        volume_serial = episode.get("volume")
        book.chapters.append(
            ParsedChapter(
                serial=serial,
                title=str(episode.get("title") or f"Episode {serial}"),
                body=body,
                volume=volume_serial if isinstance(volume_serial, int) else None,
            )
        )
        addresses[serial] = str(episode.get("url") or "")
    if not any(chapter.body for chapter in book.chapters):
        stats.fail("Unreadable or empty", member)
        return

    novel, created = _upsert_novel(book, member)
    if "cover.jpg" in by_name and not novel_fix.has_own_cover(novel):
        try:
            ctx.files.save(novel.cover_file, series.archive.read(by_name["cover.jpg"]))
        except Exception as e:
            logger.warning(f"Could not store the cover for {novel.title}: {e}")
    if book.tags:
        ctx.tags.insert(book.tags)

    # the episodes whose video is here once this is done: the others are listed, not marked
    here: Set[int] = set()
    for name, info in sorted(by_name.items()):
        if signal.is_set():
            raise AbortedException()
        if not RE_VIDEO_FILE.match(name):
            continue  # only an episode's video and subtitles, under the names they are kept by
        target = ctx.files.resolve(f"novels/{novel.id}/{VIDEO_DIR}/{name}")
        try:
            # one cut short (the app closed, the drive unplugged) is copied again
            if not (target.is_file() and target.stat().st_size == info.file_size):
                target.parent.mkdir(parents=True, exist_ok=True)
                with series.archive.open(info) as src, atomic_write(target) as dst:
                    while True:
                        if signal.is_set():
                            raise AbortedException()
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        dst.write(chunk)
        except AbortedException:
            raise
        except Exception as e:
            logger.warning(f"Could not store {name} of {novel.title}: {e}")
            continue
        if name.endswith(".mp4"):
            here.add(int(name[:6]))

    listed = book.chapters
    rows = _sync_structure(novel, book, created)
    # an episode's own address, for a later update from its site to go by
    with ctx.db.session() as sess:
        for serial, url in addresses.items():
            row = rows.get(serial)
            if row is not None and url and row.url == f"{novel.url}#{serial}":
                row.url = url
                sess.merge(row)
        sess.commit()
    carried = [chapter for chapter in listed if chapter.body]
    book.chapters = [chapter for chapter in carried if chapter.serial in here]
    stats.chapters += _write_chapters(novel, book, rows, signal)
    if len(book.chapters) < len(carried):
        stats.fail("VideoNotStored", member)
    stats.attached += 1
    if created:
        stats.novels += 1
    else:
        stats.updated += 1


def import_archive(
    source: Payload,
    name: str,
    user_id: Optional[str] = None,
    signal: Optional[Event] = None,
    on_progress: Optional[ProgressFn] = None,
) -> ImportStats:
    """Import every novel found in one uploaded file."""
    signal = signal or Event()
    stats = ImportStats()

    def report(member: str) -> None:
        if on_progress:
            try:
                on_progress(member, stats)
            except Exception as e:
                # a missed progress report must not end an import halfway
                logger.warning(f"Could not report import progress: {e}")

    for member, member_data, fmt in _iter_books(source, name, signal, stats):
        if signal.is_set():
            raise AbortedException()
        report(member)  # the first says how big the archive is, before any book is done
        try:
            if isinstance(member_data, SeriesInZip):
                import_series(member, member_data, stats, signal)
            elif fmt is not None:
                import_book(member, member_data, fmt, user_id, stats, signal)
        except AbortedException:
            raise
        except Exception as e:
            logger.warning(f"Could not import {member}: {e}", exc_info=True)
            stats.fail(type(e).__name__, member, str(e))
        stats.read += 1
        stats.size_read += stats.size_now
        stats.size_now = 0
        report(member)

    return stats
