"""Minimal self-contained tests for channel_research and shared viral_analyzer core."""

from datetime import datetime, timedelta, timezone
import sys
from pathlib import Path
import unittest

TOOLS_DIR = str(Path(__file__).resolve().parents[2])
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

from loop.viral_analyzer.channel_research import (
    ChannelResearchConfig,
    analyze_channel_history,
)
from loop.viral_analyzer.collect import fetch_target_reels
from loop.viral_analyzer.config import ViralAnalyzerConfig, classify_pool


class ChannelResearchTests(unittest.TestCase):
    def test_shared_core_imports_and_classify_pool(self) -> None:
        cfg = ViralAnalyzerConfig()
        self.assertEqual(classify_pool(100, cfg), (1, "sandbox"))
        self.assertEqual(classify_pool(60000, cfg), (4, "surge"))
        self.assertTrue(callable(fetch_target_reels))

    def test_analyze_channel_history_blocks_turning_points_flops_and_monetization(self) -> None:
        now = datetime(2026, 12, 20, tzinfo=timezone.utc)
        target = {"platform": "youtube", "handle": "testai", "url": "https://youtube.com/@testai", "category": "ai"}

        def mk(idx: int, days_ago: int, title: str, views: int, desc: str = "") -> dict:
            return {
                "video_id": f"v{idx}",
                "url": f"https://youtube.com/watch?v=v{idx}",
                "title": title,
                "description": desc,
                "view_count": views,
                "creation_time": (now - timedelta(days=days_ago)).isoformat(),
            }

        raw_items = [
            # Block 1 (older, low median ~1000)
            mk(1, 200, "AI news update 1", 900),
            mk(2, 190, "AI news update 2", 1000),
            mk(3, 180, "AI news update 3", 1100),
            # Block 2 (newer, high median ~5000 -> jump turning point)
            mk(4, 90, "Review 5 AI tools in 2026", 4800, "Sponsored by Acme https://acme.example"),
            mk(5, 80, "Review 3 AI tools in 2026", 5000, "Join our newsletter https://test.substack.com"),
            mk(6, 70, "Review 7 AI tools in 2026", 12000),
            # Recent (<30d) flop should NOT pollute what_doesnt_work
            mk(7, 5, "AI news update 4", 200),
        ]

        transcripts = {
            "https://youtube.com/watch?v=v6": " ".join([f"w{i}" for i in range(120)]),
            "https://youtube.com/watch?v=v1": "short weak opening hook text",
        }

        cfg = ChannelResearchConfig(max_blocks=2, outlier_ratio=2.0)
        report = analyze_channel_history(target, raw_items, cfg=cfg, transcripts=transcripts, now=now)

        self.assertEqual(report["metadata"]["sample_size"], 7)
        self.assertEqual(len(report["time_blocks"]), 2)
        self.assertEqual(report["turning_points"][0]["direction"], "jump")
        self.assertTrue(any(o["video_id"] == "v6" for o in report["outliers"]))
        self.assertTrue(any(f["format"] == "Review / Demo" for f in report["formats_working"]))
        self.assertTrue(any(f["format"] == "AI News / Launch" for f in report["what_doesnt_work"]))
        # Recent 5d video v7 must not be chosen as the worst mature flop
        news_flop = next(f for f in report["what_doesnt_work"] if f["format"] == "AI News / Launch")
        self.assertNotEqual(news_flop["worst_url"], "https://youtube.com/watch?v=v7")
        self.assertIn("sponsor", report["monetization"]["methods_detected"])
        self.assertIn("newsletter", report["monetization"]["methods_detected"])
        self.assertTrue(report["hooks"]["strong"])
        self.assertEqual(len(report["hooks"]["strong"][0]["opening_hook"].split()), 90)
        self.assertTrue(report["hooks"]["weak"])
        self.assertTrue(any("[Number]" in tf["pattern"] for tf in report["title_formulas"]))


if __name__ == "__main__":
    unittest.main()
