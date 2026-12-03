"""End-to-end critical path test and stage-latency benchmark for the Brand Scout funnel.

Run as pytest:
    uv run pytest backend/tests/test_critical_path_bench.py -v -s

Run as standalone benchmark:
    uv run python backend/tests/test_critical_path_bench.py
"""

from __future__ import annotations

import io
import json
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest import mock

WORKSPACE = Path(__file__).resolve().parents[2]
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))


def _norm_kw(keyword: str) -> str:
    return re.sub(r"\s+", " ", (keyword or "")).strip().lower()


def _make_post_handler(server_mod: Any, path: str, body: Dict[str, Any], headers: Dict[str, str]):
    raw = json.dumps(body).encode("utf-8")

    class FakeHandler(server_mod.Handler):
        def __init__(self) -> None:
            self.command = "POST"
            self.path = path
            self.headers = {
                "Content-Type": "application/json",
                "Content-Length": str(len(raw)),
                **headers,
            }
            self.rfile = io.BytesIO(raw)
            self.wfile = io.BytesIO()
            self.client_address = ("127.0.0.1", 12345)
            self.response_status = None
            self.response_headers: Dict[str, str] = {}

        def send_response(self, code: int, message: str | None = None) -> None:
            self.response_status = code

        def send_header(self, keyword: str, value: str) -> None:
            self.response_headers[keyword.lower()] = value

        def end_headers(self) -> None:
            pass

    return FakeHandler()


