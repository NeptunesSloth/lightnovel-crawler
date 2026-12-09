"""nhentai: a gallery is one chapter of pages; galleries showing children are refused."""

from types import SimpleNamespace
import unittest

from lncrawl.exceptions import LNException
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

        found = NHentaiCrawler.search_novel(SimpleNamespace(get_json=get_json), "story")
        self.assertEqual([r["title"] for r in found], ["Kept"])
        self.assertIn("-tag%3Alolicon", asked[0])


if __name__ == "__main__":
    unittest.main()
