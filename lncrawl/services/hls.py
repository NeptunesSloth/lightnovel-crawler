"""Saving a video that comes as an HLS stream as one MP4 in the library.

Such a stream is a playlist of a few hundred short pieces, often with the
sound as pieces of its own. The pieces are fetched in order with the source's
own crawler and written one after another; ffmpeg then only joins picture and
sound into an MP4 a browser plays, on this computer, with no connection.

Not handled, and refused with the reason: a stream whose pieces are encrypted,
and one whose pieces are fragments of an MP4 (they need an opening piece).
"""

import logging
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

from ..core import transfer
from ..exceptions import AbortedException, EmptyChapterError

logger = logging.getLogger(__name__)

HEIGHT = 720  # the picture wanted: the tallest offered that is no taller
_RE_ATTR = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')


def ffmpeg() -> Optional[str]:
    """The ffmpeg to join with: the one that comes with the app, else one installed here."""
    try:
        import imageio_ffmpeg

        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled and Path(bundled).is_file():
            return str(bundled)
    except Exception:
        pass  # not packaged with this build: look on the computer
    return shutil.which("ffmpeg")


def _attrs(line: str) -> Dict[str, str]:
    return {key: value.strip('"') for key, value in _RE_ATTR.findall(line.split(":", 1)[-1])}


def parse_master(text: str, base: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """(the pictures offered, the sounds offered) of a master playlist."""
    variants: List[Dict[str, Any]] = []
    audios: List[Dict[str, Any]] = []
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for index, line in enumerate(lines):
        if line.startswith("#EXT-X-MEDIA:"):
            found = _attrs(line)
            if found.get("TYPE") == "AUDIO" and found.get("URI"):
                audios.append(
                    {
                        "group": found.get("GROUP-ID", ""),
                        "language": found.get("LANGUAGE", "").lower(),
                        "default": found.get("DEFAULT", "").upper() == "YES",
                        "url": urljoin(base, found["URI"]),
                    }
                )
        elif line.startswith("#EXT-X-STREAM-INF:") and index + 1 < len(lines):
            found = _attrs(line)
            size = found.get("RESOLUTION", "0x0").lower().split("x")
            variants.append(
                {
                    "height": int(size[-1]) if size[-1].isdigit() else 0,
                    "audio": found.get("AUDIO", ""),
                    "url": urljoin(base, lines[index + 1]),
                }
            )
    return variants, audios


def pick_variant(variants: List[Dict[str, Any]], height: int = HEIGHT) -> Dict[str, Any]:
    """The tallest picture no taller than wanted; the smallest when all are taller."""
    fitting = [v for v in variants if 0 < v["height"] <= height]
    if fitting:
        return max(fitting, key=lambda v: v["height"])
    return min(variants, key=lambda v: v["height"] or 10**6)


def pick_audio(
    audios: List[Dict[str, Any]], variant: Dict[str, Any], language: str = ""
) -> Optional[Dict[str, Any]]:
    """The picture's sound: in the language asked for, else the stream's own choice.

    A stream may list each language once for every batch its pictures were made
    in; the one made with this picture has the address most like the picture's.
    """
    group = [a for a in audios if a["group"] == variant.get("audio")] or audios
    if not group:
        return None
    spoken = [a for a in group if language and a["language"] == language.lower()]
    chosen = spoken or [a for a in group if a["default"]] or group

    def alike(audio: Dict[str, Any]) -> int:
        same = 0
        for a, b in zip(audio["url"], variant["url"]):
            if a != b:
                break
            same += 1
        return same

    return max(chosen, key=alike)


def pieces(text: str, base: str) -> List[str]:
    """The addresses of a playlist's pieces, in order."""
    found: List[str] = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-KEY") and "METHOD=NONE" not in line:
            raise EmptyChapterError(
                "The stream's pieces are encrypted: not something this app opens"
            )
        if line.startswith("#EXT-X-MAP"):
            raise EmptyChapterError(
                "The stream is in a form this app cannot join yet (fragmented MP4)"
            )
        if line and not line.startswith("#"):
            found.append(urljoin(base, line))
    return found


def _text(crawler: Any, url: str, headers: Dict[str, str]) -> str:
    response = crawler.scraper.fetch("GET", url, headers=headers, navigation=False)
    return response.text


def _gather(
    crawler: Any, urls: List[str], headers: Dict[str, str], target: Path, signal: Any
) -> None:
    """Write the pieces at ``urls`` to ``target``, one after another."""
    with open(target, "wb") as out:
        for url in urls:
            if signal is not None and signal.is_set():
                raise AbortedException()
            data = b""
            for attempt in range(3):
                try:
                    data = crawler.scraper.fetch(
                        "GET", url, headers=headers, navigation=False
                    ).content
                except AbortedException:
                    raise
                except Exception as error:
                    if attempt == 2:
                        raise EmptyChapterError(f"A piece of the video would not come: {error}")
                    continue
                if data[:1] == b"G":  # a piece of an MPEG stream starts so
                    break
            if data[:1] != b"G":
                raise EmptyChapterError("A piece of the video was not video (blocked, or gone)")
            out.write(data)
            transfer.note()  # still arriving: not a hang


def save(crawler: Any, video: Dict[str, Any], target: Path, signal: Any = None) -> None:
    """Save the stream ``video`` names as the MP4 ``target``."""
    tool = ffmpeg()
    if not tool:
        raise EmptyChapterError(
            "This site's episodes are joined with ffmpeg, which is not installed on this computer"
        )
    headers = dict(video.get("headers") or {})
    piece_headers = dict(video.get("piece_headers") or headers)
    master_url = str(video["url"])
    variants, audios = parse_master(_text(crawler, master_url, headers), master_url)
    if not variants:
        raise EmptyChapterError("The stream offers no picture")
    variant = pick_variant(variants, int(video.get("height") or HEIGHT))
    audio = pick_audio(audios, variant, str(video.get("language") or ""))
    picture = target.with_name(target.name + ".picture.ts")
    sound = target.with_name(target.name + ".sound.ts")
    joined = target.with_name(target.name + ".part.mp4")
    try:
        _gather(
            crawler,
            pieces(_text(crawler, variant["url"], headers), variant["url"]),
            piece_headers,
            picture,
            signal,
        )
        command = [tool, "-v", "error", "-y", "-i", str(picture)]
        if audio is not None:
            _gather(
                crawler,
                pieces(_text(crawler, audio["url"], headers), audio["url"]),
                piece_headers,
                sound,
                signal,
            )
            command += ["-i", str(sound), "-map", "0:v:0", "-map", "1:a:0"]
        command += ["-c", "copy", "-movflags", "+faststart", str(joined)]
        done = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=900
        )
        if done.returncode != 0 or not joined.is_file():
            reason = (done.stderr or "").strip().splitlines()[-1:] or ["no reason given"]
            raise EmptyChapterError(f"The video's pieces could not be joined: {reason[0][:200]}")
        joined.replace(target)
        logger.info(f"Saved {target.name}: {variant['height']}p, {target.stat().st_size} bytes")
    finally:
        for leftover in (picture, sound, joined):
            leftover.unlink(missing_ok=True)
