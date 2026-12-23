"""Zero-dependency research insights dashboard server (Python stdlib)."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
WEB_DIR = Path(__file__).resolve().parent
for _p in (str(REPO_ROOT), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _read_json_safe(path: Path) -> Optional[Dict[str, Any]]:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return None


def collect_research_data(
    repo_root: Path = REPO_ROOT,
    run_id: Optional[str] = None,
    trend_run_id: Optional[str] = None,
    content_run_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Discover and load inflow, outlier-topic/creators, and outlier-profile research JSONs."""
    local_dir = repo_root / "local"
    research_db = local_dir / "research_db"
    runs_dir = research_db / "inflow_research" / "runs"
    if not runs_dir.is_dir():
        runs_dir = local_dir / "inflow_research" / "runs"
    inflow_runs: List[Dict[str, Any]] = []
    run_paths: Dict[str, Path] = {}

    if runs_dir.is_dir():
        for entry in sorted(runs_dir.iterdir(), key=lambda p: p.name, reverse=True):
            rep = entry / "report.json"
            if not entry.is_dir() or not rep.is_file():
                continue
            data = _read_json_safe(rep)
            if not data:
                continue
            rid = entry.name
            run_paths[rid] = rep
            inflow_runs.append({
                "id": rid,
                "path": str(rep.relative_to(repo_root)),
                "generated_at": data.get("generated_at"),
                "total_reels": data.get("total_reels") or 0,
                "matched_count": data.get("matched_count") or 0,
            })

    factory_latest = local_dir / "factory" / "research" / "latest.json"
    if factory_latest.is_file():
        fdata = _read_json_safe(factory_latest)
        if fdata:
            run_paths["factory-latest"] = factory_latest
            inflow_runs.append({
                "id": "factory-latest",
                "path": str(factory_latest.relative_to(repo_root)),
                "generated_at": fdata.get("generated_at"),
                "total_reels": fdata.get("total_reels") or 0,
                "matched_count": fdata.get("matched_count") or 0,
            })

    inflow_payload: Optional[Dict[str, Any]] = None
    inflow_source: Optional[str] = None
    if run_id and run_id in run_paths:
        inflow_payload = _read_json_safe(run_paths[run_id])
        inflow_source = str(run_paths[run_id].relative_to(repo_root))
    else:
        latest_inflow = runs_dir / "latest.json"
        if latest_inflow.is_file():
            inflow_payload = _read_json_safe(latest_inflow)
            if inflow_payload:
                inflow_source = str(latest_inflow.relative_to(repo_root))
        if inflow_payload is None and inflow_runs:
            first_id = inflow_runs[0]["id"]
            inflow_payload = _read_json_safe(run_paths[first_id])
            inflow_source = inflow_runs[0]["path"]

    outlier_db_dir = research_db / "outlier_research"
    pipeline_files = sorted((local_dir / "app-runs").glob("pipeline_*/latest.json"))
    outlier_topic: Optional[Dict[str, Any]] = None
    outlier_topic_source: Optional[str] = None

    if pipeline_files:
        posts: List[Dict[str, Any]] = []
        watchlist: List[Dict[str, Any]] = []
        seen_urls: set[str] = set()
        seen_creators: set[str] = set()
        used_paths: List[str] = []

        for p_latest in pipeline_files:
            pdata = _read_json_safe(p_latest)
            if not pdata:
                continue
            used_paths.append(str(p_latest.relative_to(repo_root)))
            creator_source: Dict[str, str] = {}
            default_page_id = "ai_page_1" if "page_1" in p_latest.parent.name else ""
            default_line = "clipping" if "page_1" in p_latest.parent.name else ""
            for c in pdata.get("creators") or []:
                if not isinstance(c, dict):
                    continue
                ch = str(c.get("handle") or "").strip()
                chk = ch.lower().lstrip("@")
                if chk and c.get("source"):
                    creator_source[chk] = str(c["source"])
                if not default_page_id and c.get("page_id"):
                    default_page_id = str(c["page_id"])
                if not default_line and c.get("content_line"):
                    default_line = str(c["content_line"])
                ckey = f"{str(c.get('platform') or '').lower()}:{chk}"
                if chk and ckey not in seen_creators:
                    seen_creators.add(ckey)
                    watchlist.append(c)

            for it in pdata.get("items") or []:
                if not isinstance(it, dict):
                    continue
                url = str(it.get("url") or "").strip()
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                h = str(it.get("handle") or "").strip()
                hk = h.lower().lstrip("@")
                raw_src = str(it.get("source") or "")
                disc = creator_source.get(hk) or (
                    raw_src if raw_src not in {"", "content_48h", "content_7d", "channel", "outlier"} else "saved"
                )
                posts.append({
                    "url": url,
                    "handle": h or "unknown",
                    "platform": str(it.get("platform") or "").capitalize(),
                    "title": str(it.get("title") or ""),
                    "views": int(it.get("views") or 0),
                    "followers": it.get("followers"),
                    "median_views": it.get("median_views"),
                    "outlier_ratio": it.get("outlier_ratio"),
                    "is_outlier": bool(it.get("is_outlier", False)),
                    "format": str(it.get("format") or "General"),
                    "shares": int(it.get("shares") or 0),
                    "likes": it.get("likes"),
                    "comments": it.get("comments"),
                    "date": str(it.get("published_at") or "")[:10],
                    "page_id": default_page_id,
                    "content_line": default_line,
                    "discovery_mode": disc,
                    "transcript": str(it.get("transcript") or ""),
                })

        if posts or watchlist:
            outlier_topic = {
                "posts": posts,
                "watchlist": watchlist,
                "stats": {
                    "posts": len(posts),
                    "outliers_3x": sum(1 for p in posts if p["is_outlier"]),
                    "watchlist": len(watchlist),
                },
            }
            outlier_topic_source = ", ".join(used_paths)

    if outlier_topic is None:
        raise FileNotFoundError(
            f"No pipeline research output found at {local_dir / 'app-runs' / 'pipeline_*' / 'latest.json'}"
        )

    outlier_reports: List[str] = []
    if outlier_db_dir.is_dir():
        outlier_reports.extend(
            str(p.relative_to(repo_root))
            for p in sorted((outlier_db_dir / "runs").glob("*/report.json"), reverse=True)
            if p.is_file()
        )
    if local_dir.is_dir():
        outlier_reports.extend(
            str(p.relative_to(repo_root))
            for p in sorted(local_dir.glob("outlier_*report*.json"))
            if p.is_file()
        )

    outlier_profile_path = outlier_db_dir / "profile_latest.json"
    outlier_profile = _read_json_safe(outlier_profile_path)
    if outlier_profile is None:
        outlier_profile_path = local_dir / "outlier_profile_report.json"
        outlier_profile = _read_json_safe(outlier_profile_path)

    creators_db_path = outlier_db_dir / "creators.json"
    creators_raw = _read_json_safe(creators_db_path)
    creators_db = None
    if creators_raw and isinstance(creators_raw.get("content_lines"), dict):
        creators_db = {
            "path": str(creators_db_path.relative_to(repo_root)),
            "updated_at": creators_raw.get("updated_at"),
            "content_lines": {
                k: {
                    "label": v.get("label") or k,
                    "page_id": v.get("page_id") or "",
                    "strategy": v.get("strategy") or k,
                    "geo": v.get("geo") or "",
                    "creator_count": len(v.get("creators") or []),
                }
                for k, v in creators_raw["content_lines"].items()
                if isinstance(v, dict)
            },
        }

    from factory.research import load_page_strategies

    pages = load_page_strategies(repo_root)
    pages_path = research_db / "pages.json"

    celebrity_path = research_db / "celebrity_research" / "latest.json"
    celebrity_payload = _read_json_safe(celebrity_path)
    progress_payload = _read_json_safe(research_db / "pipeline_progress.json")

    kt_dir = research_db / "keyword_trend_7d"
    kt_runs_dir = kt_dir / "runs"
    kt_runs: List[Dict[str, Any]] = []
    kt_paths: Dict[str, Path] = {}
    if kt_runs_dir.is_dir():
        for entry in sorted(kt_runs_dir.glob("*.json"), key=lambda p: p.name, reverse=True):
            data = _read_json_safe(entry)
            if not data:
                continue
            rid = entry.stem
            kt_paths[rid] = entry
            kt_runs.append({
                "id": rid,
                "path": str(entry.relative_to(repo_root)),
                "generated_at": data.get("generated_at"),
                "seed_keyword": data.get("seed_keyword") or "",
                "geo": data.get("geo") or "VN",
                "timeframe": data.get("timeframe") or "7d",
                "engine": data.get("engine") or "both",
                "rounds_run": data.get("rounds_run") or 0,
                "evaluated_count": len(data.get("evaluated") or []),
                "rejected_count": len(data.get("rejected") or []),
                "trendy_keywords": data.get("trendy_keywords") or [],
            })

    kt_payload: Optional[Dict[str, Any]] = None
    kt_source: Optional[str] = None
    if trend_run_id and trend_run_id in kt_paths:
        kt_payload = _read_json_safe(kt_paths[trend_run_id])
        kt_source = str(kt_paths[trend_run_id].relative_to(repo_root))
    elif kt_runs:
        first_kt = kt_runs[0]["id"]
        kt_payload = _read_json_safe(kt_paths[first_kt])
        kt_source = kt_runs[0]["path"]
    elif (kt_dir / "latest.json").is_file():
        kt_payload = _read_json_safe(kt_dir / "latest.json")
        if kt_payload:
            kt_source = str((kt_dir / "latest.json").relative_to(repo_root))

    ks_dir = research_db / "keyword_seed_7d"
    ks_runs_dir = ks_dir / "runs"
    ks_runs: List[Dict[str, Any]] = []
    ks_paths: Dict[str, Path] = {}
    if ks_runs_dir.is_dir():
        for entry in sorted(ks_runs_dir.glob("*.json"), key=lambda p: p.name, reverse=True):
            data = _read_json_safe(entry)
            if not data:
                continue
            rid = entry.stem
            ks_paths[rid] = entry
            ks_runs.append({
                "id": rid,
                "path": str(entry.relative_to(repo_root)),
                "generated_at": data.get("generated_at"),
                "geo": data.get("geo") or "VN",
                "count": len(data.get("keywords") or []),
                "google_count": len((data.get("by_platform") or {}).get("google") or []),
                "tiktok_count": len((data.get("by_platform") or {}).get("tiktok") or []),
            })
    ks_payload: Optional[Dict[str, Any]] = None
    ks_source: Optional[str] = None
    if ks_runs:
        ks_payload = _read_json_safe(ks_paths[ks_runs[0]["id"]])
        ks_source = ks_runs[0]["path"]
    elif (ks_dir / "latest.json").is_file():
        ks_payload = _read_json_safe(ks_dir / "latest.json")
        if ks_payload:
            ks_source = str((ks_dir / "latest.json").relative_to(repo_root))

    try:
        from loop.viral_analyzer.research.keyword_seed_7d.config import CATEGORY_PRESETS
        ks_categories = sorted(CATEGORY_PRESETS.keys())
    except Exception:
        ks_categories = []

    kc_dir = local_dir / "keyword-search"
    kc_runs: List[Dict[str, Any]] = []
    kc_paths: Dict[str, Path] = {}
    if kc_dir.is_dir():
        kc_files = sorted(kc_dir.glob("*/results.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for entry in kc_files:
            data = _read_json_safe(entry)
            if not data:
                continue
            rid = entry.parent.name
            kc_paths[rid] = entry
            reels = data.get("reels") or []
            plat_counts: Dict[str, int] = {}
            for r in reels:
                p = str((r or {}).get("platform") or "unknown").lower()
                plat_counts[p] = plat_counts.get(p, 0) + 1
            queries = data.get("queries") or []
            orig_kw = next(
                (str(q.get("text") or "") for q in queries if isinstance(q, dict) and q.get("kind") == "original"),
                rid,
            )
            kc_runs.append({
                "id": rid,
                "path": str(entry.relative_to(repo_root)),
                "keyword": orig_kw or rid,
                "total": len(reels),
                "platforms": plat_counts,
            })

    kc_payload: Optional[Dict[str, Any]] = None
    kc_source: Optional[str] = None
    selected_content_run_id = content_run_id if (content_run_id and content_run_id in kc_paths) else (kc_runs[0]["id"] if kc_runs else None)
    if selected_content_run_id:
        kc_payload = _read_json_safe(kc_paths[selected_content_run_id])
        if kc_payload is not None:
            kc_source = str(kc_paths[selected_content_run_id].relative_to(repo_root))

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "selected_run_id": run_id or (inflow_runs[0]["id"] if inflow_runs else None),
        "selected_trend_run_id": trend_run_id or (kt_runs[0]["id"] if kt_runs else None),
        "selected_content_run_id": selected_content_run_id,
        "pages": pages,
        "inflow_runs": inflow_runs,
        "inflow": inflow_payload,
        "keyword_trend_runs": kt_runs,
        "keyword_trend_7d": kt_payload,
        "keyword_content_runs": kc_runs,
        "keyword_content": kc_payload,
        "keyword_seed_runs": ks_runs,
        "keyword_seed_7d": ks_payload,
        "keyword_seed_categories": ks_categories,
        "outlier_topic": outlier_topic,
        "outlier_profile": outlier_profile,
        "celebrity_research": celebrity_payload,
        "pipeline_progress": progress_payload,
        "outlier_reports": outlier_reports,
        "creators_db": creators_db,
        "sources": {
            "pages": str(pages_path.relative_to(repo_root)) if pages_path.is_file() else None,
            "inflow": inflow_source,
            "keyword_trend_7d": kt_source,
            "keyword_content": kc_source,
            "keyword_seed_7d": ks_source,
            "outlier_topic": outlier_topic_source,
            "outlier_profile": str(outlier_profile_path.relative_to(repo_root)) if outlier_profile else None,
            "celebrity_research": str(celebrity_path.relative_to(repo_root)) if celebrity_payload else None,
            "creators_db": creators_db["path"] if creators_db else None,
        },
    }


def make_handler(repo_root: Path = REPO_ROOT, web_dir: Path = WEB_DIR) -> type[BaseHTTPRequestHandler]:
    class ResearchHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def handle(self) -> None:
            try:
                super().handle()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def end_headers(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, HEAD, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "*")
            super().end_headers()

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_HEAD(self) -> None:
            self._route(send_body=False)

        def do_GET(self) -> None:
            self._route(send_body=True)

        def _read_json_body(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 65536))
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}

        def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(status, "application/json; charset=utf-8", body, True)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                body = self._read_json_body()
            except ValueError:
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return

            if path == "/api/keyword-seed":
                raw_cats = body.get("categories")
                if isinstance(raw_cats, list):
                    cats = list(dict.fromkeys(str(c).strip().lower() for c in raw_cats if str(c).strip()))
                else:
                    single = str(body.get("category") or "").strip().lower()
                    cats = [single] if single else []
                geo = str(body.get("geo") or "VN").strip().upper() or "VN"
                seed_dir = repo_root / "local" / "research_db" / "keyword_seed_7d"
                try:
                    from concurrent.futures import ThreadPoolExecutor
                    from loop.viral_analyzer.research.keyword_seed_7d import (
                        _interleave_unique,
                        run_keyword_seed_7d,
                    )
                    if len(cats) <= 1:
                        res = run_keyword_seed_7d(
                            geo=geo,
                            category=cats[0] if cats else None,
                            run_dir=seed_dir,
                            save_run=True,
                        )
                        self._send_json(200 if res.get("ok") else 502, res)
                        return

                    with ThreadPoolExecutor(max_workers=min(4, len(cats))) as pool:
                        results = list(pool.map(
                            lambda c: run_keyword_seed_7d(geo=geo, category=c, run_dir=seed_dir, save_run=True),
                            cats,
                        ))
                    g_items: List[Dict[str, Any]] = []
                    t_items: List[Dict[str, Any]] = []
                    seen_g: set[str] = set()
                    seen_t: set[str] = set()
                    errors: List[str] = []
                    for cat, r in zip(cats, results):
                        for it in (r.get("items") or {}).get("google") or []:
                            k = str(it.get("keyword") or "").strip().lower()
                            if k and k not in seen_g:
                                seen_g.add(k)
                                g_items.append({**it, "category": cat})
                        for it in (r.get("items") or {}).get("tiktok") or []:
                            k = str(it.get("keyword") or "").strip().lower()
                            if k and k not in seen_t:
                                seen_t.add(k)
                                t_items.append({**it, "category": cat})
                        errors.extend(f"[{cat}] {e}" for e in (r.get("errors") or []))
                    keywords = _interleave_unique(g_items, t_items)
                    now_dt = datetime.now(timezone.utc)
                    combined = {
                        "ok": bool(keywords),
                        "run_id": results[-1].get("run_id") or f"{now_dt.strftime('%Y%m%dT%H%M%SZ')}_{geo.lower()}",
                        "generated_at": now_dt.isoformat(),
                        "geo": geo,
                        "categories": cats,
                        "keywords": keywords,
                        "by_platform": {
                            "google": [x["keyword"] for x in g_items],
                            "tiktok": [x["keyword"] for x in t_items],
                        },
                        "items": {"google": g_items, "tiktok": t_items},
                        "errors": errors,
                    }
                    self._send_json(200 if combined["ok"] else 502, combined)
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error": str(exc)})
                return

            if path == "/api/keyword-trend":
                keyword = str(body.get("keyword") or "").strip()
                geo = str(body.get("geo") or "VN").strip().upper() or "VN"
                if not keyword:
                    self._send_json(400, {"ok": False, "error": "keyword is required"})
                    return
                try:
                    from loop.viral_analyzer.research.keyword_trend_7d import run_keyword_trend_7d
                    res = run_keyword_trend_7d(
                        keyword,
                        geo=geo,
                        run_dir=repo_root / "local" / "research_db" / "keyword_trend_7d",
                        save_run=True,
                    )
                    self._send_json(200 if res.get("ok") else 502, res)
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error": str(exc)})
                return

            self._send_json(404, {"error": "not_found"})

        def _send_bytes(self, status: int, content_type: str, body: bytes, send_body: bool) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            if send_body:
                self.wfile.write(body)

        def _route(self, send_body: bool) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path in ("/", "/index.html"):
                html_path = web_dir / "index.html"
                if not html_path.is_file():
                    self._send_bytes(404, "text/plain; charset=utf-8", b"index.html not found", send_body)
                    return
                self._send_bytes(200, "text/html; charset=utf-8", html_path.read_bytes(), send_body)
                return

            if path == "/api/progress":
                prog = _read_json_safe(repo_root / "local" / "research_db" / "pipeline_progress.json") or {
                    "status": "idle",
                    "stages": [],
                }
                body = json.dumps(prog, ensure_ascii=False).encode("utf-8")
                self._send_bytes(200, "application/json; charset=utf-8", body, send_body)
                return

            if path == "/api/research":
                qs = parse_qs(parsed.query)
                run_id = (qs.get("run") or [None])[0]
                trend_run_id = (qs.get("trend_run") or [None])[0]
                content_run_id = (qs.get("content_run") or [None])[0]
                payload = collect_research_data(
                    repo_root=repo_root,
                    run_id=run_id,
                    trend_run_id=trend_run_id,
                    content_run_id=content_run_id,
                )
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self._send_bytes(200, "application/json; charset=utf-8", body, send_body)
                return

            if path == "/api/keyword-seed-run":
                qs = parse_qs(parsed.query)
                seed_id = (qs.get("id") or [None])[0]
                if not seed_id:
                    self._send_bytes(400, "application/json; charset=utf-8", b'{"error":"missing_id"}', send_body)
                    return
                safe_name = Path(seed_id).name
                seed_data = _read_json_safe(repo_root / "local" / "research_db" / "keyword_seed_7d" / "runs" / f"{safe_name}.json")
                if seed_data is None:
                    self._send_bytes(404, "application/json; charset=utf-8", b'{"error":"not_found"}', send_body)
                    return
                body = json.dumps(seed_data, ensure_ascii=False).encode("utf-8")
                self._send_bytes(200, "application/json; charset=utf-8", body, send_body)
                return

            self._send_bytes(404, "application/json; charset=utf-8", b'{"error":"not_found"}', send_body)

    return ResearchHandler