def run_critical_path_benchmark(
    *,
    num_creators: int = 12,
    qwen_ms: float = 80.0,
    glasser_ms: float = 35.0,
    html_ms: float = 45.0,
    acp_batch_ms: float = 110.0,
    creator_link_mode: bool = False,
) -> Dict[str, Any]:
    """Run the Brand Scout -> Brand Analysis -> Guest Swipe -> Claim critical path (cold + warm).

    Latencies are scaled proportionally (e.g. 1:25 vs real-world seconds) so the benchmark
    executes quickly while preserving exact serial/parallel stage ratios and concurrency behavior.
    """
    from backend import server
    from backend.social_profiles import PROFILE_STORE
    from backend.user_profile import USER_PROFILE_STORE
    from tools.loop.viral_analyzer import cache, runtime
    from tools.loop.viral_analyzer.keyword_research import pipeline as kw_pipeline
    from tools.loop.viral_analyzer.profile_research import collect as prof_collect
    from tools.loop.agent import cloud as cloud_mod

    # In-memory cache backing store to measure cold vs warm creator cache impact
    mem_followers: Dict[str, int] = {}
    mem_top_videos: Dict[str, List[Dict[str, Any]]] = {}
    mem_relevance: Dict[Tuple[str, str], Dict[str, str]] = {}
    server._BRAND_SCOUT_CACHE.clear()
    from tools.loop.viral_analyzer.keyword_research import collect as kw_collect
    kw_collect._OEMBED_CACHE.clear()

    def _sleep(ms: float) -> None:
        if ms > 0:
            time.sleep(ms / 1000.0)

    def fake_qwen(prompt: str, **_kwargs: Any) -> Dict[str, Any]:
        _sleep(qwen_ms)
        if creator_link_mode:
            reply = json.dumps({
                "focus": "chăm sóc da dầu",
                "keywords": ["trị mụn ẩn", "sữa rửa mặt dịu nhẹ", "skincare da dầu"],
            })
        else:
            reply = json.dumps({"keywords": ["trị mụn ẩn", "sữa rửa mặt dịu nhẹ", "skincare da dầu"]})
        return {"model": "qwen-plus", "reply": reply}

    def fake_profile_reels(*_args: Any, **_kwargs: Any) -> List[Dict[str, Any]]:
        _sleep(glasser_ms)
        return [
            {"title": "Cách trị mụn ẩn cho da dầu"},
            {"title": "Review sữa rửa mặt dịu nhẹ"},
        ]

    glasser_calls: Dict[str, int] = {"hashtag": 0, "search": 0}

    def fake_glasser(provider: str, endpoint: str, version: int, payload: Dict[str, Any], *_a: Any, **_k: Any):
        _sleep(glasser_ms)
        if provider == "tikhub":
            glasser_calls["hashtag"] += 1
            if "tiktok" in endpoint:
                return {
                    "data": {
                        "challenge_list": [
                            {"challenge_info": {"cha_name": "chamsocdadau", "view_count": 450_000, "user_count": 900}},
                            {"challenge_info": {"cha_name": "skincaredadau", "view_count": 320_000, "user_count": 600}},
                        ]
                    }
                }, "glasser_api", None
            return {"data": {"items": [{"name": "chamsocdadau", "media_count": 30_000}]}}, "glasser_api", None

        glasser_calls["search"] += 1
        if provider == "scrapecreators" and "youtube" in endpoint:
            vids = [
                {
                    "id": f"yt{i:09d}",
                    "title": f"Skincare video {i}",
                    "url": f"https://www.youtube.com/watch?v=yt{i:09d}",
                    "viewCountInt": 50_000 - i * 1000,
                    "channel": {"title": f"Creator {i}", "url": f"https://www.youtube.com/@creator_{i}"},
                }
                for i in range(num_creators)
            ]
            return {"videos": vids}, "glasser_api", None
        if provider == "serper" and endpoint == "/videos":
            return {"videos": [{"title": "Google vid", "link": "https://www.youtube.com/watch?v=yt000000000", "channel": "Creator 0"}]}, "glasser_api", None
        return {}, "glasser_api", None

    html_fetches = {"count": 0, "oembed": 0}

    class FakeResp:
        def __init__(self, url: str) -> None:
            self._url = url

        def __enter__(self):
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

        def read(self, _n: int = -1) -> bytes:
            _sleep(html_ms)
            if "youtube.com/oembed" in self._url:
                html_fetches["oembed"] += 1
                return b'{"author_url":"https://www.youtube.com/@creator_0"}'
            html_fetches["count"] += 1
            return (
                b'"metadataParts":[{"text":{"content":"120K subscribers"}}]'
                b'{"videoId":"vid00000001"}{"videoId":"vid00000002"}{"videoId":"vid00000003"}'
            )

    acp_batches = {"count": 0}

    def fake_acp(prompt: str) -> str:
        _sleep(acp_batch_ms)
        acp_batches["count"] += 1
        out: Dict[str, Dict[str, str]] = {}
        for i in range(num_creators):
            u = f"https://www.youtube.com/@creator_{i}"
            if u in prompt:
                out[u] = {"relevance": "direct", "why_relevant": f"Covers skincare ({i})"}
        return json.dumps(out)

    def _run_one_pass(pass_name: str) -> Dict[str, Any]:
        stages: Dict[str, float] = {}
        glasser_calls["hashtag"] = 0
        glasser_calls["search"] = 0
        html_fetches["count"] = 0
        html_fetches["oembed"] = 0
        acp_batches["count"] = 0

        # Stage 1: Brand Scout (keyword or creator link -> Qwen)
        t0 = time.perf_counter()
        seed_input = "https://www.tiktok.com/@drskincare" if creator_link_mode else "chăm sóc da dầu"
        with (
            mock.patch.object(prof_collect, "fetch_target_reels", side_effect=fake_profile_reels),
            mock.patch.object(cloud_mod, "qwen_chat_completion", side_effect=fake_qwen),
        ):
            h_scout = _make_post_handler(
                server,
                "/api/brand-scout",
                {"focus": seed_input, "language": "vi"},
                {"X-Client-Id": "bench-client-1234"},
            )
            h_scout.do_POST()
        stages["1_brand_scout_ms"] = (time.perf_counter() - t0) * 1000.0
        scout_payload = json.loads(h_scout.wfile.getvalue().decode("utf-8"))
        assert h_scout.response_status == 200 and scout_payload["ok"]
        resolved_focus = scout_payload["focus"]
        expanded_keywords = scout_payload["keywords"]

        # Wrap internal stages of run_viral_video_search to capture exact per-stage wall ms
        orig_ht = kw_pipeline.hashtag_research.run_hashtag_research
        orig_fol = kw_pipeline._enrich_creator_followers
        orig_vid = kw_pipeline.collect._enrich_creator_top_videos
        orig_rel = kw_pipeline.collect.analyze_creator_relevance

        def timed_ht(*a: Any, **k: Any):
            s = time.perf_counter()
            r = orig_ht(*a, **k)
            stages["2_hashtag_discovery_ms"] = (time.perf_counter() - s) * 1000.0
            return r

        def timed_fol(*a: Any, **k: Any):
            s = time.perf_counter()
            r = orig_fol(*a, **k)
            stages["4a_enrich_followers_ms"] = (time.perf_counter() - s) * 1000.0
            return r

        def timed_vid(*a: Any, **k: Any):
            s = time.perf_counter()
            r = orig_vid(*a, **k)
            stages["4b_enrich_3_images_ms"] = stages.get("4b_enrich_3_images_ms", 0.0) + (time.perf_counter() - s) * 1000.0
            return r

        def timed_rel(*a: Any, **k: Any):
            s = time.perf_counter()
            r = orig_rel(*a, **k)
            stages["5_acp_relevance_total_ms"] = stages.get("5_acp_relevance_total_ms", 0.0) + (time.perf_counter() - s) * 1000.0
            return r

        first_creators_ms: List[float] = []
        search_start = time.perf_counter()

        def on_progress(partial: Dict[str, Any]) -> None:
            if partial.get("creators") and not first_creators_ms:
                first_creators_ms.append((time.perf_counter() - search_start) * 1000.0)

        ctx = runtime.EngineContext(agent_runner=fake_acp)
        with (
            tempfile.TemporaryDirectory(prefix=f"cp-bench-{pass_name}-") as tmpdir,
            mock.patch.object(kw_pipeline, "_glasser_run_json", side_effect=fake_glasser),
            mock.patch.object(kw_pipeline.hashtag_research, "run_hashtag_research", side_effect=timed_ht),
            mock.patch.object(kw_pipeline, "_enrich_creator_followers", side_effect=timed_fol),
            mock.patch.object(kw_pipeline.collect, "_enrich_creator_top_videos", side_effect=timed_vid),
            mock.patch.object(kw_pipeline.collect, "analyze_creator_relevance", side_effect=timed_rel),
            mock.patch.object(cache, "read_cached_followers", side_effect=lambda urls, **_k: {u: mem_followers[u] for u in urls if u in mem_followers}),
            mock.patch.object(cache, "write_cached_followers", side_effect=lambda entries: [mem_followers.__setitem__(u, c) for u, c in entries]),
            mock.patch.object(cache, "read_cached_creator_top_videos", side_effect=lambda urls, **_k: {u: list(mem_top_videos[u]) for u in urls if u in mem_top_videos}),
            mock.patch.object(cache, "write_cached_creator_top_videos", side_effect=lambda entries: [mem_top_videos.__setitem__(u, list(v)) for u, v in entries]),
            mock.patch.object(
                cache,
                "read_cached_creator_relevance",
                side_effect=lambda kw, urls, **_k: {u: dict(mem_relevance[(_norm_kw(kw), u)]) for u in urls if (_norm_kw(kw), u) in mem_relevance},
            ),
            mock.patch.object(
                cache,
                "write_cached_creator_relevance",
                side_effect=lambda kw, entries: [mem_relevance.__setitem__((_norm_kw(kw), u), {"relevance": r, "why_relevant": w}) for u, r, w in entries],
            ),
            mock.patch("urllib.request.urlopen", side_effect=lambda req, **_k: FakeResp(getattr(req, "full_url", str(req)))),
        ):
            kw_res = kw_pipeline.run_viral_video_search(
                resolved_focus,
                Path(tmpdir),
                queries=[resolved_focus, *expanded_keywords],
                on_progress=on_progress,
                ctx=ctx,
            )

        kw_total_ms = (time.perf_counter() - search_start) * 1000.0
        stages["3_platform_search_fanout_ms"] = max(
            0.0,
            kw_total_ms
            - stages.get("2_hashtag_discovery_ms", 0.0)
            - stages.get("4a_enrich_followers_ms", 0.0)
            - stages.get("4b_enrich_3_images_ms", 0.0)
            - stages.get("5_acp_relevance_total_ms", 0.0),
        )

        # Stage 6: Guest swipe like -> temp user + claim on login
        t_swipe = time.perf_counter()
        temp_id = f"user-{int(time.time() * 1000)}"
        with (
            mock.patch.object(USER_PROFILE_STORE, "save_profile", return_value={"user_id": temp_id}),
            mock.patch.object(PROFILE_STORE, "add_profile", return_value={"name": resolved_focus}),
            mock.patch.object(PROFILE_STORE, "list_topics", return_value=[]),
            mock.patch.object(USER_PROFILE_STORE, "claim_temp_profile", return_value={"user_id": "real_u1", "brand": {}}),
            mock.patch.object(PROFILE_STORE, "claim_temp_topics", return_value=1),
        ):
            h_prof = _make_post_handler(server, "/api/user/profile", {"brand": {"liked_brands": kw_res["creators"][:1]}}, {"X-Temp-User-Id": temp_id})
            h_prof.do_POST()
            h_top = _make_post_handler(server, "/api/sources/topics", {"topic": resolved_focus, "url": kw_res["creators"][0]["url"], "channel_name": kw_res["creators"][0]["name"]}, {"X-Temp-User-Id": temp_id})
            h_top.do_POST()
            h_claim = _make_post_handler(server, "/api/temp-user/claim", {"temp_user_id": temp_id}, {"X-User-Id": "real_u1"})
            h_claim.do_POST()
        stages["6_guest_swipe_and_claim_ms"] = (time.perf_counter() - t_swipe) * 1000.0
        assert h_prof.response_status == 200 and h_top.response_status == 200 and h_claim.response_status == 200

        ttfc_ms = stages["1_brand_scout_ms"] + (first_creators_ms[0] if first_creators_ms else kw_total_ms)
        total_ms = stages["1_brand_scout_ms"] + kw_total_ms + stages["6_guest_swipe_and_claim_ms"]
        return {
            "pass": pass_name,
            "stages_ms": stages,
            "ttfc_ms": ttfc_ms,
            "total_ms": total_ms,
            "creators": len(kw_res["creators"]),
            "queries": len(kw_res["queries"]),
            "hashtags": len(kw_res.get("hashtags", [])),
            "glasser_calls": dict(glasser_calls),
            "html_fetches": html_fetches["count"],
            "oembed_fetches": html_fetches["oembed"],
            "acp_batches": acp_batches["count"],
        }

    cold = _run_one_pass("cold")
    warm = _run_one_pass("warm")
    return {"cold": cold, "warm": warm}


