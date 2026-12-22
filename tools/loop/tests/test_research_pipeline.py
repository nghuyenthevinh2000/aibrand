"""Offline tests for the Lego research/ + pipeline/ architecture."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from loop.viral_analyzer.pipeline import PRESETS, list_steps, resolve_steps, run_pipeline
from loop.viral_analyzer.research.contracts import ContentItem, CreatorRef, PipelineState, StageResult
from loop.viral_analyzer.research.saved import load_saved_creators, run_saved_research


class ResearchPipelineTests(unittest.TestCase):
    def test_saved_creators_loader_filters_page_and_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "creators.json"
            db_path.write_text(
                json.dumps({
                    "content_lines": {
                        "clipping": {
                            "page_id": "ai_page_1",
                            "creators": [
                                {"handle": "Vietcetera", "platform": "youtube", "active": True},
                                {"handle": "InactiveCh", "platform": "youtube", "active": False},
                            ],
                        },
                        "ai_teaching": {
                            "page_id": "ai_page_2",
                            "creators": [{"handle": "vutudigital", "platform": "facebook", "active": True}],
                        },
                    }
                }),
                encoding="utf-8",
            )
            p1 = load_saved_creators(db_path, page_id="ai_page_1")
            self.assertEqual([c.handle for c in p1], ["Vietcetera"])
            all_p1 = load_saved_creators(db_path, page_id="ai_page_1", include_inactive=True)
            self.assertEqual([c.handle for c in all_p1], ["Vietcetera", "InactiveCh"])

            res = run_saved_research({"creators_db": str(db_path), "page_id": "ai_page_2"})
            self.assertEqual(res.stage, "saved")
            self.assertEqual([c.handle for c in res.creators], ["vutudigital"])
            self.assertEqual(len(res.hits), 1)
            self.assertTrue(any(m["reason"] == "page_mismatch" for m in res.misses))

            res_p1 = run_saved_research({"creators_db": str(db_path), "page_id": "ai_page_1"})
            self.assertTrue(any(m["handle"] == "InactiveCh" and m["reason"] == "inactive" for m in res_p1.misses))

    def test_lego_parallel_discover_content_outlier_video_flow(self) -> None:
        def fake_discover_a(state: PipelineState, cfg: dict) -> StageResult:
            return StageResult(
                stage="saved",
                creators=[CreatorRef(handle="Alice", platform="youtube", url="https://youtube.com/@Alice")],
            )

        def fake_discover_b(state: PipelineState, cfg: dict) -> StageResult:
            return StageResult(
                stage="inflow",
                creators=[
                    CreatorRef(handle="Alice", platform="youtube", followers=10_000),
                    CreatorRef(handle="Bob", platform="youtube", url="https://youtube.com/@Bob"),
                ],
            )

        def fake_content_48h(state: PipelineState, cfg: dict) -> StageResult:
            self.assertEqual({c.handle for c in state.creators}, {"Alice", "Bob"})
            return StageResult(
                stage="content_48h",
                items=[
                    ContentItem(url="https://yt/1", platform="youtube", handle="Alice", title="Vid 1", views=1_000),
                    ContentItem(url="https://yt/2", platform="youtube", handle="Alice", title="Vid 2", views=1_200),
                    ContentItem(url="https://yt/3", platform="youtube", handle="Alice", title="Hit!", views=12_000),
                ],
            )

        with tempfile.TemporaryDirectory() as tmp:
            prog_file = Path(tmp) / "progress.json"
            with mock.patch("loop.viral_analyzer.research.video.pipeline.research_reels") as mock_video:
                mock_video.return_value = ([{"url": "https://yt/3", "transcript": "hook here"}], None)
                reg = {
                    "saved": fake_discover_a,
                    "inflow": fake_discover_b,
                    "content_48h": fake_content_48h,
                    "outlier": __import__("loop.viral_analyzer.pipeline.registry", fromlist=["STEP_REGISTRY"]).STEP_REGISTRY["outlier"],
                    "video": __import__("loop.viral_analyzer.pipeline.registry", fromlist=["STEP_REGISTRY"]).STEP_REGISTRY["video"],
                }
                state = run_pipeline(
                    [["saved", "inflow"], "content_48h", "outlier", "video"],
                    config={"outlier": {"enrich": False}, "video": {"top_n": 1}},
                    registry=reg,
                    progress_path=prog_file,
                    run_name="test_flow",
                )
            prog = json.loads(prog_file.read_text(encoding="utf-8"))
            self.assertEqual(prog["status"], "done")
            self.assertEqual(len(prog["stages"]), 4)
            self.assertTrue(all(s["status"] == "done" for s in prog["stages"]))

        self.assertEqual(len(state.creators), 2)
        alice = next(c for c in state.creators if c.handle == "Alice")
        self.assertEqual(alice.followers, 10_000)

        by_url = {it.url: it for it in state.items}
        self.assertEqual(by_url["https://yt/3"].median_views, 1200.0)
        self.assertEqual(by_url["https://yt/3"].outlier_ratio, 10.0)
        self.assertTrue(by_url["https://yt/3"].is_outlier)
        self.assertEqual(by_url["https://yt/3"].transcript, "hook here")
        self.assertEqual(len(state.stage_outputs["_trace"]), 4)
        self.assertEqual(state.stage_outputs["outlier"]["hit_count"], 1)
        self.assertEqual(state.stage_outputs["outlier"]["miss_count"], 2)
        self.assertTrue(all(m["reason"] == "below_3.0x" for m in state.stage_outputs["outlier"]["misses"]))
        self.assertEqual(state.stage_outputs["video"]["hit_count"], 1)
        self.assertTrue(any(m["reason"] == "outside_top_n" for m in state.stage_outputs["video"]["misses"]))
        self.assertIn("hits", state.stage_outputs["_trace"][2])
        self.assertIn("misses", state.stage_outputs["_trace"][2])

    def test_presets_and_cli_list_dry_run(self) -> None:
        self.assertIn("page_1_clipping", PRESETS)
        self.assertEqual(resolve_steps("creator_to_video"), [["saved"], "content_7d", "video"])
        self.assertEqual(resolve_steps("saved,channel,video"), ["saved", "channel", "video"])
        self.assertTrue({"saved", "celebrity", "inflow", "content_48h", "content_7d", "channel", "outlier", "video"}.issubset(set(list_steps())))

        proc = subprocess.run(
            [sys.executable, "-m", "loop.viral_analyzer.pipeline", "--list"],
            env={"PYTHONPATH": "tools"},
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertIn("full_flow", data["presets"])

    def test_enrich_items_stops_when_fulfilled_and_outlier_filters(self) -> None:
        from loop.viral_analyzer.collect import enrichment

        glasser_called = []
        items = [
            {"url": "https://yt/fulfilled", "platform": "youtube", "views": 5000, "author_followers": 1000},
            {"url": "https://yt/needs_enrich", "platform": "youtube", "views": 0, "author_followers": 0},
        ]

        def fake_html_eng(url_item: dict) -> str:
            return ""

        def fake_glasser(*args, **kwargs):
            glasser_called.append(args)
            return {}

        with mock.patch.object(enrichment, "stage_cache_followers"), \
             mock.patch.object(enrichment, "stage_html_followers", side_effect=lambda pending, **kw: [
                 it.update({"views": 2000, "author_followers": 500}) for it in pending
             ]), \
             mock.patch.object(enrichment, "stage_glasser_followers", side_effect=fake_glasser), \
             mock.patch.object(enrichment, "stage_glasser_item_metrics", side_effect=fake_glasser):
            enrichment.enrich_items(items, stop_when_fulfilled=True)

        self.assertEqual(glasser_called, [])

        # Verify outlier step only enriches unfulfilled outliers/0-view items and backfills followers from creators
        captured = []
        state = PipelineState(
            creators=[CreatorRef(handle="A", platform="youtube", followers=5000)],
            items=[
                ContentItem(url="https://yt/0", platform="youtube", handle="A", views=1000, followers=None),
                ContentItem(url="https://yt/1", platform="youtube", handle="A", views=1000, followers=None),
                ContentItem(url="https://yt/2", platform="youtube", handle="A", views=0, followers=None),
            ],
        )

        def capture_enrich(dicts, **kwargs):
            captured.extend(dicts)
            dicts[0]["views"] = 9000
            dicts[0]["author_followers"] = 5000
            return {}

        outlier_fn = __import__("loop.viral_analyzer.pipeline.registry", fromlist=["STEP_REGISTRY"]).STEP_REGISTRY["outlier"]
        with mock.patch.object(enrichment, "enrich_items", side_effect=capture_enrich):
            res = outlier_fn(state, {"enrich": True})

        self.assertEqual([d["url"] for d in captured], ["https://yt/2"])
        self.assertEqual(res.metrics["enriched_candidates"], 1)
        by_url = {it.url: it for it in res.items}
        self.assertEqual(by_url["https://yt/2"].views, 9000)
        self.assertTrue(by_url["https://yt/2"].is_outlier)
        self.assertEqual(len(res.hits), 1)
        self.assertEqual(len(res.misses), 2)

        # Verify enrichment_unfulfilled miss when views/followers stay missing
        state_unful = PipelineState(items=[
            ContentItem(url="https://yt/missing", platform="youtube", handle="A", views=0, followers=None),
        ])
        with mock.patch.object(enrichment, "enrich_items", return_value={}):
            res_unful = outlier_fn(state_unful, {"enrich": True})
        self.assertTrue(any(m["reason"] == "enrichment_unfulfilled" for m in res_unful.misses))

    def test_discovery_uses_free_enrichment_and_outlier_uses_paid(self) -> None:
        from loop.viral_analyzer.collect import enrichment
        from loop.viral_analyzer.pipeline.registry import STEP_REGISTRY

        seen_stages = []

        def record_enrich(dicts, **kwargs):
            seen_stages.append(kwargs.get("stages"))
            return {}

        with mock.patch("loop.viral_analyzer.research.keyword.run_viral_video_search", return_value={
            "videos": [{"url": "https://yt/kw1", "platform": "youtube", "handle": "K", "views": 0}]
        }), mock.patch.object(enrichment, "enrich_items", side_effect=record_enrich):
            kw_res = STEP_REGISTRY["keyword"](PipelineState(), {"keyword": "ai"})
        self.assertEqual(seen_stages[-1], enrichment.FREE_ENRICH_STAGES)
        self.assertEqual(kw_res.metrics["enriched_free"], 1)

        with mock.patch.object(enrichment, "enrich_items", side_effect=record_enrich):
            STEP_REGISTRY["outlier"](PipelineState(items=kw_res.items), {"enrich": True})
        self.assertEqual(seen_stages[-1], ("cache", *enrichment.PAID_ENRICH_STAGES))

        with mock.patch.object(enrichment, "enrich_items", side_effect=record_enrich):
            STEP_REGISTRY["outlier"](PipelineState(items=kw_res.items), {"enrich": True, "enrich_stages": ("html",)})
        self.assertEqual(seen_stages[-1], ("html",))

    def test_celebrity_step_resolves_creator_handle_and_url(self) -> None:
        from loop.viral_analyzer.pipeline.registry import STEP_REGISTRY

        fake_res = {
            "activities": [
                {
                    "celebrity": "Jensen Huang",
                    "platform": "youtube",
                    "url": "https://www.youtube.com/watch?v=abc",
                    "author_name": "NVIDIA",
                    "author_url": "https://www.youtube.com/@NVIDIA",
                    "views": 500_000,
                }
            ],
            "source_breakdown": {},
            "errors": [],
        }
        with mock.patch("loop.viral_analyzer.research.celebrity.run_celebrity_research", return_value=fake_res):
            res = STEP_REGISTRY["celebrity"](PipelineState(), {"celebrities": [], "enrich": False})
        self.assertEqual(len(res.creators), 1)
        self.assertEqual(res.creators[0].handle, "NVIDIA")
        self.assertEqual(res.creators[0].url, "https://www.youtube.com/@NVIDIA")

        from loop.viral_analyzer.research.celebrity.pipeline import _resolve_author_identity
        h, u = _resolve_author_identity({"author_handle": "lexfridman"}, "youtube")
        self.assertEqual((h, u), ("@lexfridman", "https://www.youtube.com/@lexfridman"))
        h2, u2 = _resolve_author_identity({"author_url": "https://www.tiktok.com/@openai"}, "tiktok")
        self.assertEqual((h2, u2), ("@openai", "https://www.tiktok.com/@openai"))

    def test_content_7d_passes_168_window_hours(self) -> None:
        from loop.viral_analyzer.pipeline.registry import STEP_REGISTRY

        seen = {}

        def fake_48h(targets, run_dir, options):
            seen["options"] = dict(options)
            return {"reels": []}

        st = PipelineState(creators=[CreatorRef(handle="Vietcetera", platform="youtube", url="https://youtube.com/@Vietcetera")])
        with mock.patch("loop.viral_analyzer.research.content_48h.pipeline.run_content_48h_research", side_effect=fake_48h):
            res = STEP_REGISTRY["content_7d"](st, {})
        self.assertEqual(seen["options"]["window_hours"], 168)
        self.assertEqual(res.stage, "content_7d")
        self.assertEqual(res.metrics["window_hours"], 168)

    def test_score_trend_series_classifications_and_partial_exclusion(self) -> None:
        from loop.viral_analyzer.research.keyword_trend_7d import score_trend_series

        rising = score_trend_series(
            "ai video",
            [
                {"value": 20}, {"value": 25}, {"value": 30}, {"value": 35},
                {"value": 70}, {"value": 85}, {"value": 5, "partial": True},
            ],
        )
        self.assertEqual(rising["status"], "rising")
        self.assertGreater(rising["trend_score"], 40.0)
        self.assertEqual(rising["points_count"], 6)

        steady = score_trend_series("coffee", [{"value": 50}, {"value": 52}, {"value": 48}, {"value": 51}])
        self.assertEqual(steady["status"], "steady")

        declining = score_trend_series("fidget", [{"value": 80}, {"value": 70}, {"value": 60}, {"value": 10}])
        self.assertEqual(declining["status"], "declining")

        dead = score_trend_series("zero", [{"value": 0}, {"value": 0}])
        self.assertEqual(dead["status"], "dead")
        self.assertEqual(dead["trend_score"], 0.0)

    def test_run_keyword_trend_two_round_expansion_and_rescaling(self) -> None:
        import threading
        from loop.viral_analyzer import runtime
        from loop.viral_analyzer.research.keyword_trend_7d import run_keyword_trend_7d

        calls = []
        llm_prompts = []
        lock = threading.Lock()

        def fake_llm(prompt: str) -> str:
            llm_prompts.append(prompt)
            if len(llm_prompts) == 1:
                return json.dumps({
                    "keywords": [
                        "r1_a", "r1_survivor", "ai video generator",
                        "low term", "dead_1", "dead_2", "dead_3", "dead_4", "dead_5",
                    ]
                })
            return json.dumps({
                "keywords": ["r2_remix_hit", "r2_b", "r2_c", "r2_d", "r2_e", "r2_f", "r2_g"]
            })

        def fake_glasser(provider, endpoint, version, payload, cache_dir, **_kw):
            self.assertIsNone(cache_dir)
            kws = list(payload["keywords"])
            self.assertLessEqual(len(kws), 5)
            with lock:
                is_batch1 = len(calls) == 0
                calls.append(kws)
            series = []
            for kw in kws:
                if kw == "ai video":
                    # Batch 1 anchor is 48.75 mean; later batches half scale (24.375)
                    val = [40, 45, 50, 60] if is_batch1 else [20, 22.5, 25, 30]
                elif kw in ("r1_survivor", "ai video generator"):
                    val = [20, 22.5, 25, 30]
                elif kw == "r2_remix_hit":
                    val = [30, 35, 45, 55]
                elif kw == "low term":
                    val = [2, 1, 3, 2]
                else:
                    val = [0, 0, 0, 0]
                series.append({"keyword": kw, "points": [{"value": v} for v in val]})
            return {"output": {"found": True, "data": {"series": series}}}, "glasser_api", None

        with tempfile.TemporaryDirectory() as tmp:
            res = run_keyword_trend_7d(
                "ai video",
                run_dir=Path(tmp),
                geo="US",
                engine="google",
                max_rounds=2,
                candidates_per_round=10,
                top_k=3,
                min_score=10.0,
                glasser_fn=fake_glasser,
                suggest_fn=lambda *_a, **_kw: [],
                ctx=runtime.EngineContext(agent_runner=fake_llm),
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["rounds_run"], 2)
        self.assertEqual(res["candidates_per_round"], 10)
        self.assertEqual(res["llm_generated_count"], 16)
        self.assertEqual(len(llm_prompts), 2)
        self.assertEqual(res["source_breakdown"]["cache"], 0)
        self.assertEqual(len(res["rounds_detail"]), 2)
        self.assertEqual(res["rounds_detail"][0]["candidates_count"], 10)
        self.assertEqual(res["rounds_detail"][1]["candidates_count"], 10)
        # Round 1 survivors carried into Round 2 and remixed to 10
        self.assertEqual(set(res["rounds_detail"][1]["carried_survivors"]), {"ai video", "r1_survivor", "ai video generator"})
        self.assertEqual(len(res["rounds_detail"][1]["new_candidates"]), 7)
        self.assertIn("r2_remix_hit", res["trendy_keywords"])
        self.assertIn("ai video", res["trendy_keywords"])
        rejected_map = {r["keyword"]: r["reason"] for r in res["rejected"]}
        self.assertEqual(rejected_map["low term"], "low_recent")
        self.assertEqual(rejected_map["dead_1"], "dead")

    def test_pipeline_keyword_trend_feeds_keyword_step(self) -> None:
        from loop.viral_analyzer.research.keyword import pipeline as kw_pipe

        captured = {}

        def fake_trend(kw, **_kwargs):
            return {
                "ok": True,
                "seed_keyword": kw,
                "geo": "VN",
                "timeframe": "7d",
                "engine": "both",
                "rounds_run": 1,
                "trendy_keywords": ["ai video generator", "ai video"],
                "trendy_by_platform": {"tiktok": ["ai video generator"], "google": []},
                "queries": [
                    {"kind": "trend_validated", "text": "ai video generator"},
                    {"kind": "original", "text": "ai video"},
                ],
                "evaluated": [
                    {
                        "keyword": "ai video generator",
                        "trend_score": 65.0,
                        "status": "rising",
                        "platforms": {
                            "tiktok": {"trend_score": 65.0, "passing": True},
                            "google": {"trend_score": 12.0, "passing": False},
                        },
                    },
                    {
                        "keyword": "ai video",
                        "trend_score": 45.0,
                        "status": "steady",
                        "platforms": {
                            "tiktok": {"trend_score": 45.0, "passing": True},
                            "google": {"trend_score": 50.0, "passing": True},
                        },
                    },
                ],
                "rejected": [],
                "fallback_used": False,
                "timings_ms": {"expand_ms": 1.0, "trends_ms": 2.0, "total_ms": 3.0},
                "errors": [],
            }

        def fake_search(kw, run_dir, options=None, queries=None, platform_queries=None, **_kwargs):
            captured["kw"] = kw
            captured["options"] = dict(options or {})
            captured["queries"] = queries
            captured["platform_queries"] = platform_queries
            return {"creators": [], "reels": []}

        with mock.patch("loop.viral_analyzer.research.keyword_trend_7d.run_keyword_trend_7d", side_effect=fake_trend), \
             mock.patch("loop.viral_analyzer.research.keyword.run_viral_video_search", side_effect=fake_search):
            state = run_pipeline(
                ["keyword_trend_7d", "keyword"],
                config={"keyword_trend_7d": {"keyword": "ai video"}, "keyword": {"enrich": False}},
                progress_path=None,
            )

        self.assertEqual(captured["kw"], "ai video generator")
        self.assertIsNone(captured["queries"])
        self.assertNotIn("discover_creators", captured["options"])
        self.assertEqual(captured["options"]["time_range"], "7d")
        self.assertEqual(captured["options"]["region"], "VN")
        # Only > 50 (strictly above 50) on each platform is passed
        self.assertEqual(captured["platform_queries"], {"tiktok": ["ai video generator"]})
        self.assertEqual(state.stage_outputs["keyword"]["artifacts"]["platform_queries"], {"tiktok": ["ai video generator"]})

        # Verify empty >50 skips run_viral_video_search cleanly
        with mock.patch("loop.viral_analyzer.research.keyword_trend_7d.run_keyword_trend_7d", side_effect=fake_trend), \
             mock.patch("loop.viral_analyzer.research.keyword.run_viral_video_search", side_effect=AssertionError("should not run")):
            state_skip = run_pipeline(
                ["keyword_trend_7d", "keyword"],
                config={"keyword_trend_7d": {"keyword": "ai video"}, "keyword": {"min_trend_score": 80.0}},
                progress_path=None,
            )
        self.assertEqual(state_skip.stage_outputs["keyword"]["misses"][0]["reason"], "no_keywords_above_80.0")

        # Verify run_viral_video_search routes platform_queries strictly per platform
        search_calls = []

        def fake_search_platform(platform, query, **_kw):
            search_calls.append((platform, query))
            return [], "empty"

        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(kw_pipe, "search_platform", side_effect=fake_search_platform):
            res = kw_pipe.run_viral_video_search(
                "ai video",
                Path(tmp),
                options={"include_hashtags": False, "include_pages": False, "platforms": ("tiktok", "google")},
                platform_queries={"tiktok": ["kw_tt"], "google": ["kw_gg"]},
            )
        self.assertEqual(set(search_calls), {("tiktok", "kw_tt"), ("google", "kw_gg")})
        self.assertEqual(res["platform_queries"], {"tiktok": ["kw_tt"], "google": ["kw_gg"]})

    def test_list_includes_keyword_trend_7d(self) -> None:
        self.assertIn("keyword_trend_7d", list_steps())
        self.assertIn("creator_discovery", list_steps())
        self.assertEqual(resolve_steps("keyword_trend_7d_to_keyword"), ["keyword_trend_7d", "keyword"])
        self.assertEqual(resolve_steps("keyword_trend_7d_to_creators"), ["keyword_trend_7d", "keyword", "creator_discovery"])

    def test_creator_discovery_standalone_and_three_step_pipeline(self) -> None:
        from loop.viral_analyzer.research.creator_discovery import discover_creators_from_contents

        items = [
            ContentItem(url="https://www.tiktok.com/@ai_creator/video/1", platform="tiktok", handle="ai_creator", title="AI video guide", views=50_000, followers=10_000),
            ContentItem(url="https://www.tiktok.com/@offtopic/video/2", platform="tiktok", handle="offtopic", title="Cooking pasta", views=80_000, followers=20_000),
        ]

        def fake_relevance(*, keyword, creators, **_kw):
            for c in creators:
                if c["handle"] == "ai_creator":
                    c["relevance"] = "direct"
                    c["relevance_score"] = 90
                else:
                    c["relevance"] = "off_topic"
                    c["relevance_score"] = 10

        with mock.patch("loop.viral_analyzer.research.keyword.collect.analyze_creator_relevance", side_effect=fake_relevance):
            cd_res = discover_creators_from_contents(
                items,
                "ai video",
                enrich_followers=False,
                enrich_top_videos=False,
                analyze_relevance=True,
            )
        self.assertEqual(cd_res["total_creators"], 1)
        self.assertEqual(cd_res["creators"][0]["handle"], "ai_creator")
        self.assertEqual(cd_res["filtered_out_count"], 1)
        self.assertEqual(len(cd_res["reels"]), 1)

        # Full 3-step Lego pipeline: keyword_trend_7d -> keyword -> creator_discovery
        def fake_trend(kw, **_kwargs):
            return {
                "ok": True,
                "seed_keyword": kw,
                "geo": "VN",
                "timeframe": "7d",
                "engine": "both",
                "rounds_run": 1,
                "trendy_keywords": ["ai video"],
                "trendy_by_platform": {"tiktok": ["ai video"], "google": []},
                "queries": [{"kind": "original", "text": "ai video"}],
                "evaluated": [{"keyword": "ai video", "trend_score": 70.0, "status": "rising", "platforms": {"tiktok": {"trend_score": 70.0, "passing": True}}}],
                "rejected": [],
                "fallback_used": False,
                "timings_ms": {"total_ms": 1.0},
                "errors": [],
            }

        def fake_search(kw, run_dir, options=None, queries=None, platform_queries=None, **_kwargs):
            self.assertNotIn("discover_creators", options)
            self.assertEqual(options["time_range"], "7d")
            self.assertEqual(platform_queries, {"tiktok": ["ai video"]})
            return {
                "creators": [],
                "reels": [
                    {"url": "https://www.tiktok.com/@ai_creator/video/1", "platform": "tiktok", "author_handle": "ai_creator", "author_url": "https://www.tiktok.com/@ai_creator", "author_followers": 10_000, "views": 50_000, "title": "AI video"},
                ],
            }

        with mock.patch("loop.viral_analyzer.research.keyword_trend_7d.run_keyword_trend_7d", side_effect=fake_trend), \
             mock.patch("loop.viral_analyzer.research.keyword.run_viral_video_search", side_effect=fake_search), \
             mock.patch("loop.viral_analyzer.research.keyword.collect.analyze_creator_relevance", side_effect=fake_relevance):
            state = run_pipeline(
                ["keyword_trend_7d", "keyword", "creator_discovery"],
                config={"keyword_trend_7d": {"keyword": "ai video"}, "keyword": {"enrich": False}},
                progress_path=None,
            )
        self.assertEqual(len(state.items), 1)
        self.assertEqual(len(state.creators), 1)
        self.assertEqual(state.creators[0].handle, "ai_creator")
        self.assertEqual(state.creators[0].source, "creator_discovery")

    def test_contracts_canonical_time_ranges(self) -> None:
        from loop.viral_analyzer.research.contracts import (
            TIME_RANGES,
            TIME_RANGE_TIKTOK_SEARCH,
            normalize_time_range,
        )

        self.assertEqual(TIME_RANGES, ("48h", "7d", "1m"))
        self.assertEqual(normalize_time_range("48h"), "48h")
        self.assertEqual(normalize_time_range("1m"), "1m")
        self.assertEqual(normalize_time_range("this-week"), "7d")
        self.assertEqual(TIME_RANGE_TIKTOK_SEARCH["7d"], "this-week")

    def test_keyword_trend_7d_both_engines_emits_per_platform_performance(self) -> None:
        from loop.viral_analyzer import runtime
        from loop.viral_analyzer.research.keyword_trend_7d import (
            run_keyword_trend_7d,
            score_tiktok_7d,
        )

        self.assertEqual(score_tiktok_7d("empty", [])["status"], "dead")
        tt_hot = score_tiktok_7d("ai affiliate", [{"views": 120_000}, {"views": 80_000}, {"views": 600_000}])
        self.assertEqual(tt_hot["status"], "active")
        self.assertGreater(tt_hot["trend_score"], 70.0)

        def fake_llm(prompt: str) -> str:
            if "Surviving queries to expand from:" in prompt:
                return json.dumps({"keywords": ["ai affiliate tiktok", "ai affiliate shopee"]})
            return json.dumps({"keywords": ["ai affiliate shop", "ai affiliate free", "affiliate ai"]})

        def fake_both_glasser(provider, endpoint, version, payload, cache_dir, **_kw):
            if provider == "anyapi" and endpoint == "/google.trends":
                return {"output": {"found": False, "data": None}}, "glasser_api", None
            if provider == "anyapi" and endpoint == "/tiktok.search_keyword":
                q = payload["query"]
                vids = [{"views": 90_000}, {"views": 150_000}] if q in ("ai affiliate", "ai affiliate tiktok") else []
                return {"output": {"found": bool(vids), "data": {"videos": vids} if vids else None}}, "glasser_api", None
            raise AssertionError(f"Unexpected endpoint: {provider} {endpoint}")

        res = run_keyword_trend_7d(
            "ai affiliate",
            max_rounds=2,
            candidates_per_round=4,
            top_k=2,
            save_run=False,
            glasser_fn=fake_both_glasser,
            suggest_fn=lambda *_a, **_kw: [],
            ctx=runtime.EngineContext(agent_runner=fake_llm),
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["engine"], "both")
        self.assertFalse(res["fallback_used"])
        self.assertIn("ai affiliate", res["trendy_keywords"])
        self.assertIn("ai affiliate tiktok", res["trendy_keywords"])
        self.assertEqual(res["trendy_by_platform"]["google"], [])
        self.assertEqual(set(res["trendy_by_platform"]["tiktok"]), {"ai affiliate", "ai affiliate tiktok"})
        top_rec = res["evaluated"][0]
        self.assertEqual(set(top_rec["platforms"].keys()), {"google", "tiktok"})
        self.assertEqual(top_rec["platforms"]["google"]["trend_score"], 0.0)
        self.assertFalse(top_rec["platforms"]["google"]["passing"])
        self.assertGreater(top_rec["platforms"]["tiktok"]["trend_score"], 50.0)
        self.assertTrue(top_rec["platforms"]["tiktok"]["passing"])
        self.assertEqual(top_rec["best_platform"], "tiktok")

    def test_keyword_trend_7d_autocomplete_grounding_and_tiktok_noise_filter(self) -> None:
        from loop.viral_analyzer import runtime
        from loop.viral_analyzer.research.keyword_trend_7d import (
            run_keyword_trend_7d,
            score_tiktok_7d,
        )

        # High-view videos identical to the seed must be flagged as noise, not rising.
        noisy_overlap = score_tiktok_7d(
            "Hậu Hoàng tutorial pro",
            [
                {"id": "v1", "views": 500_000, "desc": "Hậu Hoàng nhảy tiktok"},
                {"id": "v2", "views": 300_000, "desc": "Hậu Hoàng mới nhất"},
            ],
            seed_keyword="Hậu Hoàng",
            seed_video_ids={"v1", "v2"},
        )
        self.assertEqual(noisy_overlap["status"], "noise")
        self.assertEqual(noisy_overlap["seed_overlap"], 1.0)
        self.assertEqual(noisy_overlap["trend_score"], 0.0)

        # Distinct videos whose descriptions miss the qualifier tokens are also noise.
        noisy_offtopic = score_tiktok_7d(
            "best cách quay Hậu Hoàng",
            [
                {"id": "v3", "views": 800_000, "desc": "Tin tức Hậu Hoàng bị bệnh"},
                {"id": "v4", "views": 600_000, "desc": "Hậu Hoàng quê ở đâu"},
            ],
            seed_keyword="Hậu Hoàng",
            seed_video_ids={"v1", "v2"},
        )
        self.assertEqual(noisy_offtopic["status"], "noise")
        self.assertEqual(noisy_offtopic["qualifier_match"], 0.0)

        # Distinct videos actually matching the qualifier pass normally.
        clean_hit = score_tiktok_7d(
            "Hậu Hoàng bị bệnh gì",
            [
                {"id": "v5", "views": 200_000, "desc": "Sự thật Hậu Hoàng bị bệnh gì"},
                {"id": "v6", "views": 180_000, "desc": "Hậu Hoàng chia sẻ tình trạng bệnh"},
            ],
            seed_keyword="Hậu Hoàng",
            seed_video_ids={"v1", "v2"},
        )
        self.assertEqual(clean_hit["status"], "active")
        self.assertEqual(clean_hit["seed_overlap"], 0.0)
        self.assertEqual(clean_hit["qualifier_match"], 1.0)

        prompts = []

        def fake_llm(prompt: str) -> str:
            prompts.append(prompt)
            return json.dumps({"keywords": ["Hậu Hoàng bị bệnh gì"]})

        def fake_glasser(provider, endpoint, version, payload, cache_dir, **_kw):
            if endpoint == "/google.trends":
                return {"output": {"found": False, "data": None}}, "glasser_api", None
            q = payload["query"]
            if q == "Hậu Hoàng":
                vids = [{"id": "s1", "views": 200_000, "desc": "Hậu Hoàng clip"}]
            elif q == "Hậu Hoàng bị bệnh gì":
                vids = [{"id": "h1", "views": 180_000, "desc": "Hậu Hoàng bị bệnh gì"}]
            elif q == "Hậu Hoàng ngày mất":
                vids = [{"id": "m1", "views": 1_000, "desc": "Hậu Hoàng ngày mất"}]
            else:
                vids = [{"id": "s1", "views": 200_000, "desc": "Hậu Hoàng clip"}]
            return {"output": {"found": True, "data": {"videos": vids}}}, "glasser_api", None

        res = run_keyword_trend_7d(
            "Hậu Hoàng",
            max_rounds=1,
            candidates_per_round=4,
            top_k=2,
            save_run=False,
            glasser_fn=fake_glasser,
            suggest_fn=lambda *_a, **_kw: ["Hậu Hoàng quê ở đâu", "Hậu Hoàng ngày mất"],
            ctx=runtime.EngineContext(agent_runner=fake_llm),
        )
        self.assertTrue(res["ok"])
        self.assertIn("Hậu Hoàng quê ở đâu", prompts[0])
        self.assertNotIn("tạo video ai", prompts[0])
        self.assertNotIn("free tools & apps", prompts[0])
        rejected_map = {r["keyword"]: r["reason"] for r in res["rejected"]}
        self.assertEqual(rejected_map["Hậu Hoàng quê ở đâu"], "noise")
        self.assertEqual(rejected_map["Hậu Hoàng ngày mất"], "below_min_score")
        self.assertIn("Hậu Hoàng bị bệnh gì", res["trendy_keywords"])


if __name__ == "__main__":
    unittest.main()
