"""A novel read aloud, as an audiobook an iPhone plays in Books.

Each chapter is spoken by the computer's own voice (Windows' built-in one, no
internet), then ffmpeg joins them into one .m4b with a chapter mark per
chapter and the cover. iPhones do not show up as a drive over USB, so the file
is also dropped in iTunes' "Automatically Add" folder: the next sync carries it
to the phone, under Audiobooks.
"""

import logging
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from typing import Any, Dict, List, Optional, Tuple
import wave

from bs4 import BeautifulSoup

from ..context import ctx
from ..dao import Chapter
from .hls import ffmpeg

logger = logging.getLogger(__name__)

MAX_CHAPTERS = 200  # a long night of speaking already; more is another book
_NO_WINDOW = 0x08000000  # Windows: speak without flashing a console window

# Windows' own voice, reading a text file into a WAV file
_SAPI = """
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SetOutputToWaveFile($args[1])
$s.Speak([IO.File]::ReadAllText($args[0], [Text.Encoding]::UTF8))
$s.Dispose()
"""

_lock = threading.Lock()
_stop = threading.Event()
_state: Dict[str, Any] = {
    "running": False,
    "title": "",
    "done": 0,
    "total": 0,
    "file": "",
    "itunes": False,
    "error": "",
}


def status() -> Dict[str, Any]:
    with _lock:
        return dict(_state)


def stop() -> None:
    _stop.set()


def _voice() -> str:
    """Which voice there is to speak with: "sapi", "espeak", or ""."""
    if sys.platform == "win32":
        return "sapi"
    return "espeak" if shutil.which("espeak-ng") or shutil.which("espeak") else ""


def _speak(text: str, wav: Path) -> None:
    source = wav.with_suffix(".txt")
    source.write_text(text, encoding="utf-8")
    if _voice() == "sapi":
        script = wav.parent / "speak.ps1"
        if not script.is_file():
            script.write_text(_SAPI, encoding="utf-8")
        command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass"]
        command += ["-File", str(script), str(source), str(wav)]
        subprocess.run(command, check=True, capture_output=True, creationflags=_NO_WINDOW)
    else:
        espeak = shutil.which("espeak-ng") or shutil.which("espeak") or "espeak"
        command = [espeak, "-f", str(source), "-w", str(wav)]
        subprocess.run(command, check=True, capture_output=True)


def _text(chapter: Chapter) -> str:
    html = ctx.files.load_text(chapter.content_file)
    words = BeautifulSoup(html, "html.parser").get_text("\n")
    words = re.sub(r"\n\s*\n+", "\n\n", words).strip()
    return f"{chapter.title}.\n\n{words}"


def _seconds(wav: Path) -> float:
    with wave.open(str(wav)) as audio:
        return audio.getnframes() / float(audio.getframerate())


def _meta(value: str) -> str:
    """A value for ffmpeg's metadata file, its special characters escaped."""
    return re.sub(r"([=;#\\\n])", r"\\\1", value)


def _join(
    parts: List[Tuple[str, Path]], out: Path, title: str, author: str, cover: Optional[Path]
) -> None:
    exe = ffmpeg()
    if not exe:
        raise ValueError("ffmpeg is missing: it is needed to make the audiobook")
    work = parts[0][1].parent
    listing = work / "list.txt"
    listing.write_text("".join(f"file '{wav.as_posix()}'\n" for _, wav in parts), encoding="utf-8")
    lines = [";FFMETADATA1", f"title={_meta(title)}", f"album={_meta(title)}"]
    lines += [f"artist={_meta(author)}", "genre=Audiobook"]
    start = 0
    for name, wav in parts:
        end = start + int(_seconds(wav) * 1000)
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={start}", f"END={end}"]
        lines += [f"title={_meta(name)}"]
        start = end
    meta = work / "meta.txt"
    meta.write_text("\n".join(lines) + "\n", encoding="utf-8")
    command = [exe, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing)]
    command += ["-i", str(meta)]
    if cover:
        command += ["-i", str(cover), "-map", "2:v", "-c:v", "mjpeg"]
        command += ["-disposition:v", "attached_pic"]
    command += ["-map", "0:a", "-map_metadata", "1", "-map_chapters", "1"]
    command += ["-c:a", "aac", "-b:a", "64k", "-ac", "1", "-movflags", "+faststart"]
    part = out.with_name(f"{out.stem}.part.m4b")
    subprocess.run([*command, "-f", "mp4", str(part)], check=True, capture_output=True)
    part.replace(out)


