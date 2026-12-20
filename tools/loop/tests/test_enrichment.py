"""Offline unit tests for loop.viral_analyzer.collect.enrichment."""

from __future__ import annotations

import ast
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import loop.viral_analyzer as viral_analyzer
from loop.viral_analyzer.collect import enrichment

ENRICH_PATH = Path(__file__).resolve().parents[1] / "viral_analyzer" / "collect" / "enrichment.py"


class TestEnrichment(unittest.TestCase):
    def test_zero_forbidden_imports(self) -> None:
        forbidden = {"backend", "tools", "psycopg"}
        tree = ast.parse(ENRICH_PATH.read_text(encoding="utf-8"))
        violations: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in forbidden:
                        violations.append(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in forbidden:
                    violations.append(node.module)
        self.assertEqual(violations, [])

    def test_lazy_exports(self) -> None:
        self.assertIs(viral_analyzer.enrich_creators, enrichment.enrich_creators)
        self.assertIs(viral_analyzer.enrich_items, enrichment.enrich_items)

    def test_pure_extractors(self) -> None:
        yt_html = '{"metadataParts":[{"text":{"content":"1.25M subscribers"}}]}'
        self.assertEqual(enrichment.parse_followers_from_html("youtube", yt_html), 1_250_000)
        yt_a11y = '{"accessibilityLabel":"246 thousand subscribers, 860 videos"}'
        self.assertEqual(enrichment.parse_followers_from_html("youtube", yt_a11y), 246_000)
        yt_mil = '{"accessibilityLabel":"1.25 million subscribers"}'
        self.assertEqual(enrichment.parse_followers_from_html("youtube", yt_mil), 1_250_000)

        fb_html = '<span>45.2K người theo dõi</span>'
        self.assertEqual(enrichment.parse_followers_from_html("facebook", fb_html), 45_200)

        tt_html = '{"followerCount": 98765}'
        self.assertEqual(enrichment.parse_followers_from_html("tiktok", tt_html), 98_765)

        eng_blob = '{"unified_reactors":{"count":320},"total_comment_count":41,"share_count_reduced":"1.5K"}'
        self.assertEqual(
            enrichment.parse_engagement_from_html("facebook", eng_blob),
            {"likes": 320, "comments": 41, "shares": 1500},
        )
        fb_og = '<meta property="og:title" content="36K l&#x1b0;&#x1ee3;t xem &#xb7; 166 c&#x1ea3;m x&#xfa;c | Clip" />'
        self.assertEqual(
            enrichment.parse_engagement_from_html("facebook", fb_og),
            {"views": 36_000, "likes": 166},
        )
        yt_watch = '"viewCount":"12252210","publishDate":"2025-11-30T05:25:06-08:00","label":"like this video along with 302,780 other people"'
        self.assertEqual(
            enrichment.parse_engagement_from_html("youtube", yt_watch),
            {"views": 12_252_210, "likes": 302_780, "published_at": "2025-11-30T05:25:06-08:00"},
        )
        tt_vid = '{"playCount":218,"diggCount":2,"commentCount":1,"shareCount":4}'
        self.assertEqual(
            enrichment.parse_engagement_from_html("tiktok", tt_vid),
            {"views": 218, "likes": 2, "comments": 1, "shares": 4},
        )

        self.assertEqual(
            enrichment.build_profile_reels_tab_url("facebook", "https://www.facebook.com/profile.php?id=123"),
            "https://www.facebook.com/profile.php?id=123&sk=reels_tab",
        )
        foll, vmap = enrichment.parse_profile_reels_from_dom(
            "facebook",
            "Creator\n88K followers",
            [{"href": "/reel/111222333/", "text": "2.4M"}],
        )
        self.assertEqual(foll, 88_000)
        self.assertEqual(vmap, {"111222333": 2_400_000})

        fb_meta = enrichment.extract_profile_meta("facebook", {"output": {"name": "Page", "followerCount": 12000}, "provider": "x"})
        self.assertEqual(fb_meta["followers"], 12000)
        yt_meta = enrichment.extract_profile_meta("youtube", {"subscriberCountText": "500K"})
        self.assertEqual(yt_meta["followers"], 500_000)

    def test_single_purpose_stages_and_pluggable_cdp_fetcher(self) -> None:
        creators = [{"url": "https://www.facebook.com/pageA", "platform": "facebook", "followers": 0}]
        rem = enrichment.stage_html_followers(
            creators,
            html_fetcher=lambda _u, _p: "<div>12.5K followers</div>",
            write_cache=False,
        )
        self.assertEqual(rem, [])
        self.assertEqual(creators[0]["followers"], 12_500)

        items = [{"url": "https://www.facebook.com/reel/1", "platform": "facebook", "likes": 0}]
        updated = enrichment.stage_html_engagement(
            items,
            html_fetcher=lambda _it: '{"likers":{"count":88},"comment_count":{"total_count":9}}',
        )
        self.assertEqual(updated, 1)
        self.assertEqual(items[0]["likes"], 88)
        self.assertEqual(items[0]["comments"], 9)

        with tempfile.TemporaryDirectory() as tmp:
            dom_items = [{"video_id": "555", "author_url": "https://www.facebook.com/999", "views": 0}]
            resolved = enrichment.stage_dom_profile_reels(
                dom_items,
                dom_fetcher=lambda _a, _t, _v: ("99K followers", [{"href": "/reel/555/", "text": "1.2M"}]),
                cache_dir=Path(tmp),
            )
            self.assertEqual(resolved["https://www.facebook.com/profile.php?id=999"], 99_000)
            self.assertEqual(dom_items[0]["author_followers"], 99_000)
            self.assertEqual(dom_items[0]["views"], 1_200_000)

    def test_multi_stage_enrich_creators_short_circuits(self) -> None:
        creators = [
            {"url": "https://www.youtube.com/@cached", "platform": "youtube", "followers": 0},
            {"url": "https://www.youtube.com/@htmlonly", "platform": "youtube", "followers": 0},
            {"url": "https://www.youtube.com/@glasseronly", "platform": "youtube", "followers": 0},
        ]
        html_calls: list[str] = []
        glasser_calls: list[str] = []

        def fake_html(url: str, _plat: str) -> str:
            html_calls.append(url)
            if "htmlonly" in url:
                return '"metadataParts":[{"text":{"content":"20K subscribers"}}]'
            return ""

        def fake_glasser(provider, endpoint, version, payload, cache_dir):
            del provider, endpoint, version, cache_dir
            glasser_calls.append(str(payload))
            return {"subscriberCountInt": 3333}, "glasser_api", None

        with mock.patch("loop.viral_analyzer.cache.read_cached_followers", return_value={"https://www.youtube.com/@cached": 1111}), \
             mock.patch("loop.viral_analyzer.cache.write_cached_followers"):
            res = enrichment.enrich_creators(
                creators,
                stages=("cache", "html", "glasser"),
                html_fetcher=fake_html,
                glasser_fn=fake_glasser,
            )

        self.assertEqual(res["https://www.youtube.com/@cached"], 1111)
        self.assertEqual(res["https://www.youtube.com/@htmlonly"], 20_000)
        self.assertEqual(res["https://www.youtube.com/@glasseronly"], 3333)
        self.assertNotIn("https://www.youtube.com/@cached", html_calls)
        self.assertEqual(len(glasser_calls), 1)

    def test_multi_stage_enrich_items_cost_gates(self) -> None:
        items = [
            {"video_id": "1", "url": "https://www.facebook.com/reel/1", "author_url": "https://www.facebook.com/small", "platform": "facebook", "views": 0, "likes": 800},
            {"video_id": "2", "url": "https://www.facebook.com/reel/2", "author_url": "https://www.facebook.com/big", "platform": "facebook", "views": 0, "likes": 900},
            {"video_id": "3", "url": "https://www.facebook.com/reel/3", "author_url": "https://www.facebook.com/lowlikes", "platform": "facebook", "views": 0, "likes": 100},
        ]
        profile_calls: list[str] = []
        metrics_calls: list[str] = []

        def fake_prof(url: str, platform: str = "facebook", **_kw):
            del platform
            profile_calls.append(url)
            return {"followers": 10_000 if "small" in url else 500_000}

        def fake_metrics(url: str, platform: str = "facebook", **_kw):
            del platform
            metrics_calls.append(url)
            return [{"video_id": "1", "url": "https://www.facebook.com/reel/1", "views": 250_000, "likes": 850, "comments": 42, "shares": 10, "creation_time": "", "audio_title": ""}]

        enrichment.enrich_items(
            items,
            stages=("glasser_profile", "glasser_metrics"),
            max_followers=50_000,
            min_likes_enrich=500,
            profile_meta_fn=fake_prof,
            item_metrics_fn=fake_metrics,
            write_cache=False,
        )
        # lowlikes skipped by min_likes_enrich; big skipped by max_followers in stage 3
        self.assertEqual(sorted(profile_calls), ["https://www.facebook.com/big", "https://www.facebook.com/small"])
        self.assertEqual(metrics_calls, ["https://www.facebook.com/small"])
        self.assertEqual(items[0]["views"], 250_000)
        self.assertEqual(items[0]["comments"], 42)
        self.assertEqual(items[1]["views"], 0)


if __name__ == "__main__":
    unittest.main()
