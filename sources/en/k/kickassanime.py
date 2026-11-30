# -*- coding: utf-8 -*-
"""Crawler for KickAssAnime (https://kaa.lt/) — anime. An episode's stream is
saved to the library as one video file, with its English subtitles beside it;
the chapter is its player."""

import html
import json
import logging
import re
from typing import Any

from lncrawl.core import Chapter, LegacyCrawler, Volume

logger = logging.getLogger(__name__)

PLAYER = "https://krussdomi.com"
LANGUAGE = "ja-JP"  # the original sound; subtitles come with it
_RE_PROPS = re.compile(r'<astro-island[^>]*\sprops="([^"]*)"')
_STATUS = {"finished_airing": "Completed", "currently_airing": "Ongoing"}


def _plain(value: Any) -> Any:
    """The player page writes each value as [kind, value]; this is the value."""
    if isinstance(value, list) and len(value) == 2 and isinstance(value[0], int):
        return _plain(value[1])
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    return value


class KickAssAnimeCrawler(LegacyCrawler):
    has_video = True
    can_search = True
    can_browse = True
    browse_label = "all-time popular"
    base_url = ["https://kaa.lt/", "https://kaa.to/"]

    def initialize(self) -> None:
        # an episode is some five hundred pieces: one at a time is plenty
        self.init_executor(workers=1)

    def _home(self) -> str:
        return "https://kaa.lt"  # where the other address sends every request

    def search_novel(self, query):
        found = self.post_json(f"{self._home()}/api/search", json={"query": query})
        results = []
        for show in found if isinstance(found, list) else []:
            if not show.get("slug"):
                continue
            facts = [str(show.get("year") or ""), str(show.get("type") or "").upper()]
            results.append(
                {
                    "title": show.get("title_en") or show.get("title") or show["slug"],
                    "url": f"{self._home()}/{show['slug']}",
                    "info": " · ".join(fact for fact in facts if fact) or "Anime",
                    "cover": (
                        f"{self._home()}/image/poster/{show['poster']['hq']}.webp"
                        if (show.get("poster") or {}).get("hq")
                        else ""
                    ),
                }
            )
        return results

    def browse(self, page: int = 1):
        home = self._home()
        data = self.get_json(f"{home}/api/show/popular?page={max(1, int(page))}")
        if page > int(data.get("page_count") or 1):
            return []
        found = []
        for show in data.get("result") or []:
            if not show.get("slug"):
                continue
            poster = (show.get("poster") or {}).get("hq")
            facts = [str(show.get("year") or ""), str(show.get("type") or "").upper()]
            found.append(
                {
                    "title": show.get("title_en") or show.get("title") or show["slug"],
                    "url": f"{home}/{show['slug']}",
                    "info": " · ".join(fact for fact in facts if fact) or "Anime",
                    "cover": f"{home}/image/poster/{poster}.webp" if poster else "",
                }
            )
        return found

    def read_novel_info(self):
        match = re.search(r"//[^/]+/([a-z0-9-]+)", self.novel_url)
        if not match:
            raise LookupError("Could not find the series in the link")
        slug = match.group(1)
        home = self._home()
        show = self.get_json(f"{home}/api/show/{slug}")

        self.novel_title = show.get("title_en") or show.get("title") or slug
        logger.info("Anime title: %s", self.novel_title)
        poster = (show.get("poster") or {}).get("hq")
        if poster:
            self.novel_cover = f"{home}/image/poster/{poster}.webp"
        self.novel_synopsis = show.get("synopsis") or ""
        kind = ["Movie"] if str(show.get("type") or "").lower() == "movie" else []
        self.novel_tags = list(dict.fromkeys(["Anime"] + kind + list(show.get("genres") or [])))
        self.novel_status = _STATUS.get(str(show.get("status") or ""))
        if show.get("title") and show.get("title") != self.novel_title:
            self.novel_alt_titles = [show["title"]]

        locales = show.get("locales") or []
        language = LANGUAGE if LANGUAGE in locales or not locales else locales[0]
        first = self.get_json(f"{home}/api/show/{slug}/episodes?ep=1&lang={language}")
        listed = list(first.get("result") or [])
        for page in (first.get("pages") or [])[1:]:
            more = self.get_json(
                f"{home}/api/show/{slug}/episodes?ep={page.get('from')}&lang={language}"
            )
            listed.extend(more.get("result") or [])
        seen = set()
        for episode in listed:
            number = str(episode.get("episode_string") or episode.get("episode_number") or "")
            if not number or not episode.get("slug") or number in seen:
                continue
            seen.add(number)
            chap_id = 1 + len(self.chapters)
            vol_id = 1 + (chap_id - 1) // 100
            if len(self.volumes) < vol_id:
                self.volumes.append(Volume(id=vol_id))
            title = f"Episode {number}"
            if episode.get("title"):
                title += f": {episode['title']}"
            self.chapters.append(
                Chapter(
                    id=chap_id,
                    volume=vol_id,
                    title=title,
                    url=f"{home}/{slug}/ep-{number}-{episode['slug']}",
                )
            )

    def download_chapter_body(self, chapter):
        match = re.search(r"//[^/]+/([a-z0-9-]+)/(ep-[^/?#]+)", str(chapter["url"]))
        if not match:
            return "<p>Episode</p>"
        home = self._home()
        episode = self.get_json(f"{home}/api/show/{match.group(1)}/episode/{match.group(2)}")
        # the stream this app can join; the site's other player is a different kind
        server = next(
            (s for s in episode.get("servers") or [] if "source=vidstream" in str(s.get("src"))),
            None,
        )
        if not server:
            return "<p>Episode</p>"
        page = self.get_response(server["src"], headers={"Referer": f"{home}/"}).text
        props = _RE_PROPS.search(page)
        if not props:
            return "<p>Episode</p>"
        player = _plain(json.loads(html.unescape(props.group(1))))
        manifest = str(player.get("manifest") or "")
        if manifest.startswith("//"):
            manifest = "https:" + manifest
        if not manifest:
            return "<p>Episode</p>"
        english = [
            {"language": "en", "label": "English", "url": track.get("src")}
            for track in player.get("subtitles") or []
            if isinstance(track, dict) and track.get("language") == "en" and track.get("src")
        ][:1]
        # the engine saves this into the library (see services/hls.py)
        chapter["video"] = {
            "kind": "hls",
            "url": manifest,
            "headers": {"Referer": f"{PLAYER}/"},
            # the pieces' host answers only the player's own site
            "piece_headers": {"Origin": PLAYER},
            "height": 720,
            "language": "jpn",
            "subtitles": english,
        }
        return "<p>Episode</p>"
