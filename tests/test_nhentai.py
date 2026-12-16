"""nhentai: a gallery is one chapter of pages; galleries showing children are refused."""

from contextlib import contextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from lncrawl.exceptions import LNException
from lncrawl.services.jobs import service as jobs_service
from sources.multi.nhentai import IMAGES, REFUSED, NHentaiCrawler

GALLERY = {
    "id": 704179,
    "title": {"english": "[Circle] A Story [English]", "japanese": "話", "pretty": "A Story"},
    "cover": {"path": "galleries/4388765/cover.webp"},
    "tags": [
        {"type": "category", "name": "doujinshi", "slug": "doujinshi"},
        {"type": "artist", "name": "shomu", "slug": "shomu"},
        {"type": "tag", "name": "big breasts", "slug": "big-breasts"},
    ],
    "pages": [
        {"number": 2, "path": "galleries/4388765/2.webp"},
        {"number": 1, "path": "galleries/4388765/1.jpg"},
    ],
}


def crawler(answer: dict) -> SimpleNamespace:
    return SimpleNamespace(
        novel_url="https://nhentai.net/g/704179/",
        get_json=lambda url: answer,
        chapters=[],
        volumes=[],
    )


class NHentaiTests(unittest.TestCase):
    def test_a_gallery_is_one_chapter_tagged_adult(self) -> None:
        found = crawler(GALLERY)
        NHentaiCrawler.read_novel_info(found)
        self.assertEqual(found.novel_title, "A Story")
        self.assertEqual(found.novel_alt_titles, ["[Circle] A Story [English]", "話"])
        self.assertEqual(found.novel_author, "shomu")
        self.assertEqual(found.novel_tags, ["Adult", "Doujinshi", "Big Breasts"])
        self.assertEqual(len(found.chapters), 1)
        body = NHentaiCrawler.download_chapter_body(found, found.chapters[0])
        self.assertEqual(
            body,
            f'<p><img src="{IMAGES}/galleries/4388765/1.jpg"></p>'
            f'<p><img src="{IMAGES}/galleries/4388765/2.webp"></p>',
        )

    def test_a_gallery_showing_children_is_refused(self) -> None:
        for name in REFUSED:
            tags = GALLERY["tags"] + [{"type": "tag", "name": name, "slug": name}]
            with self.assertRaises(LNException):
                NHentaiCrawler.read_novel_info(crawler({**GALLERY, "tags": tags}))

    def test_search_leaves_them_out(self) -> None:
        asked = []

        def get_json(url: str) -> dict:
            asked.append(url)
            return {
                "result": [
                    {"id": 1, "english_title": "Kept", "tag_ids": [2937]},
                    {"id": 2, "english_title": "Refused", "tag_ids": [REFUSED["lolicon"]]},
                ]
            }

        crawler = SimpleNamespace(get_json=get_json)
        crawler._search = lambda q, page=1, sort="date": NHentaiCrawler._search(
            crawler, q, page, sort
        )
        found = NHentaiCrawler.search_novel(crawler, "story")
        self.assertEqual([r["title"] for r in found], ["Kept"])
        self.assertIn("-tag%3Alolicon", asked[0])

    def test_an_artists_link_lists_every_gallery_on_every_page(self) -> None:
        asked = []

        def get_json(url: str) -> dict:
            asked.append(url)
            page = int(url.rsplit("page=", 1)[1])
            return {"num_pages": 2, "result": [{"id": page * 10}, {"id": page * 10 + 1}]}

        url = "https://nhentai.net/artist/some-one/"
        self.assertTrue(NHentaiCrawler.is_list(url))
        self.assertFalse(NHentaiCrawler.is_list("https://nhentai.net/g/1/"))
        found = SimpleNamespace(get_json=get_json)
        found._search = lambda q, page=1, sort="date": NHentaiCrawler._search(found, q, page, sort)
        listed = NHentaiCrawler.list_of(found, url)
        self.assertEqual(
            listed, [f"https://nhentai.net/g/{n}/" for n in (21, 20, 11, 10)]
        )  # oldest first
        self.assertIn("artist%3A%22some%20one%22", asked[0])
        self.assertIn("-tag%3Alolicon", asked[0])


class BulkListTests(unittest.TestCase):
    """A pasted link that lists titles is downloaded as the titles it lists."""

    def test_the_list_is_replaced_by_its_titles(self) -> None:
        class Lister:
            @classmethod
            def is_list(cls, url: str) -> bool:
                return "/artist/" in url

            def list_of(self, url: str) -> list:
                return ["https://x.example/g/1/", "https://x.example/g/2/"]

        @contextmanager
        def prepare_crawler(user_id: str, url: str):
            yield Lister()

        fake = SimpleNamespace(
            sources=SimpleNamespace(
                get_domain=lambda url: "x.example", get_crawler=lambda d: Lister
            ),
            crawler=SimpleNamespace(prepare_crawler=prepare_crawler),
        )
        with patch.object(jobs_service, "ctx", fake):
            listed = jobs_service.JobService._listed(
                None,  # type: ignore[arg-type]
                SimpleNamespace(id="u"),  # type: ignore[arg-type]
                ["https://x.example/g/9/", "https://x.example/artist/a/"],
            )
        self.assertEqual(
            listed, ["https://x.example/g/9/", "https://x.example/g/1/", "https://x.example/g/2/"]
        )


if __name__ == "__main__":
    unittest.main()
