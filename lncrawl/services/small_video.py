"""A smaller copy of a film or an episode, made while it is watched, for mobile data.

The video is offered as HLS: a list of 6-second pieces, each made from the
library's file when it is asked for, at 480 lines and a low bitrate (about
0.7 GB an hour, a quarter of a typical 1080p file or less). Nothing is kept on
disk. Every piece can be asked for on its own, so the player can jump anywhere.
"""

import logging
from pathlib import Path
import re
import subprocess
import threading
from typing import Dict, List, Tuple

from .hls import ffmpeg

logger = logging.getLogger(__name__)

PIECE = 6.0  # seconds
HEIGHT = 480
# a laptop shrinks a piece in about a second; more at once only slows each down
_at_once = threading.Semaphore(2)
_lengths: Dict[Tuple[str, float], float] = {}
_RE_DURATION = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


def length(video: Path) -> float:
    """How long the video plays, in seconds (0 if it cannot be told)."""
    key = (str(video), video.stat().st_mtime)
    if key in _lengths:
        return _lengths[key]
    tool = ffmpeg()
    if not tool:
        raise RuntimeError("ffmpeg is not available to make a smaller video")
    done = subprocess.run(
        [tool, "-hide_banner", "-i", str(video)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    match = _RE_DURATION.search(done.stderr)
    seconds = (
        int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))
        if match
        else 0.0
    )
    _lengths[key] = seconds
    return seconds


def playlist(video: Path, piece_url: str) -> str:
    """The HLS list of ``video``'s pieces; ``piece_url`` has ``{n}`` where a piece's number goes."""
    total = length(video)
    if total <= 0:
        raise RuntimeError("How long the video plays could not be told")
    lines: List[str] = [
        "#EXTM3U",
        "#EXT-X-VERSION:3",
        f"#EXT-X-TARGETDURATION:{int(PIECE)}",
        "#EXT-X-MEDIA-SEQUENCE:0",
        "#EXT-X-PLAYLIST-TYPE:VOD",
    ]
    number, start = 0, 0.0
    while start < total - 0.05:
        lines += [f"#EXTINF:{min(PIECE, total - start):.3f},", piece_url.format(n=number)]
        number += 1
        start = number * PIECE
    lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


def piece(video: Path, number: int) -> bytes:
    """Piece ``number`` of ``video``, made smaller: MPEG-TS, H.264 and AAC."""
    tool = ffmpeg()
    if not tool:
        raise RuntimeError("ffmpeg is not available to make a smaller video")
    start = number * PIECE
    command = [tool, "-v", "error", "-ss", f"{start:.3f}", "-t", f"{PIECE:.3f}", "-i", str(video)]
    command += ["-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]
    command += ["-vf", f"scale=-2:'min({HEIGHT},ih)'", "-c:v", "libx264", "-preset", "veryfast"]
    command += ["-crf", "28", "-maxrate", "1200k", "-bufsize", "2400k", "-pix_fmt", "yuv420p"]
    command += ["-c:a", "aac", "-b:a", "96k", "-ac", "2"]
    # each piece carries its own place in the film, so the player joins them seamlessly
    command += ["-output_ts_offset", f"{start:.3f}", "-muxdelay", "0", "-f", "mpegts", "pipe:1"]
    with _at_once:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    if done.returncode != 0 or not done.stdout:
        raise RuntimeError(done.stderr.decode(errors="replace")[-300:] or "ffmpeg made nothing")
    return done.stdout
