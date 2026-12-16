"""The video on a web page, for a link no source of this app was written for.

yt-dlp finds what a page plays (it knows a great many sites, and reads a plain
page's own ``<video>``) and fetches it. A page with one video is a film; one
that lists several is a show, each an episode. What is fetched is kept in the
library as an anime's episodes are, so the Reader plays it with no connection.

It does not get past copy protection, and nothing here tries to.
"""

import logging
from pathlib import Path
import re
from threading import Event, Lock
import time
from typing import Any, Dict, List, Optional, Tuple

from ..exceptions import AbortedException
from . import ytdlp_update

logger = logging.getLogger(__name__)

HEIGHT = 720  # the picture wanted: the tallest offered that is no taller
# what a page was found to hold is kept this long: a download asks several times
PROBE_KEEP = 600.0
# a refusal (rate-limited, blocked) is kept only this long: the site may answer next time
REFUSED_KEEP = 30.0
_probed: Dict[str, Tuple[float, Optional[Dict[str, Any]], str]] = {}
_lock = Lock()
# a YouTube channel's page, whose uploads are listed newest first
_CHANNEL = re.compile(
    r"^https?://(?:www\.|m\.)?youtube\.com/(@[^/?#]+|channel/[^/?#]+|c/[^/?#]+|user/[^/?#]+)"
    r"(?:/(videos|streams))?/?(?:[?#].*)?$",
    re.I,
)