def serve(host: str = "127.0.0.1", port: int = 8765, repo_root: Path = REPO_ROOT) -> None:
    """Start the multi-threaded research dashboard server."""
    server = ThreadingHTTPServer((host, port), make_handler(repo_root=repo_root))
    print(f"Research dashboard running at http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def run_check(repo_root: Path = REPO_ROOT) -> int:
    """Run offline + ephemeral HTTP self-check."""
    data = collect_research_data(repo_root=repo_root)
    assert "generated_at" in data, "missing generated_at"
    assert isinstance(data["inflow_runs"], list), "inflow_runs must be list"
    assert data["inflow"] is not None, "expected inflow research data"
    assert data["outlier_topic"] is not None, "expected outlier_topic research data"

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(repo_root=repo_root))
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
            assert resp.status == 200, f"GET / returned {resp.status}"
            html = resp.read().decode("utf-8")
            assert "Research Insights" in html, "index.html missing expected title"
        with urlopen(f"http://127.0.0.1:{port}/api/research", timeout=5) as resp:
            assert resp.status == 200, f"GET /api/research returned {resp.status}"
            api_data = json.loads(resp.read().decode("utf-8"))
            assert api_data.get("inflow") and api_data.get("outlier_topic"), "API missing research payloads"
    finally:
        server.shutdown()
        server.server_close()

    print("OK", json.dumps({
        "inflow_runs": len(data["inflow_runs"]),
        "matched_reels": len((data["inflow"] or {}).get("matched_reels") or []),
        "outlier_posts": len((data["outlier_topic"] or {}).get("posts") or []),
        "has_profile": data["outlier_profile"] is not None,
    }))
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Research Insights Dashboard Server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8766, help="Bind port (default: 8765)")
    parser.add_argument("--check", action="store_true", help="Run self-check and exit")
    args = parser.parse_args(argv)
    if args.check:
        return run_check()
    serve(host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