def itunes_folder() -> Optional[Path]:
    """iTunes' (or the Apple Music app's) folder that adds whatever is put in it."""
    music = Path.home() / "Music"
    for folder in (
        music / "iTunes" / "iTunes Media" / "Automatically Add to iTunes",
        music / "Apple Music" / "Media" / "Automatically Add to Music",
    ):
        if folder.is_dir():
            return folder
    return None


def folder() -> Path:
    return ctx.files.resolve("exports") / "audiobooks"


def _safe(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", name)
    return re.sub(r"\s+", " ", name).strip(" .")[:120] or "Audiobook"


def _run(novel_id: str, chapters: List[Chapter]) -> None:
    novel = ctx.novels.get(novel_id)
    try:
        with tempfile.TemporaryDirectory(prefix="lncrawl-audiobook-") as tmp:
            parts: List[Tuple[str, Path]] = []
            for chapter in chapters:
                if _stop.is_set():
                    return
                wav = Path(tmp) / f"{chapter.serial:06d}.wav"
                _speak(_text(chapter), wav)
                parts.append((chapter.title or f"Chapter {chapter.serial}", wav))
                with _lock:
                    _state["done"] += 1
            first, last = chapters[0].serial, chapters[-1].serial
            span = f"{first}" if first == last else f"{first}-{last}"
            out = folder() / f"{_safe(novel.title)} ({span}).m4b"
            out.parent.mkdir(parents=True, exist_ok=True)
            cover = ctx.files.resolve(novel.cover_file)
            _join(
                parts,
                out,
                f"{novel.title} ({span})",
                novel.authors or "",
                cover if cover.is_file() else None,
            )
        itunes = itunes_folder()
        if itunes:
            shutil.copy2(out, itunes / out.name)  # iTunes moves it into its library
        with _lock:
            _state.update(file=str(out), itunes=bool(itunes))
    except Exception as error:
        logger.warning(f"Audiobook of {novel.title}: {error}")
        with _lock:
            _state["error"] = str(error)[:300]
    finally:
        with _lock:
            _state["running"] = False


def start(novel_id: str, first: int = 1, count: int = 20) -> Dict[str, Any]:
    """Speak ``count`` downloaded chapters from serial ``first`` on, in the background."""
    if not _voice():
        raise ValueError("This computer has no voice to read with")
    count = max(1, min(int(count), MAX_CHAPTERS))
    novel = ctx.novels.get(novel_id)
    chapters = [
        c
        for c in sorted(ctx.chapters.list(novel_id=novel_id), key=lambda c: c.serial)
        if c.serial >= first and c.is_done
    ][:count]
    if not chapters:
        raise ValueError("No downloaded chapters from there: get the chapters first")
    with _lock:
        if _state["running"]:
            raise ValueError(f"Already making the audiobook of {_state['title']}")
        _stop.clear()
        _state.update(
            running=True,
            title=novel.title,
            done=0,
            total=len(chapters),
            file="",
            itunes=False,
            error="",
        )
    threading.Thread(target=_run, args=(novel_id, chapters), daemon=True, name="audiobook").start()
    return status()


def show_folder() -> None:
    from ..utils.file_tools import open_folder

    folder().mkdir(parents=True, exist_ok=True)
    open_folder(folder())