class _Quiet:
    """yt-dlp's messages, kept out of the console: errors are raised, and reported by the job."""

    def debug(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        pass

    def error(self, message: str) -> None:
        logger.info(f"yt-dlp: {message}")


def available() -> bool:
    try:
        ytdlp_update.use_newest()
        import yt_dlp  # noqa: F401
    except Exception:
        return False
    return True


def _options(**more: Any) -> Dict[str, Any]:
    options: Dict[str, Any] = {"quiet": True, "no_warnings": True, "logger": _Quiet()}
    options.update(more)
    return options


def channel_uploads(url: str) -> Optional[str]:
    """The uploads list of the YouTube channel ``url`` is, or None if it is not one."""
    found = _CHANNEL.match(url)
    if not found:
        return None
    return f"https://www.youtube.com/{found.group(1)}/{found.group(2) or 'videos'}"


def probe(url: str) -> Optional[Dict[str, Any]]:
    """What ``url`` plays: its title and its videos in order, or None if it plays nothing.

    ``{"title", "synopsis", "cover", "videos": [{"title", "url"}]}``; one video
    is a film, several the episodes of a show. A YouTube channel's uploads come
    oldest first (``"channel": True``), so a new one is added at the end and the
    episodes already kept keep their numbers.
    """
    now = time.monotonic()
    with _lock:
        kept = _probed.get(url)
        if kept is not None and now - kept[0] < (REFUSED_KEEP if kept[2] else PROBE_KEEP):
            return kept[1]
    found: Optional[Dict[str, Any]] = None
    reason = ""
    uploads = channel_uploads(url)
    if available():
        import yt_dlp

        try:
            flat: Any = _options(extract_flat="in_playlist", skip_download=True)
            with yt_dlp.YoutubeDL(flat) as ydl:
                # unresolved first: another site's player embedded in this page
                # (a novel's trailer) is not the page's own video
                shallow: Any = ydl.extract_info(uploads or url, download=False, process=False)
                info: Any = (
                    None
                    if _embeds_only(shallow, url)
                    else ydl.extract_info(uploads or url, download=False)
                )
        except Exception as error:
            logger.info(f"No video was found at {url}: {str(error)[:200]}")
            info = None
            said = str(error).replace("ERROR: ", "")
            # "the page plays nothing" needs no saying; a site that refused does
            if "Unsupported URL" not in said:
                reason = re.sub(r"\s*\(caused by .*$", "", said, flags=re.S)[:240]
        if isinstance(info, dict):
            videos: List[Dict[str, str]] = []
            if info.get("_type") == "playlist":
                entries: List[Any] = list(info.get("entries") or [])
                for index, entry in enumerate(entries, start=1):
                    address = isinstance(entry, dict) and (
                        entry.get("url") or entry.get("webpage_url")
                    )
                    if address:
                        title = str(entry.get("title") or "").strip() or f"Episode {index}"
                        videos.append({"title": title, "url": str(address)})
            else:
                videos.append({"title": str(info.get("title") or "").strip(), "url": url})
                # a plain page's one video is numbered by yt-dlp: "A Film (1)"
                if info.get("extractor") in ("html5", "generic"):
                    # and a link to a file is titled by its name: "ALVIN_AND_THE_CHIPMUNKS"
                    named = re.sub(r"\s\(1\)$", "", str(info.get("title") or ""))
                    info["title"] = named.replace("_", " ").strip()
            title = str(info.get("title") or "").strip()
            cover = str(info.get("thumbnail") or "")
            if uploads:
                videos.reverse()
                title = str(info.get("channel") or info.get("uploader") or "").strip() or title
                title = re.sub(r" - (Videos|Live)$", "", title)
                pictures = [p for p in info.get("thumbnails") or [] if isinstance(p, dict)]
                cover = cover or str(pictures[-1].get("url") or "") if pictures else cover
            if videos:
                found = {
                    "title": title or url,
                    "synopsis": str(info.get("description") or "").strip(),
                    "cover": cover,
                    "channel": bool(uploads),
                    "videos": videos,
                    # the sites yt-dlp knows as adult ones say so of each video
                    "adult": any(
                        int(part.get("age_limit") or 0) >= 18
                        for part in [info] + list(info.get("entries") or [])
                        if isinstance(part, dict)
                    ),
                }
    with _lock:
        _probed[url] = (now, found, reason)
        for old in [key for key, kept_at in _probed.items() if now - kept_at[0] > PROBE_KEEP]:
            _probed.pop(old, None)
    return found


def _embeds_only(info: Any, url: str) -> bool:
    """Whether all a page plays is other sites' players embedded in it."""
    from urllib.parse import urlsplit

    if not isinstance(info, dict):
        return False
    home = urlsplit(url).hostname or ""
    refs = [info] if info.get("_type") in ("url", "url_transparent") else []
    if info.get("_type") == "playlist":
        entries = list(info.get("entries") or [])
        refs = [
            e
            for e in entries
            if isinstance(e, dict) and e.get("_type") in ("url", "url_transparent")
        ]
        if len(refs) != len(entries):
            return False  # some of it is the page's own
    if not refs:
        return False
    return all((urlsplit(str(ref.get("url") or "")).hostname or "") != home for ref in refs)


def why_not(url: str) -> str:
    """Why the last look at ``url`` found no video, when the site said: it refused, it was down."""
    with _lock:
        kept = _probed.get(url)
    return kept[2] if kept is not None else ""


def save(url: str, target: Path, signal: Optional[Event] = None) -> None:
    """Fetch the video ``url`` plays as the MP4 ``target``, with its subtitles beside it.

    Subtitles land as ``<target's name>.<language>.vtt``, as the library names
    them. Raises with yt-dlp's own reason when the page will not give its video.
    """
    ytdlp_update.use_newest()
    import yt_dlp

    from ..core import transfer
    from .hls import ffmpeg

    def hook(_progress: Dict[str, Any]) -> None:
        if signal is not None and signal.is_set():
            raise AbortedException()
        transfer.note()  # still arriving: not a hang

    target.parent.mkdir(parents=True, exist_ok=True)
    stem = target.with_suffix("")
    options: Any = _options(
        format=f"bv*[height<={HEIGHT}]+ba/b[height<={HEIGHT}]/bv*+ba/b",
        merge_output_format="mp4",
        outtmpl=f"{stem}.%(ext)s",
        noplaylist=True,
        overwrites=True,
        retries=3,
        fragment_retries=5,
        progress_hooks=[hook],
        writesubtitles=True,
        subtitleslangs=["en.*", "en"],
        subtitlesformat="vtt/best",
        postprocessors=[
            {"key": "FFmpegSubtitlesConvertor", "format": "vtt"},
            {"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"},
        ],
    )
    tool = ffmpeg()
    if tool:
        options["ffmpeg_location"] = tool
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            ydl.download([url])
    except AbortedException:
        raise
    except Exception as error:
        if signal is not None and signal.is_set():
            raise AbortedException() from error
        raise ValueError(str(error).replace("ERROR: ", "")[:300]) from error
    if not target.is_file():
        # it came in a container that would not be made an MP4 by remuxing
        others = [
            file
            for file in target.parent.glob(f"{target.stem}.*")
            if file.suffix.lower() in (".webm", ".mkv", ".flv", ".mov", ".avi", ".ts")
        ]
        if others:
            from .own_videos import _into_mp4

            try:
                _into_mp4(others[0], target, signal or Event())
            finally:
                others[0].unlink(missing_ok=True)


def tracks_beside(target: Path) -> str:
    """The player's <track> lines for the subtitle files kept beside a video."""
    tracks = ""
    for file in sorted(target.parent.glob(f"{target.stem}.*.vtt")):
        language = file.name[len(target.stem) + 1 : -len(".vtt")].lower()[:8] or "und"
        first = " default" if not tracks else ""
        tracks += (
            f'<track kind="subtitles" srclang="{language}" label="{language}" '
            f'src="videos/{file.name}"{first}>'
        )
    return tracks
