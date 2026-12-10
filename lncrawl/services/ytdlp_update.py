"""Keeping yt-dlp up to date, in the built app too.

Video sites change their pages often, and an old yt-dlp stops finding their
videos. The built app carries the yt-dlp it was built with and cannot be
upgraded with pip, so once a day the newest release is fetched from PyPI (its
wheel, checked against PyPI's SHA-256) into the data folder's ``tools`` folder,
and used from there at the next start. A release that fails to load is set
aside and the one built in is used.
"""

import hashlib
import importlib.abc
import importlib.machinery
import json
import logging
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any, List, Optional, Tuple

logger = logging.getLogger(__name__)

PYPI = "https://pypi.org/pypi/yt-dlp/json"
CHECK_EVERY = 24 * 3600.0
_RE_WHEEL = re.compile(r"^yt_dlp-(\d+(?:\.\d+)*)-py3-none-any\.whl$")
_loaded = False
_lock = threading.Lock()


def _version(text: str) -> Tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", text))


def _folder() -> Path:
    from ..context import ctx

    return Path(ctx.config.app.app_dir) / "tools"


def _wheels(folder: Path) -> List[Path]:
    """The downloaded releases, newest first."""
    try:
        found = [f for f in folder.iterdir() if _RE_WHEEL.match(f.name)]
    except OSError:
        return []
    return sorted(found, key=lambda f: _version(_RE_WHEEL.match(f.name).group(1)), reverse=True)  # type: ignore[union-attr]


class _FromWheel(importlib.abc.MetaPathFinder):
    """yt_dlp from the wheel: ahead of the built app's own importer, which ignores sys.path."""

    def __init__(self, wheel: Path) -> None:
        self.wheel = str(wheel)

    def find_spec(self, fullname: str, path: Any, target: Any = None) -> Any:
        if fullname == "yt_dlp":
            return importlib.machinery.PathFinder.find_spec(fullname, [self.wheel])
        if fullname.startswith("yt_dlp."):
            return importlib.machinery.PathFinder.find_spec(fullname, path)
        return None


def _forget() -> None:
    for name in [n for n in sys.modules if n == "yt_dlp" or n.startswith("yt_dlp.")]:
        del sys.modules[name]


def use_newest(folder: Optional[Path] = None) -> None:
    """Have ``import yt_dlp`` give the newest release downloaded, if newer than the one built in.

    Call before yt_dlp is first imported; later calls do nothing.
    """
    global _loaded
    with _lock:
        if _loaded:
            return
        _loaded = True
        if "yt_dlp" in sys.modules:
            return
        try:
            wheels = _wheels(folder or _folder())
        except Exception:
            return
        built_in = _built_in_version()
        for wheel in wheels:
            name = _RE_WHEEL.match(wheel.name)
            if built_in and name and _version(name.group(1)) <= _version(built_in):
                return  # the app was updated since: the one built in is as new
            finder = _FromWheel(wheel)
            sys.meta_path.insert(0, finder)
            try:
                import yt_dlp  # noqa: F401

                logger.info(f"Using yt-dlp {wheel.name}")
                return
            except Exception as error:
                logger.warning(f"yt-dlp {wheel.name} could not be loaded, set aside: {error}")
                sys.meta_path.remove(finder)
                _forget()
                try:
                    wheel.rename(wheel.with_name(f"{wheel.name}.bad"))
                except OSError:
                    pass


def _runs_here(requires: str) -> bool:
    """Whether this Python is one the release supports (">=3.10")."""
    try:
        from packaging.specifiers import SpecifierSet

        return not requires or SpecifierSet(requires).contains(sys.version.split()[0])
    except Exception:
        return True  # cannot tell: fetched, and set aside at the next start if it fails


def _built_in_version() -> str:
    """The version of the yt-dlp the app came with, read without importing it."""
    try:
        from importlib.metadata import version

        return version("yt_dlp")
    except Exception:
        return ""  # not known (a build without its metadata): any download is taken as newer


def current_version() -> str:
    use_newest()  # the one in use: a download newer than the built-in one, if there is one
    try:
        import yt_dlp.version

        return str(yt_dlp.version.__version__)
    except Exception:
        return ""


def update(folder: Optional[Path] = None) -> str:
    """Fetch the newest release if newer than what is in use: its file name, or ""."""
    from ..context import ctx

    folder = folder or _folder()
    data: Any = json.loads(ctx.http.get(PYPI))
    latest = str(data["info"]["version"])
    if not _runs_here(str(data["info"].get("requires_python") or "")):
        return ""
    have = [_RE_WHEEL.match(w.name).group(1) for w in _wheels(folder)]  # type: ignore[union-attr]
    if _version(latest) <= max([_version(current_version())] + [_version(v) for v in have]):
        return ""
    wheel = next(
        (u for u in data.get("urls") or [] if _RE_WHEEL.match(str(u.get("filename")))), None
    )
    if not wheel or (folder / f"{wheel['filename']}.bad").exists():
        return ""  # one that failed to load here is not fetched again
    content = ctx.http.get(str(wheel["url"]))
    if hashlib.sha256(content).hexdigest() != wheel["digests"]["sha256"]:
        raise ValueError(f"{wheel['filename']} did not match PyPI's checksum")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / str(wheel["filename"])
    part = target.with_name(f"{target.name}.part")
    part.write_bytes(content)
    part.replace(target)
    for old in _wheels(folder)[2:]:  # the newest and the one before, in case it fails
        old.unlink(missing_ok=True)
    logger.info(f"yt-dlp {latest} downloaded; it is used from the next start")
    return target.name


def _daily() -> None:
    stamp = _folder() / "yt-dlp-checked"
    while True:
        try:
            if not stamp.is_file() or time.time() - stamp.stat().st_mtime > CHECK_EVERY:
                update()
                stamp.parent.mkdir(parents=True, exist_ok=True)
                stamp.write_text(str(int(time.time())))
        except Exception as error:
            logger.info(f"Could not check for a newer yt-dlp: {str(error)[:200]}")
        time.sleep(3600)


def start() -> None:
    """Check once a day, in the background, for a newer yt-dlp."""
    threading.Thread(target=_daily, daemon=True, name="yt-dlp-update").start()
