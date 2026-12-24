"""A site that sorts its series by kind can be listed one kind at a time (Weeb Central)."""

import importlib.util
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Iterator
import unittest
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup

from lncrawl.services import browse
from lncrawl.services.scheduler.handlers import export_source
from lncrawl.services.scheduler.handlers.export_source import ExportSourceHandler

SOURCE = Path(__file__).resolve().parents[1] / "sources" / "en" / "w" / "weebcentral.py"
spec = importlib.util.spec_from_file_location("weebcentral_source", SOURCE)
assert spec is not None and spec.loader is not None
weebcentral = importlib.util.module_from_spec(spec)
spec.loader.exec_module(weebcentral)

SERIES = "https://weebcentral.com/series/01J76XYCT4JVR13RN6NJ7VCTR2/Overgeared"
PAGE = f'<a href="{SERIES}"><img alt="Overgeared cover" src="c.webp"></a>'


class OnlyKindTests(unittest.TestCase):
    def setUp(self) -> None:
        self.asked: list = []
        self.crawler = weebcentral.WeebCentralCrawler.__new__(weebcentral.WeebCentralCrawler)
        self.crawler.home_url = "https://weebcentral.com/"

        def get_soup(url: str) -> BeautifulSoup:
            self.asked.append(url)
            return BeautifulSoup(PAGE if len(self.asked) == 1 else "", "html.parser")

        self.crawler.get_soup = get_soup

    def test_every_kind_unless_one_is_asked_for(self) -> None:
        self.assertEqual([item["title"] for item in self.crawler.browse(1)], ["Overgeared"])
        self.assertNotIn("included_type", self.asked[0])

    def test_the_lists_ask_the_site_for_the_kind(self) -> None:
        self.crawler.only_kind = "Manhwa"
        self.crawler.browse(2)
        self.assertIn("offset=32", self.asked[0])
        self.assertTrue(self.asked[0].endswith("&included_type=Manhwa"))
        self.asked.clear()
        self.assertEqual(list(self.crawler.popular()), [SERIES])
        self.assertTrue(all(url.endswith("&included_type=Manhwa") for url in self.asked))

    def test_a_kind_is_named_as_the_site_names_it_or_refused(self) -> None:
        self.assertEqual(browse.kind_of(self.crawler, "manhua"), "Manhua")
        self.assertEqual(browse.kind_of(self.crawler, ""), "")
        for crawler, kind in ((self.crawler, "novel"), (SimpleNamespace(), "Manga")):
            with self.assertRaises(ValueError):
                browse.kind_of(crawler, kind)
        self.crawler.only_kind = "x&adult=True"  # nothing but a kind goes into the address
        self.crawler.browse(1)
        self.assertNotIn("x&adult", self.asked[0])

    def test_a_refusal_is_waited_out_and_a_cut_off_list_is_not_the_whole_site(self) -> None:
        handler = ExportSourceHandler.__new__(ExportSourceHandler)
        extra = {"only_kind": "Manhwa", "until_done": True}
        handler.job = SimpleNamespace(extra=extra)
        handler.signal = Event()
        handler._set_extra = extra.update
        handler._wait = Mock()
        site = Mock()

        def cut_off() -> Iterator[str]:
            yield SERIES
            raise ConnectionError("503")

        site.popular.side_effect = [ConnectionError("503"), cut_off()]
        novels = SimpleNamespace(urls_of=lambda domain: [])
        fake = SimpleNamespace(novels=novels, logger=Mock())
        with (
            patch.object(export_source, "ctx", fake),
            patch.object(export_source, "_note_places") as noted,
        ):
            found = handler._discover(site, "weebcentral.com", 60, False, False)
        self.assertEqual(found, ([SERIES], True))  # True: there may be more
        handler._wait.assert_called_once()
        noted.assert_not_called()  # first of its manhwa is not first of the site


if __name__ == "__main__":
    unittest.main()
