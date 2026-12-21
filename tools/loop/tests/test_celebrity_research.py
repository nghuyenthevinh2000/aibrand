"""Offline unit tests for loop.viral_analyzer.research.celebrity."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import loop.viral_analyzer as viral_analyzer
from loop.viral_analyzer.collect import normalize
from loop.viral_analyzer.research.celebrity import (
    CelebrityResearchConfig,
    CelebritySpec,
    build_platform_requests,
    classify_activity,
    load_celebrities_config,
    resolve_geo,
    resolve_window,
    run_celebrity_research,
)
from loop.viral_analyzer.research.celebrity.pipeline import main as celebrity_main

CELEB_DIR = Path(__file__).resolve().parents[1] / "viral_analyzer" / "research" / "celebrity"


class TestCelebrityResearch(unittest.TestCase):
    def test_zero_forbidden_imports(self) -> None:
        forbidden = {"backend", "tools", "psycopg"}
        violations: list[str] = []
        for py_file in sorted(CELEB_DIR.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        if top in forbidden:
                            violations.append(f"{py_file.name}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".")[0]
                    if top in forbidden:
                        violations.append(f"{py_file.name}: from {node.module}")
        self.assertEqual(violations, [])

    def test_lazy_exports(self) -> None:
        self.assertIs(viral_analyzer.run_celebrity_research, run_celebrity_research)
        self.assertIs(viral_analyzer.CelebritySpec, CelebritySpec)

    def test_normalize_preserves_timestamps(self) -> None:
        yt = normalize.normalize_search_youtube(
            {"videos": [{"id": "abc12345678", "title": "Podcast", "publishedTimeText": "2 days ago"}]},
            "Elon Musk",
        )
        self.assertEqual(yt[0]["creation_time"], "2 days ago")
        self.assertEqual(yt[0]["published_time"], "2 days ago")

        serp = normalize.normalize_search_serper(
            {"videos": [{"title": "Talk", "link": "https://www.youtube.com/watch?v=abc12345678", "date": "1 day ago", "snippet": "Keynote"}]},
            "Bill Gates",
            "google",
        )
        self.assertEqual(serp[0]["creation_time"], "1 day ago")
        self.assertEqual(serp[0]["snippet"], "Keynote")

        tt = normalize.normalize_search_tiktok(
            {"aweme_list": [{"aweme_id": "7400000000000000001", "desc": "Clip", "create_time": 1700000000, "author": {"unique_id": "celeb"}}]},
            "Son Tung",
        )
        self.assertEqual(tt[0]["timestamp"], 1700000000)

        ig = normalize.normalize_search_instagram(
            {"reels": [{"code": "Cx123", "caption": "Reel", "taken_at": 1700000100, "user": {"username": "celeb"}}]},
            "Elon Musk",
        )
        self.assertEqual(ig[0]["timestamp"], 1700000100)

    def test_geo_and_window_payloads(self) -> None:
        global_geo = resolve_geo("global")
        vn_geo = resolve_geo("Vietnam")
        self.assertEqual((global_geo["gl"], global_geo["hl"], global_geo["region"]), ("us", "en", "US"))
        self.assertEqual((vn_geo["gl"], vn_geo["hl"], vn_geo["region"]), ("vn", "vi", "VN"))

        w_day = resolve_window("day")
        w_week = resolve_window("week")

        yt_reqs = build_platform_requests("youtube", "Elon Musk", global_geo, w_day)
        self.assertEqual(yt_reqs[0][3]["uploadDate"], "today")
        self.assertEqual(yt_reqs[0][3]["region"], "US")

        tt_reqs = build_platform_requests("tiktok", "Son Tung", vn_geo, w_week)
        self.assertEqual(tt_reqs[0][3]["sort_by"], "date-posted")
        self.assertEqual(tt_reqs[0][3]["date_posted"], "this-week")
        self.assertEqual(tt_reqs[0][3]["region"], "VN")

        ig_reqs = build_platform_requests("instagram", "Elon Musk", global_geo, w_day)
        self.assertEqual(ig_reqs[0][3]["date_posted"], "last-week")

        g_reqs = build_platform_requests("google", "TS. Pham Hy Hieu", vn_geo, w_week)
        videos_payload = g_reqs[0][3]
        search_payload = g_reqs[1][3]
        self.assertNotIn("tbs", videos_payload)
        self.assertEqual(search_payload["tbs"], "qdr:w")
        self.assertEqual(search_payload["gl"], "vn")

        fb_reqs = build_platform_requests("facebook", "Son Tung", vn_geo, w_day)
        self.assertEqual(fb_reqs[0][3]["tbs"], "qdr:d")

    def test_classify_activity_en_vi(self) -> None:
        self.assertEqual(classify_activity("Elon Musk on Lex Fridman Podcast #450"), "podcast")
        self.assertEqual(classify_activity("TS. Phạm Hy Hiếu phỏng vấn trên Vietcetera"), "podcast")
        self.assertEqual(classify_activity("Bill Gates Keynote at Climate Summit 2026"), "conference")
        self.assertEqual(classify_activity("Tọa đàm AI cùng TS. Phạm Hy Hiếu"), "conference")
        self.assertEqual(classify_activity("Sơn Tùng M-TP chính thức ra mắt MV mới"), "announcement")
        self.assertEqual(classify_activity("Elon Musk Livestream Q&A on X Spaces"), "livestream_qa")
        self.assertEqual(classify_activity("Bill Gates walking in Seattle"), "appearance")

    def test_pipeline_end_to_end_mocked(self) -> None:
        ref_now = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)

        def fake_glasser(provider, endpoint, version, payload, cache_dir, task_id=None):
            del version, cache_dir, task_id
            if provider == "scrapecreators" and endpoint == "/v1/youtube/search":
                q = payload.get("query", "")
                if "Elon Musk" in q:
                    return {
                        "videos": [
                            {
                                "id": "vidNew11111",
                                "title": "Elon Musk Full Podcast Interview",
                                "viewCountInt": 500000,
                                "publishedTimeText": "5 hours ago",
                            },
                            {
                                "id": "vidOld22222",
                                "title": "Elon Musk Old Conference",
                                "viewCountInt": 9000000,
                                "publishedTimeText": "3 weeks ago",
                            },
                            {
                                "id": "vidUndated3",
                                "title": "Elon Musk Undated Clip",
                                "viewCountInt": 1000,
                            },
                        ]
                    }, "glasser_api", None
                if "Pham Hy Hieu" in q:
                    return {
                        "videos": [
                            {
                                "id": "vidVi444444",
                                "title": "TS. Pham Hy Hieu chia se hoi nghi AI",
                                "viewCountInt": 42000,
                                "publishedTimeText": "3 giờ trước",
                            },
                        ]
                    }, "glasser_api", None
            return {"videos": []}, "glasser_api", None

        def fake_profile_fetch(target, _cfg, cache_dir=None, ctx=None):
            del target, _cfg, cache_dir, ctx
            return [
                {
                    "video_id": "vidNew11111",
                    "url": "https://www.youtube.com/watch?v=vidNew11111&feature=share",
                    "title": "Elon Musk Full Podcast Interview",
                    "view_count": 500000,
                    "creation_time": (ref_now - timedelta(hours=5)).isoformat(),
                    "platform": "youtube",
                },
                {
                    "video_id": "vidProf9999",
                    "url": "https://www.youtube.com/watch?v=vidProf9999",
                    "title": "Elon Musk Official Announcement",
                    "view_count": 200000,
                    "creation_time": (ref_now - timedelta(hours=1)).isoformat(),
                    "platform": "youtube",
                },
            ]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            out_path = tmp_path / "latest.json"
            cfg = CelebrityResearchConfig(
                celebrities=[
                    CelebritySpec(
                        name="Elon Musk",
                        geo="global",
                        platforms=("youtube",),
                        profile_urls=("https://www.youtube.com/@elonmusk",),
                    ),
                    CelebritySpec(
                        name="TS. Pham Hy Hieu",
                        geo="vn",
                        platforms=("youtube",),
                    ),
                ],
                window="week",
                strict_date=True,
                runs_dir=tmp_path / "runs",
                output_path=out_path,
            )
            res = run_celebrity_research(
                cfg,
                glasser_fn=fake_glasser,
                profile_fetch_fn=fake_profile_fetch,
                now=ref_now,
            )
            self.assertTrue(out_path.exists())
            written = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(written["summary"]["celebrities"], 2)
            # Default min_views=100_000 drops 42k vidVi444444, old (3 weeks), and undated; dedupes vidNew11111.
            self.assertEqual(written["summary"]["activities"], 2)
            urls = [a["url"] for a in res["activities"]]
            self.assertIn("https://www.youtube.com/watch?v=vidProf9999", urls)
            self.assertIn("https://www.youtube.com/watch?v=vidNew11111", urls)
            self.assertNotIn("https://www.youtube.com/watch?v=vidVi444444", urls)
            self.assertNotIn("https://www.youtube.com/watch?v=vidOld22222", urls)
            # Official 1h-old announcement ranks first
            self.assertEqual(res["activities"][0]["url"], "https://www.youtube.com/watch?v=vidProf9999")
            self.assertEqual(res["activities"][0]["activity_type"], "announcement")

            # min_views=0 disables the threshold and includes the 42k Vietnamese video
            cfg.min_views = 0
            res_all = run_celebrity_research(
                cfg,
                glasser_fn=fake_glasser,
                profile_fetch_fn=fake_profile_fetch,
                now=ref_now,
            )
            self.assertEqual(res_all["summary"]["activities"], 3)
            self.assertIn("https://www.youtube.com/watch?v=vidVi444444", [a["url"] for a in res_all["activities"]])

    def test_cli_dry_run_and_example_config(self) -> None:
        example_path = CELEB_DIR / "celebrities.example.json"
        specs = load_celebrities_config(example_path)
        self.assertEqual(len(specs), 4)
        self.assertEqual(specs[0].geo, "global")
        self.assertEqual(specs[2].geo, "vn")

        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = celebrity_main(["--config", str(example_path), "--dry-run"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(len(parsed["plan"]), 4)
        self.assertEqual(parsed["plan"][0]["gl"], "us")
        self.assertEqual(parsed["plan"][2]["gl"], "vn")


if __name__ == "__main__":
    unittest.main()
