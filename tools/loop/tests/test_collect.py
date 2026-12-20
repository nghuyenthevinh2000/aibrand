"""Offline unit tests for consolidated loop.viral_analyzer.collect package."""

import ast
from pathlib import Path
import unittest

from loop.viral_analyzer import collect
from loop.viral_analyzer.collect import cdp, facebook, instagram, tiktok, youtube


class CollectPackageTests(unittest.TestCase):
    def test_platform_registry_exports(self) -> None:
        self.assertIs(collect.get_platform("facebook"), facebook)
        self.assertIs(collect.get_platform("youtube"), youtube)
        self.assertIs(collect.get_platform("tiktok"), tiktok)
        self.assertIs(collect.get_platform("instagram"), instagram)
        self.assertIsNone(collect.get_platform("unknown"))
        self.assertTrue(hasattr(cdp, "CDPClient"))
        self.assertTrue(hasattr(cdp, "ensure_browser"))
        self.assertTrue(hasattr(cdp, "detect_auth_or_challenge"))

    def test_uniform_platform_layout_and_spec_hooks(self) -> None:
        for plat_mod in (facebook, youtube, tiktok, instagram):
            for sub in ("channel", "content", "keyword_search"):
                self.assertTrue(hasattr(plat_mod, sub), f"{plat_mod.__name__} missing {sub}")
                self.assertFalse(hasattr(getattr(plat_mod, sub), "METHODS"))
                self.assertFalse(hasattr(getattr(plat_mod, sub), "fetch"))
            spec = plat_mod.PLATFORM_SPEC
            self.assertIsNotNone(spec.profile_meta_query_fn)
            self.assertIsNotNone(spec.extract_profile_meta_fn)
            self.assertIsNotNone(spec.extract_transcript_fn)
            self.assertIsNotNone(spec.normalize_profile_fn)
            self.assertIsNotNone(spec.normalize_search_fn)

        self.assertTrue(hasattr(facebook, "cdp_reels"))
        self.assertFalse(hasattr(facebook.interactions, "METHODS"))
        self.assertFalse(hasattr(facebook.interactions, "act"))

    def test_no_upward_research_imports(self) -> None:
        collect_dir = Path(collect.__file__).resolve().parent
        violations = []
        for py_file in sorted(collect_dir.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module and "_research" in node.module:
                    violations.append(f"{py_file.relative_to(collect_dir)}:{node.lineno} from {node.module}")
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if "_research" in alias.name:
                            violations.append(f"{py_file.relative_to(collect_dir)}:{node.lineno} import {alias.name}")
        self.assertEqual(violations, [], f"Upward research imports found in collect/: {violations}")

    def test_offline_parsers(self) -> None:
        raw = 'for (;;);{"video_id": "123456", "url": "https://www.facebook.com/reel/123456", "play_count": 5000, "caption": "Hello #ai"}'
        reels = facebook.cdp_reels.extract_reels_from_graphql(raw)
        self.assertEqual(len(reels), 1)
        self.assertEqual(reels[0]["video_id"], "123456")
        self.assertEqual(reels[0]["views"], 5000)
        self.assertEqual(reels[0]["hashtags"], ["ai"])

        ranked = facebook.comments.normalize_comments([
            {"author": "A", "text": "low", "likes": 1, "reply_count": 0},
            {"author": "B", "text": "hot", "likes": 5, "reply_count": 4},
            {"author": "b", "text": "hot", "likes": 5, "reply_count": 4},
        ])
        self.assertEqual(len(ranked), 2)
        self.assertEqual(ranked[0]["text"], "hot")
        self.assertEqual(ranked[0]["rank_score"], 13)

    def test_keyword_search_build_requests(self) -> None:
        geo = {"gl": "vn", "hl": "vi", "region": "VN"}
        win = {
            "youtube_upload_date": "this_week",
            "tiktok_date_posted": "this-week",
            "instagram_date_posted": "this_week",
            "serper_tbs": "qdr:w",
        }
        yt_reqs = youtube.keyword_search.build_requests("ai", geo_cfg=geo, window_cfg=win)
        tt_reqs = tiktok.keyword_search.build_requests("ai", geo_cfg=geo, window_cfg=win)
        ig_reqs = instagram.keyword_search.build_requests("ai", geo_cfg=geo, window_cfg=win)
        fb_reqs = facebook.keyword_search.build_requests("ai", geo_cfg=geo, window_cfg=win)
        self.assertEqual(yt_reqs[0][1], "/v1/youtube/search")
        self.assertEqual(tt_reqs[0][1], "/v1/tiktok/search/keyword")
        self.assertEqual(ig_reqs[0][1], "/v2/instagram/reels/search")
        self.assertEqual(fb_reqs[0][0], "serper")
        self.assertEqual(len(facebook.keyword_search.build_requests("ai")), 4)

    def test_backward_compatible_facades(self) -> None:
        from loop.viral_analyzer import (
            celebrity_research,
            channel_research,
            content_48h_research,
            inflow_research,
            outlier_research,
            video_research,
        )
        from loop.viral_analyzer.collect import enrichment, normalize, platforms

        self.assertIs(enrichment, collect.enrichment)
        self.assertIs(normalize, collect.normalize)
        self.assertIs(platforms, collect.platforms)
        self.assertTrue(hasattr(collect.urls, "resolve_short_url"))
        self.assertIs(facebook.PLATFORM_SPEC, platforms.get_platform("facebook"))
        self.assertIs(youtube.PLATFORM_SPEC, platforms.get_platform("youtube"))
        self.assertIs(tiktok.PLATFORM_SPEC, platforms.get_platform("tiktok"))
        self.assertIs(instagram.PLATFORM_SPEC, platforms.get_platform("instagram"))
        self.assertTrue(hasattr(collect, "fetch_target_reels"))
        self.assertTrue(hasattr(collect, "read_cached_reels"))
        self.assertTrue(hasattr(collect, "write_cached_reels"))
        self.assertTrue(hasattr(collect.media, "register_video"))
        self.assertTrue(hasattr(collect.media, "purge_expired_videos"))
        self.assertIs(video_research.collect.register_video, collect.media.register_video)
        self.assertIs(video_research.collect.purge_expired_videos, collect.media.purge_expired_videos)
        self.assertIs(video_research.collect._download_reel_video, collect.media._download_reel_video)
        self.assertTrue(hasattr(content_48h_research.collect, "fetch_target_reels"))
        self.assertTrue(hasattr(channel_research.collect, "fetch_channel_videos"))
        self.assertIs(inflow_research.collect.CDPClient, cdp.CDPClient)
        self.assertIs(inflow_research.collect.collect_channel_inflow, facebook.cdp_reels.fetch_inflow_via_cdp)
        self.assertIs(inflow_research.collect.enrich_candidates_via_cdp, facebook.cdp_reels.enrich_reels_via_cdp)
        self.assertIs(inflow_research.interactions.follow_pages, facebook.interactions.follow_pages_via_cdp)
        self.assertIs(outlier_research.collect.normalize_comments, facebook.comments.normalize_comments)
        self.assertTrue(callable(celebrity_research.collect.build_platform_requests))


if __name__ == "__main__":
    unittest.main()
