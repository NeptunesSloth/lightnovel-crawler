"""Put a wrong match right: a title's name (with its year), its kind, its poster.

The poster look-up and the reading of folder names guess, and sometimes guess
wrong. What is put right here is kept in ``extra["fixed"]``, so a later refresh
from the title's site does not undo it.
"""

import io
from threading import Event
from typing import Any, Dict, List, Optional

from ..context import ctx
from ..dao import Novel
from ..exceptions import ServerErrors

# a title's kind is one of its tags (the Reader reads it from them): a video's,
# or a comic's, which a site often does not say (a manhwa read in English came
# out as manga)
VIDEO_KINDS = {"movie": "Movie", "tv": "TV Show", "anime": "Anime"}
COMIC_KINDS = {"manga": "Manga", "manhwa": "Manhwa", "manhua": "Manhua"}
# a published book has the tag; a web novel is what has none
TEXT_KINDS = {"novel": "", "book": "Book"}
KINDS = {**VIDEO_KINDS, **COMIC_KINDS, **TEXT_KINDS}


def with_kind(tags: List[str], kind: str) -> List[str]:
    """``tags`` with ``kind``'s tag in place of any other kind's of its sort."""
    sort = next(sort for sort in (VIDEO_KINDS, COMIC_KINDS, TEXT_KINDS) if kind in sort)
    kinds = {name.lower() for name in sort.values()}
    own = [KINDS[kind]] if KINDS[kind] else []
    return own + [tag for tag in tags if str(tag).lower() not in kinds]


def keep_fixes(novel: Novel) -> None:
    """Apply what was put right to ``novel`` again (after a refresh from its site)."""
    fixed: Dict[str, Any] = (novel.extra or {}).get("fixed") or {}
    if fixed.get("title"):
        novel.title = fixed["title"]
    if fixed.get("kind") in KINDS:
        novel.tags = with_kind(list(novel.tags or []), fixed["kind"])


def has_own_cover(novel: Novel) -> bool:
    return bool(((novel.extra or {}).get("fixed") or {}).get("cover"))


def save_cover(novel: Novel, picture: bytes) -> None:
    """Keep ``picture`` (any format Pillow reads) as the title's cover."""
    from PIL import Image

    try:
        image = Image.open(io.BytesIO(picture))
        image.load()
    except Exception as error:
        raise ValueError("That file is not a picture") from error
    out = io.BytesIO()
    image.convert("RGB").save(out, "JPEG", quality=90)
    ctx.files.save(novel.cover_file, out.getvalue())


def fix(
    novel_id: str,
    title: Optional[str] = None,
    kind: Optional[str] = None,
    picture: Optional[bytes] = None,
    find_poster: bool = False,
    signal: Optional[Event] = None,
) -> Novel:
    novel = ctx.novels.get(novel_id)
    changed: Dict[str, Any] = {}
    if title is not None:
        title = " ".join(title.split())
        if not title:
            raise ValueError("A title needs a name")
        changed["title"] = title
    if kind is not None:
        video = {str(tag).lower() for tag in novel.tags or []} & {
            name.lower() for name in VIDEO_KINDS.values()
        }
        # a video that no tag calls one yet may be given either sort
        text = {} if video else TEXT_KINDS
        if kind not in (COMIC_KINDS if novel.manga else {**VIDEO_KINDS, **text}):
            raise ValueError(f"Not a kind: {kind}")
        changed["kind"] = kind
    if picture is None and find_poster:
        from . import posters

        fixed: Dict[str, Any] = {**((novel.extra or {}).get("fixed") or {}), **changed}
        # a kind not changed here is the one its tags say (an anime film is a film)
        film = "movie" in {str(tag).lower() for tag in novel.tags or []}
        show = fixed["kind"] != "movie" if fixed.get("kind") else not film
        picture = posters.fetch(fixed.get("title") or novel.title, show, signal)
        if not picture:
            raise ValueError("No poster was found under that name and year")
    if picture is not None:
        save_cover(novel, picture)
        changed["cover"] = True
    # read again: a refresh may have changed the title while its poster was looked for
    with ctx.db.session() as sess:
        row = sess.get(Novel, novel_id)
        if row is None:
            raise ServerErrors.no_such_novel
        extra = {**(row.extra or {})}
        extra["fixed"] = {**(extra.get("fixed") or {}), **changed}
        if title is not None:
            extra.pop("meta", None)  # renamed: its details are looked up again under the new name
        row.extra = extra
        keep_fixes(row)
        sess.commit()
    return ctx.novels.get(novel_id)
