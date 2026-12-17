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
WEB_DIR = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _read_json_safe(path: Path) -> Optional[Dict[str, Any]]:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return None


def collect_research_data(repo_root: Path = REPO_ROOT, run_id: Optional[str] = None) -> Dict[str, Any]:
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
    outlier_topic_path = outlier_db_dir / "latest.json"
    outlier_topic = _read_json_safe(outlier_topic_path)
    if outlier_topic is None:
        outlier_topic_path = local_dir / "outlier_today_report.json"
        outlier_topic = _read_json_safe(outlier_topic_path)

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

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "selected_run_id": run_id or (inflow_runs[0]["id"] if inflow_runs else None),
        "pages": pages,
        "inflow_runs": inflow_runs,
        "inflow": inflow_payload,
        "outlier_topic": outlier_topic,
        "outlier_profile": outlier_profile,
        "celebrity_research": celebrity_payload,
        "outlier_reports": outlier_reports,
        "creators_db": creators_db,
        "sources": {
            "pages": str(pages_path.relative_to(repo_root)) if pages_path.is_file() else None,
            "inflow": inflow_source,
            "outlier_topic": str(outlier_topic_path.relative_to(repo_root)) if outlier_topic else None,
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
            self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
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

            if path == "/api/research":
                qs = parse_qs(parsed.query)
                run_id = (qs.get("run") or [None])[0]
                payload = collect_research_data(repo_root=repo_root, run_id=run_id)
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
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
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    parser.add_argument("--check", action="store_true", help="Run self-check and exit")
    args = parser.parse_args(argv)
    if args.check:
        return run_check()
    serve(host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
