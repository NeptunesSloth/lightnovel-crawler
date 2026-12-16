"""Everything that needs a connection, in one go, while there is one.

A newer yt-dlp, the covers the app had to draw, episode names and season
posters for shows, new podcast episodes and channel uploads, and every chapter not downloaded yet (as much as fits on the
drive). Each step goes on if one before it fails: with signal for an hour, get
as much as can be got.
"""

import logging
import threading
import time
from typing import Any, Dict, List

import sqlmodel as sq

from ..context import ctx
from ..dao import Chapter, Novel, User
from . import covers, deploy_plan, episode_names, offline, unfinished, ytdlp_update

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_state: Dict[str, Any] = {"running": False, "step": "", "steps": {}}


def status() -> Dict[str, Any]:
    with _lock:
        return {**_state, "steps": dict(_state["steps"])}


def _say(step: str, text: str) -> None:
    with _lock:
        _state["steps"][step] = text


def _shows_unnamed() -> List[str]:
    """Shows with an episode still called only "Episode N"."""
    with ctx.db.session() as sess:
        titles = sess.exec(sq.select(Chapter.novel_id, Chapter.title)).all()
        shows = [n for n in sess.exec(sq.select(Novel)).all() if episode_names.is_show(n)]
    unnamed = {nid for nid, title in titles if episode_names._RE_UNNAMED.match(title or "")}
    return [show.id for show in shows if show.id in unnamed]


def _channels() -> List[str]:
    with ctx.db.session() as sess:
        novels = sess.exec(sq.select(Novel.url, Novel.tags)).all()
    return [url for url, tags in novels if "Channel" in (tags or [])]


def _downloads(user: User) -> None:
    # every kind, as long as there is time; the drive's free space is the limit
    plan = deploy_plan.plan(10**4, 24, list(deploy_plan.KINDS), adult=True)
    ids, urls, domains = unfinished._kept_by_downloads()
    todo = [
        item["url"]
        for item in plan["items"]
        if item["id"] not in ids
        and item["url"] not in urls
        and unfinished._domain(item["url"]) not in domains  # already downloading
    ]
    if not todo:
        _say("downloads", "Nothing left to download" + _left_out(plan) + ".")
        return
    jobs = ctx.jobs.bulk_download(user, todo)
    _say(
        "downloads",
        f"{len(todo)} title(s) queued in {len(jobs)} download(s): about "
        f"{plan['hours']} hours, {plan['bytes'] / 1024**3:.1f} GB{_left_out(plan)}. "
        "Watch them on the Jobs page.",
    )


def _left_out(plan: Dict[str, Any]) -> str:
    return f"; {plan['too_big']} left out for want of room" if plan["too_big"] else ""


def _run(user: User) -> None:
    def step(name: str, work: Any) -> None:
        with _lock:
            _state["step"] = name
        try:
            work()
        except Exception as error:
            logger.warning(f"Grab everything, {name}: {error}")
            _say(name, f"Failed: {str(error)[:200]}")

    def ytdlp() -> None:
        got = ytdlp_update.update()
        _say("ytdlp", f"Got {got}; it is used from the next start." if got else "Up to date.")

    def cover_pass() -> None:
        count = int(covers.find()["count"])
        if not count:
            _say("covers", "None missing.")
            return
        covers.start(user.id)
        _say("covers", f"Fetching {count} in the background.")

    def names() -> None:
        shows = _shows_unnamed()
        if not shows:
            _say("names", "No show is missing them.")
            return
        named = failed = 0
        for index, novel_id in enumerate(shows):
            _say("names", f"{index} of {len(shows)} show(s) looked up…")
            try:
                named += episode_names.add(novel_id)["named"]
            except Exception:
                failed += 1  # TVmaze does not know it: nothing to do with no name
            time.sleep(0.5)  # TVmaze allows 20 calls in 10 seconds
        _say(
            "names",
            f"{named} episode(s) named in {len(shows)} show(s)"
            + (f"; {failed} not found on TVmaze" if failed else "")
            + ".",
        )

    def podcast_pass() -> None:
        from . import podcasts

        done = podcasts.refresh()
        _say(
            "podcasts",
            f"{done['got']} new episode(s) downloaded"
            + (f"; {done['failed']} could not be" if done["failed"] else "")
            + "."
            if podcasts._followed()
            else "None followed.",
        )

    def channel_pass() -> None:
        channels = _channels()
        if not channels:
            _say("channels", "None followed.")
            return
        failed = 0
        for index, url in enumerate(channels):
            _say("channels", f"{index} of {len(channels)} channel(s) looked at…")
            try:
                ctx.crawler.fetch_novel(user.id, url)  # new uploads are added at the end
            except Exception as error:
                logger.info(f"Channel {url}: {error}")
                failed += 1
        _say(
            "channels",
            f"{len(channels) - failed} channel(s) looked at; new uploads download next"
            + (f"; {failed} could not be reached" if failed else "")
            + ".",
        )

    def details() -> None:
        from . import metadata

        todo = metadata.titles_wanting()
        if not todo:
            _say("details", "Every film, show and anime has them.")
            return
        found = 0
        for index, novel_id in enumerate(todo):
            _say("details", f"{index} of {len(todo)} title(s) looked up…")
            try:
                found += bool(metadata.apply(novel_id)["found"])
            except Exception as error:
                logger.info(f"Details for {novel_id}: {error}")
            time.sleep(0.3)  # gentle on free catalogues
        _say(
            "details",
            f"Details for {found} of {len(todo)} title(s)"
            + (
                f"; {len(todo) - found} not found (rename them in Fix details)"
                if found < len(todo)
                else ""
            )
            + ".",
        )

    try:
        step("ytdlp", ytdlp)
        step("covers", cover_pass)
        step("names", names)
        step("podcasts", podcast_pass)
        step("channels", channel_pass)
        step("downloads", lambda: _downloads(user))
        step("details", details)  # last: the downloads are on their way meanwhile
    finally:
        with _lock:
            _state.update(running=False, step="")


def start(user: User) -> Dict[str, Any]:
    if offline.is_on():
        raise ValueError("Offline mode is on: turn it off first")
    with _lock:
        if _state["running"]:
            return status()
        _state.update(running=True, step="", steps={})
    threading.Thread(target=_run, args=(user,), daemon=True, name="grab-all").start()
    return status()
