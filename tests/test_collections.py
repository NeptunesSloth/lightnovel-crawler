"""The Reader's Collections row: a series kept as separate titles is one card."""

import json
import shutil
import subprocess
import unittest

from lncrawl.server.reader import _READER_HTML


def _functions() -> str:
    # the two functions, as the browser gets them, run on their own in node
    start = _READER_HTML.index("  function seriesName(")
    end = _READER_HTML.index("  function collectionItem(")
    return _READER_HTML[start:end]


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class CollectionTests(unittest.TestCase):
    def groups(self, titles: list, shelves: list = [], membership: dict = {}) -> list:
        script = (
            "var lib = { membership: %s };\n"
            "function orderedShelves() { return %s; }\n%s\n"
            "var all = %s.map(function (t, i) { return { id: 'n' + i, title: t }; });\n"
            "console.log(JSON.stringify(collections(all).map(function (g) {"
            " return [g.name, g.items.map(function (n) { return n.title; })]; })));"
        ) % (json.dumps(membership), json.dumps(shelves), _functions(), json.dumps(titles))
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        return json.loads(out.stdout)

    def test_series_are_grouped_by_name(self) -> None:
        got = dict(
            (name, sorted(items))
            for name, items in self.groups(
                [
                    "Star Wars: A New Hope (1977)",
                    "Star Wars: The Clone Wars",
                    "Ben 10",
                    "Ben 10: Alien Force",
                    "Ben 10 - Omniverse",
                    "Toy Story",
                    "Toy Story 2",
                    "Toy Story 3",
                    "Re:Zero",
                    "Solo Leveling",
                ]
            )
        )
        self.assertEqual(
            got,
            {
                "Star Wars": ["Star Wars: A New Hope (1977)", "Star Wars: The Clone Wars"],
                "Ben 10": ["Ben 10", "Ben 10 - Omniverse", "Ben 10: Alien Force"],
                "Toy Story": ["Toy Story", "Toy Story 2", "Toy Story 3"],
            },
        )

    def test_shelves_come_first(self) -> None:
        got = self.groups(
            ["A", "B"], shelves=[{"id": "s", "name": "Favourites"}], membership={"s": ["n1"]}
        )
        self.assertEqual(got, [["Favourites", ["B"]]])


if __name__ == "__main__":
    unittest.main()
