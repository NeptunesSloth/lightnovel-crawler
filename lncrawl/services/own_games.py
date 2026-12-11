"""Games on this computer: DRM-free ones (GOG and the like), with a check that each plays offline.

A folder of games is looked through: each folder under it with a program in it
is one game. A GOG game says its name and the program to start in its
``goggame-*.info``; for any other the biggest program that is not an installer
or a helper is taken. What would stop it starting with no signal is looked for
by the files a store's sign-in leaves beside a game (Steam, Epic, Ubisoft, EA).
The list is kept in the library's folder, so it goes where the library goes.
"""

import json
import logging
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Dict, List, Optional

from ..context import ctx

logger = logging.getLogger(__name__)

LIST = "games.json"
DEPTH = 4
# programs beside a game that are not the game
_NOT_THE_GAME = re.compile(
    r"(?i)^(unins\d*|setup|install(er)?|vc_?redist.*|dxsetup|dxwebsetup|oalinst|"
    r"unitycrashhandler(32|64)?|crashreport.*|crashpad.*|.*crash.?handler.*|ue4prereq.*|"
    r"dotnet.*|physx.*|launcher_?helper|cefsharp.*|easyanticheat.*|redist.*|config(urator)?)$"
)
# a store's sign-in, by the file it leaves beside the game
_STORES = {
    "steam_api.dll": "Steam",
    "steam_api64.dll": "Steam",
    "eossdk-win64-shipping.dll": "Epic Games",
    "eossdk-win32-shipping.dll": "Epic Games",
    "uplay_r1_loader.dll": "Ubisoft Connect",
    "uplay_r1_loader64.dll": "Ubisoft Connect",
    "upc_r2_loader64.dll": "Ubisoft Connect",
    "activation.dll": "EA app",
    "activation64.dll": "EA app",
}


def _list_file() -> Path:
    return Path(ctx.config.app.app_dir) / LIST  # read each time: the library can move


def load() -> List[Dict[str, Any]]:
    try:
        found = json.loads(_list_file().read_text(encoding="utf-8"))
        return found if isinstance(found, list) else []
    except (OSError, ValueError):
        return []


def _save(games: List[Dict[str, Any]]) -> None:
    file = _list_file()
    part = file.with_name(f"{file.name}.part")
    part.write_text(json.dumps(games, indent=1), encoding="utf-8")
    os.replace(part, file)


def _gog(folder: Path) -> Optional[Dict[str, str]]:
    """A GOG game's own name and program, from its goggame-*.info."""
    for info in sorted(folder.glob("goggame-*.info")):
        try:
            said = json.loads(info.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        tasks = [t for t in said.get("playTasks") or [] if isinstance(t, dict) and t.get("path")]
        tasks.sort(key=lambda t: not t.get("isPrimary"))
        if tasks:
            return {"name": str(said.get("name") or folder.name), "exe": str(tasks[0]["path"])}
    return None


def _files(folder: Path, depth: int = DEPTH) -> List[Path]:
    found: List[Path] = []
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return found
    for entry in entries:
        if entry.is_dir() and depth > 0:
            found += _files(Path(entry.path), depth - 1)
        elif entry.is_file():
            found.append(Path(entry.path))
    return found


def check(folder: Path, exe: Path) -> List[str]:
    """What would stop the game starting with no signal: the stores it signs in to."""
    if not exe.is_file():
        return ["Its program is missing"]
    stores = {_STORES[f.name.lower()] for f in _files(folder) if f.name.lower() in _STORES}
    return [f"Uses {store}: it may not start offline" for store in sorted(stores)]


def find_game(folder: Path) -> Optional[Dict[str, Any]]:
    """The game in ``folder``, or None if there is no program in it."""
    gog = _gog(folder)
    if gog:
        name, exe = gog["name"], folder / gog["exe"]
    else:
        programs = [
            f
            for f in _files(folder)
            if f.suffix.lower() == ".exe" and not _NOT_THE_GAME.match(f.stem)
        ]
        if not programs:
            return None
        exe = max(programs, key=lambda f: (len(f.relative_to(folder).parts) == 1, f.stat().st_size))
        name = folder.name
    return {
        "name": name,
        "folder": str(folder),
        "exe": str(exe),
        "problems": check(folder, exe),
    }


def add(path: Path) -> Dict[str, Any]:
    """Add the game in ``path``, or each game in the folders under it."""
    if not path.is_absolute() or not path.is_dir():
        raise ValueError(f"{path} is not a folder")
    if _gog(path) or _top_programs(path):
        found = [find_game(path)]  # the folder of one game
    else:
        found = [find_game(Path(e.path)) for e in os.scandir(path) if e.is_dir()]
    games = [g for g in found if g]
    if not games:
        raise ValueError(f"No game was found in {path}")
    kept = {g["folder"]: g for g in load()}
    for game in games:
        kept[game["folder"]] = game
    _save(sorted(kept.values(), key=lambda g: g["name"].lower()))
    return {"added": len(games), "games": listed()}


def _top_programs(folder: Path) -> bool:
    return any(
        f.suffix.lower() == ".exe" and not _NOT_THE_GAME.match(f.stem)
        for f in folder.iterdir()
        if f.is_file()
    )


def listed() -> List[Dict[str, Any]]:
    """The games kept. Each one's program is looked for again (a drive unplugged or a game
    removed shows); the stores it signs in to were found when it was added, as looking
    through every file of every game each time is slow on a USB drive."""
    games = load()
    for game in games:
        here = Path(game["exe"]).is_file()
        stores = [p for p in game.get("problems", []) if p.startswith("Uses ")]
        game["problems"] = stores if here else ["Its program is missing"]
    return games


def remove(folder: str) -> List[Dict[str, Any]]:
    _save([g for g in load() if g["folder"] != folder])
    return listed()


def play(folder: str) -> None:
    game = next((g for g in load() if g["folder"] == folder), None)
    if game is None:
        raise ValueError("That game is not in the list")
    exe = Path(game["exe"])
    if not exe.is_file():
        raise ValueError(f"{exe} is missing")
    try:
        subprocess.Popen([str(exe)], cwd=str(exe.parent), start_new_session=True)
    except OSError as error:
        if getattr(error, "winerror", 0) != 740:
            raise
        os.startfile(str(exe))  # type: ignore[attr-defined]  # it asks to run as administrator
