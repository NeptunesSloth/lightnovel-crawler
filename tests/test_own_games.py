"""Games on this computer: the program found, the stores that need signal flagged."""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from lncrawl.services import own_games


def _file(path: Path, size: int = 10) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


class GamesTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "library").mkdir()
        fake = SimpleNamespace(
            config=SimpleNamespace(app=SimpleNamespace(app_dir=self.root / "library"))
        )
        patcher = patch.object(own_games, "ctx", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        games = self.root / "Games"
        # a GOG game names itself and its program
        _file(games / "gog-folder" / "bin" / "hero.exe")
        _file(games / "gog-folder" / "unins000.exe", 999)
        (games / "gog-folder" / "goggame-1.info").write_text(
            json.dumps(
                {
                    "name": "Hero Quest",
                    "playTasks": [
                        {"path": "docs/manual.pdf"},
                        {"isPrimary": True, "path": "bin\\hero.exe".replace("\\", "/")},
                    ],
                }
            )
        )
        # any other: the biggest program that is not an installer or a helper
        _file(games / "Cave" / "Cave.exe", 500)
        _file(games / "Cave" / "UnityCrashHandler64.exe", 9000)
        _file(games / "Cave" / "vc_redist.x64.exe", 9000)
        # one that signs in to Steam
        _file(games / "Racer" / "Racer.exe", 100)
        _file(games / "Racer" / "bin" / "steam_api64.dll")
        (games / "Notes").mkdir()  # no program: not a game
        self.games = games

    def test_a_folder_of_games(self) -> None:
        added = own_games.add(self.games)
        self.assertEqual(added["added"], 3)
        found = {g["name"]: g for g in added["games"]}
        self.assertEqual(sorted(found), ["Cave", "Hero Quest", "Racer"])
        self.assertEqual(Path(found["Hero Quest"]["exe"]).name, "hero.exe")
        self.assertEqual(Path(found["Cave"]["exe"]).name, "Cave.exe")
        self.assertEqual(found["Cave"]["problems"], [])
        self.assertEqual(found["Racer"]["problems"], ["Uses Steam: it may not start offline"])
        # kept in the library's folder, and adding again lists each once
        self.assertTrue((self.root / "library" / own_games.LIST).is_file())
        self.assertEqual(len(own_games.add(self.games / "Cave")["games"]), 3)

    def test_a_game_gone_shows_and_can_be_removed(self) -> None:
        own_games.add(self.games)
        (self.games / "Cave" / "Cave.exe").unlink()
        cave = next(g for g in own_games.listed() if g["name"] == "Cave")
        self.assertEqual(cave["problems"], ["Its program is missing"])
        with self.assertRaises(ValueError):
            own_games.play(cave["folder"])
        left = own_games.remove(cave["folder"])
        self.assertEqual([g["name"] for g in left], ["Hero Quest", "Racer"])

    def test_no_game(self) -> None:
        with self.assertRaises(ValueError):
            own_games.add(self.games / "Notes")


if __name__ == "__main__":
    unittest.main()
