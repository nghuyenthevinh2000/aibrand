"""Offline unit tests for consolidated loop.viral_analyzer.collect package."""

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

    def test_object_methods_and_invalid_dispatch(self) -> None:
        modules = [
            (facebook.channel, {"glasser", "html", "cdp"}),
            (facebook.reels, {"glasser", "cdp", "html"}),
            (facebook.comments, {"glasser"}),
            (facebook.keyword_search, {"glasser"}),
            (youtube.channel, {"glasser", "html"}),
            (youtube.video, {"glasser", "html"}),
            (youtube.keyword_search, {"glasser"}),
            (tiktok.channel, {"glasser", "html"}),
            (tiktok.video, {"glasser", "html"}),
            (tiktok.keyword_search, {"glasser"}),
            (instagram.channel, {"glasser", "html"}),
            (instagram.reels, {"glasser"}),
            (instagram.keyword_search, {"glasser"}),
        ]
        for mod, expected in modules:
            self.assertEqual(set(mod.METHODS.keys()), expected)
            with self.assertRaises(ValueError):
                mod.fetch("https://example.com", method="bogus")

        self.assertEqual(set(facebook.interactions.METHODS.keys()), {"cdp"})
        with self.assertRaises(ValueError):
            facebook.interactions.act("follow_page", method="bogus")
        with self.assertRaises(ValueError):
            facebook.interactions.act("unknown_action", method="cdp")

    def test_offline_parsers(self) -> None:
        raw = 'for (;;);{"video_id": "123456", "url": "https://www.facebook.com/reel/123456", "play_count": 5000, "caption": "Hello #ai"}'
        reels = facebook.reels.extract_reels_from_graphql(raw)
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
        self.assertTrue(hasattr(collect.video, "register_video"))
        self.assertTrue(hasattr(collect.video, "purge_expired_videos"))
        self.assertIs(video_research.collect.register_video, collect.video.register_video)
        self.assertIs(video_research.collect.purge_expired_videos, collect.video.purge_expired_videos)
        self.assertIs(video_research.collect._download_reel_video, collect.video._download_reel_video)
        self.assertTrue(hasattr(content_48h_research.collect, "fetch_target_reels"))
        self.assertTrue(hasattr(channel_research.collect, "fetch_channel_videos"))
        self.assertIs(inflow_research.collect.CDPClient, cdp.CDPClient)
        self.assertIs(inflow_research.collect.collect_channel_inflow, facebook.reels.fetch_inflow_via_cdp)
        self.assertIs(inflow_research.collect.enrich_candidates_via_cdp, facebook.reels.enrich_reels_via_cdp)
        self.assertIs(inflow_research.interactions.follow_pages, facebook.interactions.follow_pages_via_cdp)
        self.assertIs(outlier_research.collect.normalize_comments, facebook.comments.normalize_comments)
        self.assertTrue(callable(celebrity_research.collect.build_platform_requests))


if __name__ == "__main__":
    unittest.main()
