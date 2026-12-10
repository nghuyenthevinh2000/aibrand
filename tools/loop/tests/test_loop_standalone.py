"""Standalone isolation, JsonCacheStore, and hook tests for the `loop` package."""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
import contextvars
from pathlib import Path
import sys
import tempfile
import time
import unittest

LOOP_ROOT = Path(__file__).resolve().parents[1]


class TestLoopIsolation(unittest.TestCase):
    def test_zero_backend_tools_or_psycopg_imports(self) -> None:
        forbidden = {"backend", "tools", "psycopg"}
        violations: list[str] = []
        for py_file in sorted(LOOP_ROOT.rglob("*.py")):
            if "tests" in py_file.relative_to(LOOP_ROOT).parts:
                continue
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        if top in forbidden:
                            violations.append(f"{py_file.relative_to(LOOP_ROOT)}:{node.lineno} import {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    top = node.module.split(".")[0]
                    if top in forbidden:
                        violations.append(f"{py_file.relative_to(LOOP_ROOT)}:{node.lineno} from {node.module}")
        self.assertEqual(violations, [], f"Forbidden imports found: {violations}")


class TestJsonCacheStore(unittest.TestCase):
    def setUp(self) -> None:
        from loop.viral_analyzer import cache

        self.cache = cache
        self._tmp = tempfile.TemporaryDirectory()
        self._prev_store = cache.get_default_store()
        cache.set_default_store(cache.JsonCacheStore(Path(self._tmp.name)))

    def tearDown(self) -> None:
        self.cache.set_default_store(self._prev_store)
        self._tmp.cleanup()

    def test_kv_reels_ttl_and_not_found(self) -> None:
        self.cache.write_cached_reels_batch([
            ("creator_a", [{"video_id": "v1", "views": 100}], "ok", "https://example.com/a", time.time() - 10),
            ("creator_b", [], "not_found", "https://example.com/b", time.time() - 1000),
        ])
        fresh = self.cache.read_cached_reels_batch(["creator_a", "creator_b"], ttl_seconds=60)
        self.assertIn("creator_a", fresh)
        self.assertEqual(fresh["creator_a"][0][0]["video_id"], "v1")
        self.assertNotIn("creator_b", fresh)

        expired = self.cache.read_cached_reels_batch(["creator_b"], ttl_seconds=60, allow_expired=True)
        self.assertIn("creator_b", expired)
        self.assertEqual(expired["creator_b"][1], "not_found")

    def test_followers_top_videos_relevance_and_hashtags(self) -> None:
        url = "https://www.tiktok.com/@demo"
        self.cache.write_cached_followers([(url, 12345)])
        self.assertEqual(self.cache.read_cached_followers([url]), {url: 12345})

        vids = [{"video_id": "1", "thumbnail_url": "https://img.example.com/1.jpg"}]
        self.cache.write_cached_creator_top_videos([(url, vids)])
        self.assertEqual(self.cache.read_cached_creator_top_videos([url])[url][0]["video_id"], "1")

        self.cache.write_cached_creator_relevance("skincare", [(url, "high", "good fit", 9)])
        rel = self.cache.read_cached_creator_relevance("skincare", [url])
        self.assertEqual(rel[url]["relevance_score"], 9)

        disc = {"hashtags": [{"hashtag": "#skincare", "views": 1000}], "hashtag_list": ["#skincare"]}
        self.cache.write_cached_hashtag_discovery("skincare routine", disc)
        got = self.cache.read_cached_hashtag_discovery("skincare routine")
        self.assertEqual(got["hashtag_list"], ["#skincare"])

    def test_transcript_and_sentinel(self) -> None:
        self.cache.save_cached_transcript("vid_ok", "hello world", platform="tiktok")
        self.assertEqual(self.cache.get_cached_transcript("vid_ok", platform="tiktok"), "hello world")

        self.cache.save_cached_transcript("vid_none", self.cache.NO_TRANSCRIPT_SENTINEL, platform="tiktok")
        self.assertIsNone(self.cache.get_cached_transcript("vid_none", platform="tiktok", include_negative=False))
        self.assertEqual(
            self.cache.get_cached_transcript("vid_none", platform="tiktok", include_negative=True),
            self.cache.NO_TRANSCRIPT_SENTINEL,
        )

    def test_persist_reels_and_lookup_author(self) -> None:
        reels = [{
            "video_id": "v99",
            "platform": "facebook",
            "url": "https://www.facebook.com/reel/v99",
            "author_handle": "@demo_author",
            "title": "Demo",
            "current_pool": 3,
            "published_at": "2026-12-01T00:00:00+00:00",
            "views": 5000,
            "likes": 100,
            "comments": 10,
            "shares": 2,
            "velocity_per_hour": 150.0,
        }]
        self.cache.persist_to_database(reels)
        self.assertEqual(
            self.cache.lookup_author_handle("https://www.facebook.com/reel/v99", "v99"),
            "demo_author",
        )


class TestHooksAndHelpers(unittest.TestCase):
    def test_errors_and_prompt_helpers(self) -> None:
        from loop.agent.agent import resolve_agent_mode
        from loop.errors import ErrorAggregator, ErrorCategory, handle_glasser_error
        from loop.viral_analyzer.video_research.prompt import format_director_prompt, get_video_duration

        agg = ErrorAggregator()
        err = handle_glasser_error(RuntimeError("Chưa cấu hình GLASSER_API_KEY"), handle="demo")
        agg.add(err)
        self.assertTrue(agg.has_errors())
        self.assertTrue(agg.has_category(ErrorCategory.GLASSER))

        self.assertEqual(resolve_agent_mode("cloud"), "cloud")
        self.assertIsInstance(get_video_duration(), int)
        prompt = format_director_prompt({"title": "Test", "transcript": "Xin chào"}, language="vi")
        self.assertIn("TEST", prompt.upper())

    def test_submit_with_context_preserves_contextvar(self) -> None:
        from loop.viral_analyzer import runtime

        var: contextvars.ContextVar[str] = contextvars.ContextVar("test_var", default="unset")
        token = var.set("ok")
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                val = runtime.submit_with_context(pool, var.get).result(timeout=5)
            self.assertEqual(val, "ok")
        finally:
            var.reset(token)


if __name__ == "__main__":
    unittest.main()