def format_report(report: Dict[str, Any]) -> str:
    cold, warm = report["cold"], report["warm"]
    lines = [
        f"\nCritical Path Benchmark (creators={cold['creators']}, queries={cold['queries']}, hashtags={cold['hashtags']})",
        f"{'Stage':<30} {'Cold (ms)':>10} {'% Cold':>8} {'Warm (ms)':>10} {'Speedup':>9}",
        "-" * 72,
    ]
    for key in sorted(cold["stages_ms"]):
        c_ms = cold["stages_ms"][key]
        w_ms = warm["stages_ms"].get(key, 0.0)
        pct = (c_ms / cold["total_ms"] * 100.0) if cold["total_ms"] else 0.0
        sp = f"{c_ms / w_ms:.1f}x" if w_ms > 0.1 else "∞ (cached)"
        lines.append(f"{key:<30} {c_ms:>10.1f} {pct:>7.1f}% {w_ms:>10.1f} {sp:>9}")
    lines.append("-" * 72)
    lines.append(f"{'TTFC (Time to first 5 cards)':<30} {cold['ttfc_ms']:>10.1f} {'':>8} {warm['ttfc_ms']:>10.1f} {cold['ttfc_ms'] / max(warm['ttfc_ms'], 0.1):>8.2f}x")
    lines.append(f"{'Total end-to-end wall time':<30} {cold['total_ms']:>10.1f} {'100.0%':>8} {warm['total_ms']:>10.1f} {cold['total_ms'] / max(warm['total_ms'], 0.1):>8.2f}x")
    lines.append(
        f"Calls (cold -> warm): glasser_ht={cold['glasser_calls']['hashtag']}->{warm['glasser_calls']['hashtag']}, "
        f"glasser_search={cold['glasser_calls']['search']}->{warm['glasser_calls']['search']}, "
        f"html={cold['html_fetches']}->{warm['html_fetches']}, "
        f"oembed={cold['oembed_fetches']}->{warm['oembed_fetches']}, "
        f"acp_batches={cold['acp_batches']}->{warm['acp_batches']}"
    )
    return "\n".join(lines)


