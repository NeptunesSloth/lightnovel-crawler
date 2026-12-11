"""Planning what to fetch before a deployment: enough to fill the months away.

Given how long, how many hours a day, which kinds and how much room, it picks
whole titles that are not fully downloaded yet: the ones being read or watched
first, then favourites, then those others liked, then the site's best ranked.
The kinds take turns, so a pack is not all one thing.
"""

import shutil
from typing import Any, Dict, List, Optional, Tuple

import sqlalchemy as sa
import sqlmodel as sq

from ..context import ctx
from ..dao import Chapter, Novel
from .library_export import is_nsfw

KINDS = ("novel", "manga", "anime", "tv", "movie")

# minutes a chapter or an episode takes, and roughly how much room it needs
# shortcut: fixed guesses per kind, measure finished titles if packs come out far off
MINUTES = {"novel": 12, "manga": 6, "anime": 24, "tv": 45, "movie": 110}
BYTES = {
    "novel": 25 * 1024,
    "manga": 15 * 1024**2,
    "anime": 300 * 1024**2,
    "tv": 500 * 1024**2,
    "movie": 2 * 1024**3,
}
SPARE = 20 * 1024**3  # left free on the drive when no room is given


def kind_of(novel: Novel) -> str:
    """As the Reader tells it (mediaType), with every comic as manga."""
    if novel.manga:
        return "manga"
    tags = [str(tag).strip().lower() for tag in novel.tags or []]
    if "anime" in " ".join(tags).split():
        return "anime"
    if "tv show" in tags:
        return "tv"
    if "movie" in tags:
        return "movie"
    return "novel"


def _rank(novel: Novel) -> int:
    try:
        return int((novel.extra or {}).get("rank") or 0) or 10**9
    except (TypeError, ValueError):
        return 10**9


def _liked_by_others(novel: Novel) -> bool:
    stars = [v for v in ((novel.extra or {}).get("passed_along") or {}).values() if v]
    try:
        return bool(stars) and sum(float(v) for v in stars) / len(stars) >= 4
    except (TypeError, ValueError):
        return False


def _order_key(
    novel: Novel, done: int, reading: Dict[str, Any], favs: Dict[str, Any]
) -> Tuple[Any, ...]:
    return (
        novel.id not in reading,
        not (favs.get(novel.id) or {}).get("on"),
        not _liked_by_others(novel),
        _rank(novel),
        not done,  # one part way through before one with only its details
        -(novel.created_at or 0),
    )


def plan(
    months: float,
    hours: float,
    kinds: List[str],
    space_gb: float = 0,
    adult: bool = False,
    user_extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Whole titles to fetch for ``months`` at ``hours`` a day, fitted to the room."""
    kinds = [kind for kind in KINDS if kind in kinds]
    if not kinds:
        raise ValueError("Choose at least one kind")
    if months <= 0 or hours <= 0:
        raise ValueError("Give the months away and the hours a day")
    want = months * 30 * hours * 60  # minutes
    if space_gb > 0:
        room = int(space_gb * 1024**3)
    else:
        room = max(0, shutil.disk_usage(ctx.config.app.app_dir).free - SPARE)

    with ctx.db.session() as sess:
        counts = sess.execute(
            sa.select(sq.col(Chapter.novel_id), sq.col(Chapter.is_done), sq.func.count()).group_by(
                sq.col(Chapter.novel_id), sq.col(Chapter.is_done)
            )
        ).all()
        novels = list(sess.exec(sq.select(Novel)).all())
    chapters: Dict[str, List[int]] = {}
    for novel_id, is_done, count in counts:
        total_done = chapters.setdefault(novel_id, [0, 0])
        total_done[0] += int(count or 0)
        if is_done:
            total_done[1] += int(count or 0)

    state = (user_extra or {}).get("reader_state") or {}
    reading = state.get("pos") or {}
    favs = state.get("favitems") or {}
    queues: Dict[str, List[Tuple[Novel, int, int]]] = {kind: [] for kind in kinds}
    for novel in novels:
        total, done = chapters.get(novel.id, [0, 0])
        if total <= done or not str(novel.url or "").startswith(("http://", "https://")):
            continue  # all here, or not from a site (added from this computer)
        if not adult and is_nsfw(list(novel.tags or [])):
            continue
        if "Podcast" in (novel.tags or []):
            continue  # its newest episodes come by themselves (Grab everything)
        kind = kind_of(novel)
        if kind in queues:
            queues[kind].append((novel, total, done))
    for queue in queues.values():
        queue.sort(key=lambda item: _order_key(item[0], item[2], reading, favs))

    items: List[Dict[str, Any]] = []
    minutes = size = 0
    too_big = 0
    while minutes < want and any(queues.values()):
        for kind in kinds:  # each kind in turn, so the pack is a mix
            if minutes >= want or not queues[kind]:
                continue
            novel, total, done = queues[kind].pop(0)
            missing = total - done
            needs = missing * BYTES[kind]
            if size + needs > room:
                too_big += 1
                continue  # a smaller one further down may still fit
            minutes += missing * MINUTES[kind]
            size += needs
            items.append(
                {
                    "id": novel.id,
                    "title": novel.title,
                    "url": novel.url,
                    "kind": kind,
                    "missing": missing,
                    "hours": round(missing * MINUTES[kind] / 60, 1),
                    "bytes": needs,
                }
            )
    return {
        "items": items,
        "hours": round(minutes / 60, 1),
        "wanted_hours": round(want / 60, 1),
        "bytes": size,
        "room": room,
        "too_big": too_big,
        "by_kind": {
            kind: round(sum(i["hours"] for i in items if i["kind"] == kind), 1) for kind in kinds
        },
    }
