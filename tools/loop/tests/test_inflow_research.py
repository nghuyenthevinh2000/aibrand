"""Offline unit tests for loop.viral_analyzer.research.inflow."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from loop.viral_analyzer.research.inflow import (
    ChannelSpec,
    InflowConfig,
    analyze_inflow,
    collect_channel_inflow,
    detect_auth_or_challenge,
    extract_reels_from_graphql,
    load_channels_config,
    run_inflow_research,
)
from loop.viral_analyzer.research.inflow.pipeline import main as inflow_main

INFLOW_DIR = Path(__file__).resolve().parents[1] / "viral_analyzer" / "research" / "inflow"


class TestInflowResearch(unittest.TestCase):
    def test_zero_forbidden_imports_in_inflow(self) -> None:
        forbidden = {"backend", "tools", "psycopg"}
        violations: list[str] = []
        for py_file in sorted(INFLOW_DIR.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split(".")[0] in forbidden:
                            violations.append(f"{py_file.name}:{node.lineno} import {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    if node.module.split(".")[0] in forbidden:
                        violations.append(f"{py_file.name}:{node.lineno} from {node.module}")
        self.assertEqual(violations, [])

    def test_config_loader_topics_and_ports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "channels.json"
            payload = {
                "topics": {
                    f"topic_{t}": [
                        {
                            "channel_id": f"t{t}_p{p}",
                            "platform": "facebook",
                            "profile_dir": f"{tmp}/prof_{t}",
                        }
                        for p in (1, 2, 3)
                    ]
                    for t in (1, 2, 3)
                }
            }
            cfg_path.write_text(json.dumps(payload), encoding="utf-8")
            channels = load_channels_config(cfg_path)
            self.assertEqual(len(channels), 9)
            self.assertEqual(len({c.profile_key for c in channels}), 3)
            self.assertEqual(sorted({c.cdp_port for c in channels}), [9222, 9223, 9224])

    def test_example_config_and_topic_filter(self) -> None:
        channels = load_channels_config(INFLOW_DIR / "channels.example.json")
        self.assertEqual(len(channels), 9)
        self.assertEqual(len({c.profile_key for c in channels}), 9)
        self.assertEqual(sorted(c.cdp_port for c in channels), list(range(9222, 9231)))
        self.assertTrue(all(len(c.follow_pages) == 2 for c in channels))
        self.assertNotEqual(channels[0].follow_pages, channels[1].follow_pages)
        with self.assertRaises(SystemExit):
            inflow_main(["--channels", str(INFLOW_DIR / "channels.example.json"), "--topic", "nonexistent"])

    def test_extract_reels_from_graphql(self) -> None:
        raw = (
            'for (;;);\n'
            + json.dumps({
                "data": {
                    "viewer": {
                        "reels_feed": {
                            "edges": [
                                {
                                    "node": {
                                        "video_id": "111222333444",
                                        "url": "https://www.facebook.com/reel/111222333444?s=1",
                                        "play_count": 125000,
                                        "reaction_count": 4200,
                                        "comment_count": 310,
                                        "share_count": 180,
                                        "owner": {"name": "AI Creator", "username": "aicreator"},
                                        "message": {"text": "How to automate reels #AI #Workflow"},
                                        "audio": {"title": "Trending Synth"},
                                        "playable_duration_in_ms": 18500,
                                    }
                                }
                            ]
                        }
                    }
                }
            })
            + "\n"
            + json.dumps({
                "node": {
                    "video_id": "111222333444",
                    "url": "https://www.facebook.com/reel/111222333444",
                    "play_count": 125000,
                }
            })
            + "\nnot-json-line\n"
        )
        reels = extract_reels_from_graphql(raw, platform="facebook")
        self.assertEqual(len(reels), 1)
        r = reels[0]
        self.assertEqual(r["video_id"], "111222333444")
        self.assertEqual(r["url"], "https://www.facebook.com/reel/111222333444")
        self.assertEqual(r["views"], 125000)
        self.assertEqual(r["author_handle"], "aicreator")
        self.assertEqual(r["audio_title"], "Trending Synth")
        self.assertEqual(r["hashtags"], ["ai", "workflow"])
        self.assertEqual(r["duration_sec"], 18.5)

    def test_detect_auth_or_challenge(self) -> None:
        self.assertEqual(
            detect_auth_or_challenge("https://www.facebook.com/login.php?next=...", ""),
            "auth_required",
        )
        self.assertEqual(
            detect_auth_or_challenge("https://www.facebook.com/checkpoint/123", ""),
            "challenge_detected",
        )
        self.assertEqual(
            detect_auth_or_challenge("https://www.facebook.com/reel/", "Please verify you are human"),
            "challenge_detected",
        )
        self.assertIsNone(
            detect_auth_or_challenge("https://www.facebook.com/reel/123456", "Great tutorial on AI")
        )

    def test_parallel_3_profiles_and_per_profile_serialization(self) -> None:
        channels = [
            ChannelSpec(
                channel_id=f"t{t}_p{p}",
                topic=f"topic_{t}",
                platform="facebook",
                profile_dir=f"/tmp/mock_profile_{t}",
                cdp_port=9221 + t,
            )
            for t in (1, 2, 3)
            for p in (1, 2, 3)
        ]

        lock = threading.Lock()
        active_total = 0
        max_active_total = 0
        active_per_profile: dict[str, int] = {}
        max_per_profile: dict[str, int] = {}

        class _MockCDP:
            def __init__(self, _ws_url: str) -> None:
                self._step = 0
                self._sent = False

            def call(self, method: str, params=None, timeout: float = 10.0):
                if method == "Runtime.evaluate":
                    return {"result": {"value": {"url": "https://www.facebook.com/reel/", "title": "", "bodyText": ""}}}
                if method == "Network.getResponseBody":
                    return {
                        "body": json.dumps({
                            "video_id": f"90000{self._step}",
                            "url": f"https://www.facebook.com/reel/90000{self._step}",
                            "play_count": 50000,
                            "owner": {"username": "creator_x"},
                            "message": {"text": "Demo #ai"},
                        }),
                        "base64Encoded": False,
                    }
                if method == "Input.dispatchKeyEvent" and (params or {}).get("type") == "keyUp":
                    self._step += 1
                    self._sent = False
                return {}

            def poll_events(self, wait_sec: float = 0.25):
                if self._sent:
                    return []
                self._sent = True
                req_id = f"req_{self._step}"
                return [
                    {
                        "method": "Network.responseReceived",
                        "params": {"requestId": req_id, "response": {"url": "https://www.facebook.com/api/graphql/"}},
                    },
                    {"method": "Network.loadingFinished", "params": {"requestId": req_id}},
                ]

            def close(self) -> None:
                pass

        def tracked_collector(ch: ChannelSpec, cfg: InflowConfig, run_dir=None):
            nonlocal active_total, max_active_total
            with lock:
                active_total += 1
                max_active_total = max(max_active_total, active_total)
            try:
                def _factory(ws_url: str):
                    with lock:
                        cur = active_per_profile.get(ch.profile_key, 0) + 1
                        active_per_profile[ch.profile_key] = cur
                        max_per_profile[ch.profile_key] = max(max_per_profile.get(ch.profile_key, 0), cur)
                    time.sleep(0.03)
                    mock = _MockCDP(ws_url)
                    orig_close = mock.close

                    def _tracked_close() -> None:
                        orig_close()
                        with lock:
                            active_per_profile[ch.profile_key] = max(0, active_per_profile.get(ch.profile_key, 1) - 1)

                    mock.close = _tracked_close  # type: ignore[method-assign]
                    return mock

                return collect_channel_inflow(
                    ch,
                    cfg,
                    run_dir=run_dir,
                    cdp_factory=_factory,
                    sleep_fn=lambda _s: time.sleep(0.005),
                )
            finally:
                with lock:
                    active_total -= 1

        with tempfile.TemporaryDirectory() as tmp:
            cfg = InflowConfig(
                channels=channels,
                target_reels=2,
                max_workers=3,
                min_dwell_sec=0.01,
                max_dwell_sec=0.01,
                channel_cooldown_sec=0.0,
                runs_dir=Path(tmp),
            )
            report = run_inflow_research(cfg, collector_fn=tracked_collector)
            self.assertEqual(report["total_channels"], 9)
            self.assertEqual(report["total_reels"], 18)
            self.assertGreaterEqual(max_active_total, 2)
            self.assertTrue(all(v == 1 for v in max_per_profile.values()))

    def test_analyze_inflow_convergence_and_drift(self) -> None:
        now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        recent = (now - timedelta(hours=6)).isoformat()
        captures = [
            {
                "channel_id": "t1_p1",
                "topic": "ai_tools",
                "platform": "facebook",
                "status": "ok",
                "reels": [
                    {
                        "video_id": "v_shared",
                        "url": "https://www.facebook.com/reel/1001",
                        "caption": "Hướng dẫn AI workflow #aibrand #automation",
                        "author_handle": "shared_creator",
                        "audio_title": "Focus Beat",
                        "hashtags": ["aibrand", "automation"],
                        "views": 120000,
                        "likes": 3000,
                        "comments": 200,
                        "shares": 400,
                        "creation_time": recent,
                    }
                ],
            },
            {
                "channel_id": "t1_p2",
                "topic": "ai_tools",
                "platform": "facebook",
                "status": "ok",
                "reels": [
                    {
                        "video_id": "v_shared",
                        "url": "https://www.facebook.com/reel/1001",
                        "caption": "Hướng dẫn AI workflow #aibrand",
                        "author_handle": "shared_creator",
                        "audio_title": "Focus Beat",
                        "hashtags": ["aibrand"],
                        "views": 120000,
                        "likes": 3000,
                        "comments": 200,
                        "shares": 400,
                        "creation_time": recent,
                    }
                ],
            },
            {
                "channel_id": "t2_p1",
                "topic": "ecommerce",
                "platform": "facebook",
                "status": "ok",
                "reels": [
                    {
                        "video_id": "v_cross",
                        "url": "https://www.facebook.com/reel/2002",
                        "caption": "Review AI tool #aibrand",
                        "author_handle": "shared_creator",
                        "audio_title": "Other Beat",
                        "hashtags": ["aibrand"],
                        "views": 80000,
                        "likes": 1500,
                        "comments": 90,
                        "shares": 100,
                        "creation_time": recent,
                    }
                ],
            },
        ]
        prev = {
            "topics": {
                "ai_tools": {
                    "top_creators": [{"name": "old_creator", "count": 2}],
                    "top_hashtags": [{"name": "oldtag", "count": 2}],
                    "top_audio": [],
                    "format_distribution": {"Tutorial / How-To": 1},
                }
            }
        }

        report = analyze_inflow(captures, previous_report=prev, now=now)
        t1 = report["topics"]["ai_tools"]
        self.assertEqual(t1["convergence"]["creators"][0]["name"], "shared_creator")
        self.assertEqual(t1["convergence"]["creators"][0]["channel_count"], 2)
        self.assertEqual(t1["top_wave_reels"][0]["video_id"], "v_shared")
        self.assertEqual(t1["top_wave_reels"][0]["content_format"], "Tutorial / How-To")
        self.assertIn("shared_creator", t1["drift"]["new_creators"])
        self.assertEqual(t1["drift"]["format_count_deltas"]["Tutorial / How-To"], 1)

        cross_creators = {c["name"] for c in report["cross_topic_convergence"]["creators"]}
        self.assertIn("shared_creator", cross_creators)

    def test_cli_from_file_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            snap_file = tmp_dir / "snapshots.json"
            snap_file.write_text(
                json.dumps([
                    {
                        "channel_id": "c1",
                        "topic": "topic_a",
                        "platform": "facebook",
                        "status": "ok",
                        "reels": [
                            {
                                "video_id": "999",
                                "url": "https://www.facebook.com/reel/999",
                                "caption": "Test #demo",
                                "views": 1000,
                            }
                        ],
                    }
                ]),
                encoding="utf-8",
            )
            out_dir = tmp_dir / "out"
            rc = inflow_main(["--from-file", str(snap_file), "--out", str(out_dir)])
            self.assertEqual(rc, 0)
            latest = json.loads((out_dir / "latest.json").read_text(encoding="utf-8"))
            self.assertEqual(latest["total_channels"], 1)
            self.assertEqual(latest["total_reels"], 1)
            run_dir = Path(latest["run_dir"])
            self.assertTrue((run_dir / "report.json").exists())
            self.assertTrue((run_dir / "report.md").exists())

    def test_min_views_and_max_followers_filter(self) -> None:
        raw_gql = json.dumps({
            "data": {
                "nodes": [
                    {
                        "video_id": "v_hit",
                        "url": "https://www.facebook.com/reel/5001",
                        "play_count": 150000,
                        "owner": {"name": "Small AI", "username": "small_ai", "followers_count": 20000},
                    },
                    {
                        "video_id": "v_big_acc",
                        "url": "https://www.facebook.com/reel/5002",
                        "play_count": 150000,
                        "owner": {"name": "Big AI", "username": "big_ai", "followers_count": 80000},
                    },
                    {
                        "video_id": "v_low_views",
                        "url": "https://www.facebook.com/reel/5003",
                        "play_count": 50000,
                        "owner": {"name": "Tiny AI", "username": "tiny_ai", "followers_count": 10000},
                    },
                ]
            }
        })
        reels = extract_reels_from_graphql(raw_gql, platform="facebook")
        self.assertEqual([r["author_followers"] for r in reels], [20000, 80000, 10000])
        report = analyze_inflow(
            [{"channel_id": "ai_p1", "topic": "ai", "platform": "facebook", "reels": reels}],
            min_views=100000,
            max_followers=50000,
        )
        self.assertEqual(report["matched_count"], 1)
        hit = report["matched_reels"][0]
        self.assertEqual(hit["video_id"], "5001")
        self.assertEqual(hit["outlier_ratio"], 7.5)
        self.assertIn("likes", hit)
        self.assertIn("comments", hit)
        self.assertIn("shares", hit)
        self.assertIn("post_date", hit)

    def test_epoch_and_dict_creation_time_parsed(self) -> None:
        now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        ts = int((now - timedelta(hours=12)).timestamp())
        report = analyze_inflow(
            [
                {
                    "channel_id": "c1",
                    "topic": "ai",
                    "platform": "facebook",
                    "reels": [
                        {"video_id": "1", "url": "https://www.facebook.com/reel/1", "views": 1000, "creation_time": ts},
                        {"video_id": "2", "url": "https://www.facebook.com/reel/2", "views": 1000, "creation_time": {"timestamp": ts}},
                    ],
                }
            ],
            now=now,
        )
        t = report["topics"]["ai"]
        self.assertEqual(t["freshness_distribution"], {"<24h": 2})
        self.assertEqual(t["top_wave_reels"][0]["post_date"], "2026-12-16")

    def test_facebook_video_feed_unit_feed_parsing_and_merge(self) -> None:
        raw = json.dumps({
            "data": {
                "viewer": {
                    "video_feed_unit_feed": {
                        "edges": [
                            {
                                "node": {
                                    "id": "bm90aWZpY2F0aW9uOjYxNTk3",
                                    "url": "https://www.facebook.com/reel/1529107345777768",
                                    "actors": [
                                        {"name": "Phim full", "id": "100079425831188", "url": "https://www.facebook.com/phimfull"}
                                    ],
                                    "message": {"text": "AI demo #aibrand"},
                                }
                            },
                            {
                                "node": {
                                    "id": "UzpfSUZTOjE6LTU2MTAx",
                                    "attachments": [{"media": {"id": "1529107345777768"}}],
                                    "feedback": {
                                        "unified_reactors": {"count": 9670},
                                        "total_comment_count": 135,
                                        "share_count_reduced": "1.2K",
                                    },
                                }
                            },
                        ]
                    }
                }
            }
        })
        reels = extract_reels_from_graphql(raw, platform="facebook")
        self.assertEqual(len(reels), 1)
        r = reels[0]
        self.assertEqual(r["video_id"], "1529107345777768")
        self.assertEqual(r["author_handle"], "phimfull")
        self.assertEqual(r["likes"], 9670)
        self.assertEqual(r["comments"], 135)
        self.assertEqual(r["shares"], 1200)

    def test_min_likes_enrich_gate(self) -> None:
        from unittest.mock import patch
        from loop.viral_analyzer.collect import enrichment

        captures = [
            {
                "channel_id": "ai_p1",
                "platform": "facebook",
                "reels": [
                    {"video_id": "101", "url": "https://www.facebook.com/reel/101", "author_url": "https://www.facebook.com/10001", "platform": "facebook", "views": 0, "likes": 600},
                    {"video_id": "102", "url": "https://www.facebook.com/reel/102", "author_url": "https://www.facebook.com/10002", "platform": "facebook", "views": 0, "likes": 500},
                    {"video_id": "103", "url": "https://www.facebook.com/reel/103", "author_url": "https://www.facebook.com/10003", "platform": "facebook", "views": 0, "likes": 400},
                ],
            }
        ]
        seen_profiles: list[str] = []

        def _fake_profile(url: str, platform: str = "facebook", **_kwargs):
            seen_profiles.append(url)
            return {"followers": 12000}

        with patch("loop.viral_analyzer.collect.enrichment.fetch_profile_meta_glasser", side_effect=_fake_profile), \
             patch("loop.viral_analyzer.collect.enrichment.fetch_item_metrics_glasser", return_value=[]):
            enrichment.enrich_items(
                captures[0]["reels"],
                stages=("glasser_profile", "glasser_metrics"),
                min_views=100000,
                max_followers=50000,
                min_likes_enrich=500,
                write_cache=False,
            )

        self.assertEqual(seen_profiles, ["https://www.facebook.com/profile.php?id=10001"])

    def test_parse_fb_reels_tab_dom_and_url(self) -> None:
        from loop.viral_analyzer.collect.enrichment import build_profile_reels_tab_url, parse_profile_reels_from_dom

        self.assertEqual(
            build_profile_reels_tab_url("facebook", "https://www.facebook.com/profile.php?id=61597571420858"),
            "https://www.facebook.com/profile.php?id=61597571420858&sk=reels_tab",
        )
        self.assertEqual(
            build_profile_reels_tab_url("facebook", "https://www.facebook.com/giupmehocai/"),
            "https://www.facebook.com/giupmehocai/reels/",
        )
        foll, vmap = parse_profile_reels_from_dom(
            "facebook",
            "Loki A\n45K followers • 0 following",
            [
                {"href": "/reel/1804911420805908/?s=fb_shorts_profile", "text": "3.5M"},
                {"href": "/reel/2794551191000838/?s=fb_shorts_profile", "text": "112K"},
            ],
        )
        self.assertEqual(foll, 45000)
        self.assertEqual(vmap, {"1804911420805908": 3500000, "2794551191000838": 112000})

    def test_cdp_first_skips_glasser_when_resolved(self) -> None:
        from unittest.mock import patch
        from loop.viral_analyzer.collect import enrichment
        from loop.viral_analyzer.research.inflow import enrich_candidates_via_cdp

        ch = ChannelSpec(channel_id="ai_p1", topic="ai", platform="facebook", profile_dir="/tmp/p1", cdp_port=9222)
        captures = [
            {
                "channel_id": "ai_p1",
                "platform": "facebook",
                "reels": [
                    {"video_id": "1804911420805908", "url": "https://www.facebook.com/reel/1804911420805908", "author_url": "https://www.facebook.com/61597571420858", "views": 0, "likes": 1200},
                    {"video_id": "9999999999999999", "url": "https://www.facebook.com/reel/9999999999999999", "author_url": "https://www.facebook.com/61500000000000", "views": 0, "likes": 800},
                ],
            }
        ]

        class _MockCDPTab:
            def __init__(self, _ws: str) -> None:
                self._cur = ""

            def call(self, method: str, params=None, timeout: float = 10.0):
                if method == "Page.navigate":
                    self._cur = (params or {}).get("url", "")
                elif method == "Runtime.evaluate" and "document.querySelectorAll" in (params or {}).get("expression", ""):
                    if "61597571420858" in self._cur:
                        return {"result": {"value": {
                            "url": self._cur,
                            "header": "Loki A\n45K followers",
                            "bodyText": "Loki A\n45K followers",
                            "links": [{"href": "/reel/1804911420805908/", "text": "3.5M"}],
                        }}}
                    return {"result": {"value": {"url": self._cur, "header": "", "bodyText": "", "links": []}}}
                return {}

            def close(self) -> None:
                pass

        cfg = InflowConfig(channels=[ch], max_workers=1)
        enrich_candidates_via_cdp(
            captures, [ch], cfg, min_views=100000, max_followers=50000, min_likes_enrich=500, cdp_factory=_MockCDPTab
        )
        self.assertEqual(captures[0]["reels"][0]["author_followers"], 45000)
        self.assertEqual(captures[0]["reels"][0]["views"], 3500000)

        glasser_profiles: list[str] = []

        def _fake_profile(url: str, platform: str = "facebook", **_kwargs):
            glasser_profiles.append(url)
            return {"followers": 10000}

        with patch("loop.viral_analyzer.collect.enrichment.fetch_profile_meta_glasser", side_effect=_fake_profile), \
             patch("loop.viral_analyzer.collect.enrichment.fetch_item_metrics_glasser", return_value=[]):
            enrichment.enrich_items(
                captures[0]["reels"],
                stages=("glasser_profile", "glasser_metrics"),
                min_views=100000,
                max_followers=50000,
                min_likes_enrich=500,
                write_cache=False,
            )

        # Only the unresolved reel's author hit Glasser; CDP-resolved reel skipped Glasser completely.
        self.assertEqual(glasser_profiles, ["https://www.facebook.com/profile.php?id=61500000000000"])

    def test_follow_pages_interaction(self) -> None:
        from loop.viral_analyzer.research.inflow import follow_pages

        channels = [
            ChannelSpec(channel_id="ai_p1", topic="ai", platform="facebook", profile_dir="/tmp/p1", cdp_port=9222),
            ChannelSpec(channel_id="ai_p2", topic="ai", platform="facebook", profile_dir="/tmp/p2", cdp_port=9223),
        ]

        class _MockFollowCDP:
            def __init__(self, _ws: str) -> None:
                self._clicked = False

            def call(self, method: str, params=None, timeout: float = 10.0):
                if method == "Input.dispatchMouseEvent" and (params or {}).get("type") == "mouseReleased":
                    self._clicked = True
                elif method == "Runtime.evaluate":
                    label = "Following" if self._clicked else "Follow"
                    return {"result": {"value": {
                        "url": "https://www.facebook.com/vutudigital",
                        "body": "Vu Tu Digital",
                        "btns": [{"aria": label, "text": label, "rect": {"left": 100, "top": 150, "width": 90, "height": 36}}],
                    }}}
                return {}

            def close(self) -> None:
                pass

        cfg = InflowConfig(channels=channels, max_workers=2)
        res = follow_pages(
            channels,
            ["https://www.facebook.com/vutudigital"],
            cfg,
            cdp_factory=_MockFollowCDP,
            sleep_fn=lambda _s: None,
        )
        self.assertEqual(len(res), 2)
        self.assertTrue(all(r["status"] == "followed" for r in res))

        # Per-channel follow_pages when target_urls is None
        per_ch = [
            ChannelSpec(channel_id="c1", topic="ai", profile_dir="/tmp/p1", cdp_port=9222, follow_pages=("https://www.facebook.com/src1",)),
            ChannelSpec(channel_id="c2", topic="ai", profile_dir="/tmp/p2", cdp_port=9223, follow_pages=("https://www.facebook.com/src2",)),
        ]
        res2 = follow_pages(per_ch, None, InflowConfig(channels=per_ch, max_workers=2), cdp_factory=_MockFollowCDP, sleep_fn=lambda _s: None)
        self.assertEqual([(r["channel_id"], r["target_url"]) for r in res2], [
            ("c1", "https://www.facebook.com/src1"),
            ("c2", "https://www.facebook.com/src2"),
        ])

    def test_like_reels_interaction(self) -> None:
        from loop.viral_analyzer.research.inflow import like_reels

        ch = ChannelSpec(channel_id="ai_p1", topic="ai", platform="facebook", profile_dir="/tmp/p1", cdp_port=9222)

        class _MockLikeCDP:
            def __init__(self, _ws: str) -> None:
                self._liked = False

            def call(self, method: str, params=None, timeout: float = 10.0):
                if method == "Input.dispatchMouseEvent" and (params or {}).get("type") == "mouseReleased":
                    self._liked = True
                elif method == "Runtime.evaluate":
                    aria = "Remove Like" if self._liked else "Like, 1.2K reactions"
                    return {"result": {"value": {
                        "url": "https://www.facebook.com/reel/12345",
                        "body": "Reel",
                        "btns": [{"aria": aria, "pressed": "true" if self._liked else None, "rect": {"left": 800, "top": 540, "width": 48, "height": 65}}],
                    }}}
                return {}

            def close(self) -> None:
                pass

        res = like_reels(
            [ch],
            {"ai_p1": ["https://www.facebook.com/reel/12345"]},
            InflowConfig(channels=[ch], max_workers=1),
            cdp_factory=_MockLikeCDP,
            sleep_fn=lambda _s: None,
        )
        self.assertEqual(res, [{"channel_id": "ai_p1", "reel_url": "https://www.facebook.com/reel/12345", "status": "liked"}])


if __name__ == "__main__":
    unittest.main()
