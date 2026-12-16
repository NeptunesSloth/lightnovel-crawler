"""QA repro: Collections grouping edge cases (seriesName/collections in reader.py).

PYTHONPATH=. uv run python qa-bug-hunt/repros/ui/ui__test_collections_grouping.py -v
"""

import json
import subprocess
import unittest

from lncrawl.server.reader import _READER_HTML


def groups(titles: list) -> dict:
    start = _READER_HTML.index("  function seriesName(")
    end = _READER_HTML.index("  function collectionItem(")
    script = (
        "var lib = { membership: {} }; function orderedShelves() { return []; }\n"
        + _READER_HTML[start:end]
        + "\nvar all = %s.map(function (t, i) { return { id: 'n' + i, title: t }; });\n"
        "var o = {}; collections(all).forEach(function (g) { o[g.name] = g.items.map(function (n) { return n.title; }); });\n"
        "console.log(JSON.stringify(o));"
    ) % json.dumps(titles)
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


class Grouping(unittest.TestCase):
    def test_two_copies_of_one_title_are_not_a_collection(self) -> None:
        # the same story from two sources is a duplicate (Merge), not a series
        self.assertEqual(groups(["Solo Leveling", "Solo Leveling", "Omniscient Reader"]), {})

    def test_sequels_without_the_first_film_are_grouped(self) -> None:
        self.assertEqual(
            groups(["Toy Story 2", "Toy Story 3"]), {"Toy Story": ["Toy Story 2", "Toy Story 3"]}
        )

    def test_part_ii_joins_its_first_film(self) -> None:
        got = groups(["The Godfather", "The Godfather Part II"])
        self.assertEqual(got, {"The Godfather": ["The Godfather", "The Godfather Part II"]})

    def test_unrelated_re_titles_are_not_one_series(self) -> None:
        self.assertEqual(groups(["Re: Monster", "Re: Zero kara Hajimeru Isekai Seikatsu"]), {})


if __name__ == "__main__":
    unittest.main()
