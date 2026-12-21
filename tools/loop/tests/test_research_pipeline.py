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


if __name__ == "__main__":
    unittest.main()