class CriticalPathBenchmarkTests(unittest.TestCase):
    def test_keyword_critical_path_cold_vs_warm(self) -> None:
        report = run_critical_path_benchmark(
            num_creators=12,
            qwen_ms=20.0,
            glasser_ms=10.0,
            html_ms=12.0,
            acp_batch_ms=25.0,
            creator_link_mode=False,
        )
        cold, warm = report["cold"], report["warm"]
        self.assertEqual(cold["creators"], 12)
        self.assertGreaterEqual(cold["hashtags"], 1)
        self.assertGreater(cold["html_fetches"], 0)
        self.assertGreater(cold["acp_batches"], 0)
        self.assertEqual(warm["html_fetches"], 0)
        self.assertEqual(warm["acp_batches"], 0)
        self.assertLess(warm["ttfc_ms"], cold["ttfc_ms"])
        self.assertLess(warm["total_ms"], cold["total_ms"])

    def test_creator_link_critical_path(self) -> None:
        report = run_critical_path_benchmark(
            num_creators=6,
            qwen_ms=15.0,
            glasser_ms=8.0,
            html_ms=10.0,
            acp_batch_ms=20.0,
            creator_link_mode=True,
        )
        self.assertEqual(report["cold"]["creators"], 6)
        self.assertEqual(report["warm"]["html_fetches"], 0)
        self.assertEqual(report["warm"]["acp_batches"], 0)


if __name__ == "__main__":
    print(format_report(run_critical_path_benchmark(creator_link_mode=False)))
    print(format_report(run_critical_path_benchmark(creator_link_mode=True)))
