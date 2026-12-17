"""Batch inflow_research runner across all managed pages with local JSON + GSheet sync."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from factory import REPO_ROOT, atomic_write_json, ensure_tools_on_path
from factory.cloud import sync_rows_to_gsheet
from factory.registry import (
    load_pages,
    load_workspace_config,
    page_research_dir,
    pages_to_channel_specs,
)

CONTENT_STRATEGIES: Dict[str, Dict[str, Any]] = {
    "clipping": {
        "label": "Clipping (Viral & Famous People)",
        "summary": "Clip breakout moments from podcasts and interviews with famous people (founders, celebrities, experts).",
        "recommended_tools": ["celebrity_research", "outlier_research", "inflow_research"],
        "inflow_min_views": 100_000,
        "inflow_max_followers": 50_000,
        "outlier_max_age_days": 30,
        "focus": "viral people, interviews, high-heat comment threads",
    },
    "ai_teaching": {
        "label": "AI Teaching (Practical & Beginner-Friendly)",
        "summary": "Teach practical, beginner-friendly AI skills and everyday tools in Vietnamese.",
        "recommended_tools": ["outlier_research", "inflow_research"],
        "inflow_min_views": 50_000,
        "inflow_max_followers": 100_000,
        "outlier_max_age_days": 30,
        "focus": "practical AI tutorials, beginner workflows, VN tools",
    },
}


def resolve_page_strategy(page: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve a page's content strategy preset merged with page-level overrides."""
    pid = str(page.get("page_id") or "")
    strategy_key = str(page.get("content_strategy") or page.get("strategy") or page.get("topic") or "default").strip() or "default"
    preset = CONTENT_STRATEGIES.get(strategy_key, {})
    return {
        "content_strategy": strategy_key,
        "label": str(preset.get("label") or strategy_key),
        "summary": str(page.get("strategy_summary") or preset.get("summary") or "").strip(),
        "inflow_channel_id": str(page.get("inflow_channel_id") or pid),
        "inflow_topic": str(page.get("inflow_topic") or page.get("topic") or strategy_key),
        "outlier_content_line": str(page.get("outlier_content_line") or strategy_key),
        "recommended_tools": list(page.get("research_tools") or preset.get("recommended_tools") or ["inflow_research", "outlier_research"]),
        "inflow_min_views": int(page.get("inflow_min_views") if page.get("inflow_min_views") is not None else preset.get("inflow_min_views", 0)),
        "inflow_max_followers": page.get("inflow_max_followers") if page.get("inflow_max_followers") is not None else preset.get("inflow_max_followers"),
        "outlier_max_age_days": int(page.get("outlier_max_age_days") if page.get("outlier_max_age_days") is not None else preset.get("outlier_max_age_days", 30)),
        "focus": str(page.get("focus") or preset.get("focus") or "").strip(),
    }


def load_page_strategies(repo_root: Path = REPO_ROOT) -> List[Dict[str, Any]]:
    """Load pages from `local/research_db/pages.json` (or `local/factory/pages.json`) with resolved strategies."""
    candidates = [
        Path(repo_root) / "local" / "research_db" / "pages.json",
        Path(repo_root) / "local" / "factory" / "pages.json",
    ]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        pages = raw.get("pages") if isinstance(raw, dict) else raw
        if isinstance(pages, list):
            return [{**p, "resolved_strategy": resolve_page_strategy(p)} for p in pages if isinstance(p, dict)]
    return []

RESEARCH_SHEET_HEADERS = [
    "run_at",
    "page_id",
    "page_name",
    "topic",
    "platform",
    "status",
    "reel_count",
    "video_id",
    "url",
    "author_handle",
    "author_followers",
    "views",
    "likes",
    "comments",
    "shares",
    "engagement_rate",
    "outlier_ratio",
    "wave_score",
    "content_format",
    "post_date",
    "caption",
]


def _merge_reports(reports: List[Dict[str, Any]]) -> Dict[str, Any]:
    if len(reports) == 1:
        return reports[0]
    merged: Dict[str, Any] = {
        "generated_at": reports[-1].get("generated_at") or datetime.now(timezone.utc).isoformat(),
        "total_channels": sum(int(r.get("total_channels") or 0) for r in reports),
        "total_reels": sum(int(r.get("total_reels") or 0) for r in reports),
        "filter_criteria": reports[-1].get("filter_criteria") or {},
        "matched_count": 0,
        "matched_reels": [],
        "channels": [],
        "topics": {},
        "run_dirs": [r.get("run_dir") for r in reports if r.get("run_dir")],
    }
    seen_matched: Dict[str, Dict[str, Any]] = {}
    for rep in reports:
        merged["channels"].extend(rep.get("channels") or [])
        for mr in rep.get("matched_reels") or []:
            vid = str(mr.get("video_id") or mr.get("url") or "")
            if vid not in seen_matched or (mr.get("views") or 0) > (seen_matched[vid].get("views") or 0):
                seen_matched[vid] = mr
        for topic, tdata in (rep.get("topics") or {}).items():
            cur = merged["topics"].setdefault(
                topic,
                {
                    "channel_count": 0,
                    "total_reels_scanned": 0,
                    "unique_reels": 0,
                    "matched_count": 0,
                    "matched_reels": [],
                    "top_wave_reels": [],
                    "convergence": tdata.get("convergence") or {},
                },
            )
            cur["channel_count"] += int(tdata.get("channel_count") or 0)
            cur["total_reels_scanned"] += int(tdata.get("total_reels_scanned") or 0)
            cur["unique_reels"] += int(tdata.get("unique_reels") or 0)
            cur["matched_reels"].extend(tdata.get("matched_reels") or [])
            cur["top_wave_reels"].extend(tdata.get("top_wave_reels") or [])
            cur["matched_count"] = len(cur["matched_reels"])
    merged["matched_reels"] = sorted(
        seen_matched.values(),
        key=lambda x: (-(x.get("channel_convergence") or 0), -(x.get("views") or 0)),
    )
    merged["matched_count"] = len(merged["matched_reels"])
    return merged


def extract_page_research(report: Dict[str, Any], pages: Sequence[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Split a combined inflow_research report into per-page research payloads."""
    run_at = str(report.get("generated_at") or datetime.now(timezone.utc).isoformat())
    ch_by_id = {str(c.get("channel_id") or ""): c for c in (report.get("channels") or [])}
    topics_map = report.get("topics") or {}

    out: Dict[str, Dict[str, Any]] = {}
    for page in pages:
        pid = page["page_id"]
        topic = page.get("topic") or "default"
        ch_info = ch_by_id.get(pid, {})
        tdata = topics_map.get(topic) or {}

        matched_for_page = [
            r for r in (tdata.get("matched_reels") or []) if pid in (r.get("channels") or [])
        ]
        wave_for_page = [
            r for r in (tdata.get("top_wave_reels") or []) if pid in (r.get("channels") or [])
        ]
        if not wave_for_page:
            wave_for_page = list(tdata.get("top_wave_reels") or [])[:10]

        seen_vids = set()
        reels: List[Dict[str, Any]] = []
        for r in matched_for_page + wave_for_page:
            vid = str(r.get("video_id") or r.get("url") or "")
            if vid and vid in seen_vids:
                continue
            if vid:
                seen_vids.add(vid)
            reels.append(r)

        strategy = resolve_page_strategy(page)
        out[pid] = {
            "run_at": run_at,
            "page_id": pid,
            "page_name": page.get("name") or pid,
            "topic": topic,
            "content_strategy": strategy["content_strategy"],
            "strategy": strategy,
            "platform": page.get("platform") or "facebook",
            "status": ch_info.get("status") or ("ok" if reels else "no_data"),
            "reel_count": int(ch_info.get("reel_count") or len(reels)),
            "format_distribution": ch_info.get("format_distribution") or {},
            "matched_count": len(matched_for_page),
            "reels": reels,
            "convergence": tdata.get("convergence") or {},
            "run_dir": report.get("run_dir") or "",
        }
    return out


def build_sheet_rows(
    page_research_map: Dict[str, Dict[str, Any]],
    pages_by_id: Dict[str, Dict[str, Any]],
) -> List[List[Any]]:
    """Flatten per-page research payloads into rows matching RESEARCH_SHEET_HEADERS."""
    rows: List[List[Any]] = []
    for pid, payload in page_research_map.items():
        page = pages_by_id.get(pid, {})
        run_at = payload.get("run_at") or ""
        page_name = payload.get("page_name") or page.get("name") or pid
        topic = payload.get("topic") or page.get("topic") or ""
        platform = payload.get("platform") or page.get("platform") or ""
        status = payload.get("status") or ""
        reel_count = payload.get("reel_count") or 0
        reels = payload.get("reels") or []

        if not reels:
            rows.append([
                run_at, pid, page_name, topic, platform, status, reel_count,
                "", "", "", "", 0, 0, 0, 0, 0.0, "", "", "", "", "",
            ])
            continue

        for r in reels:
            rows.append([
                run_at,
                pid,
                page_name,
                topic,
                platform,
                status,
                reel_count,
                r.get("video_id") or "",
                r.get("url") or "",
                r.get("author_handle") or "",
                r.get("author_followers") if r.get("author_followers") is not None else "",
                r.get("views") or 0,
                r.get("likes") or 0,
                r.get("comments") or 0,
                r.get("shares") or 0,
                r.get("engagement_rate") or 0.0,
                r.get("outlier_ratio") if r.get("outlier_ratio") is not None else "",
                r.get("wave_score") if r.get("wave_score") is not None else "",
                r.get("content_format") or "",
                r.get("post_date") or "",
                (r.get("caption") or "").replace("\n", " ").strip()[:200],
            ])
    return rows


def _sync_grouped_sheets(
    page_research_map: Dict[str, Dict[str, Any]],
    pages_by_id: Dict[str, Dict[str, Any]],
    default_gsheet_id: str,
    tab: str,
) -> Dict[str, Any]:
    grouped: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for pid, payload in page_research_map.items():
        sheet_id = (pages_by_id.get(pid, {}).get("gsheet_id") or default_gsheet_id or "").strip()
        if not sheet_id:
            continue
        grouped.setdefault(sheet_id, {})[pid] = payload

    results: Dict[str, Any] = {"synced": [], "errors": []}
    for sheet_id, sub_map in grouped.items():
        rows = build_sheet_rows(sub_map, pages_by_id)
        if not rows:
            continue
        try:
            res = sync_rows_to_gsheet(
                sheet_id,
                rows,
                tab=tab,
                headers=RESEARCH_SHEET_HEADERS,
            )
            results["synced"].append(res)
        except Exception as exc:
            results["errors"].append({"spreadsheet_id": sheet_id, "error": str(exc)})
    return results


def run_batch_research(
    workspace: Path,
    *,
    page_ids: Optional[Sequence[str]] = None,
    topics: Optional[Sequence[str]] = None,
    limit: int = 100,
    workers: int = 3,
    batch_size: int = 25,
    min_views: int = 0,
    max_followers: Optional[int] = None,
    enrich_followers: bool = True,
    min_likes_enrich: int = 500,
    like_matched: bool = False,
    headless: bool = False,
    from_file: Optional[Path] = None,
    sync_gsheet: bool = True,
    gsheet_id: Optional[str] = None,
    gsheet_tab: Optional[str] = None,
    run_outliers: bool = False,
    creators_db: Optional[Path] = None,
    collector_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run inflow_research (and optional strategy-guided outlier_research) across managed pages."""
    ws = Path(workspace)
    cfg = load_workspace_config(ws)
    pages = load_pages(ws, page_ids=page_ids, topics=topics)
    if not pages and from_file is None:
        raise ValueError(f"No matching pages registered in {ws / 'pages.json'}.")

    ensure_tools_on_path()
    from loop.viral_analyzer.inflow_research.config import InflowConfig
    from loop.viral_analyzer.inflow_research.pipeline import run_inflow_research

    specs = pages_to_channel_specs(pages)
    runs_out = ws / "research" / "runs"

    reports: List[Dict[str, Any]] = []
    if from_file is not None or len(specs) <= max(1, batch_size):
        icfg = InflowConfig(
            channels=specs,
            target_reels=max(1, limit),
            max_workers=max(1, workers),
            min_views=max(0, min_views),
            max_followers=max_followers,
            enrich_followers=enrich_followers,
            min_likes_enrich=max(0, min_likes_enrich),
            like_matched=like_matched,
            headless=True if headless else None,
            runs_dir=runs_out,
        )
        reports.append(run_inflow_research(icfg, from_path=from_file, out_dir=runs_out, collector_fn=collector_fn))
    else:
        step = max(1, batch_size)
        for i in range(0, len(specs), step):
            chunk_specs = specs[i : i + step]
            icfg = InflowConfig(
                channels=chunk_specs,
                target_reels=max(1, limit),
                max_workers=max(1, workers),
                min_views=max(0, min_views),
                max_followers=max_followers,
                enrich_followers=enrich_followers,
                min_likes_enrich=max(0, min_likes_enrich),
                like_matched=like_matched,
                headless=True if headless else None,
                runs_dir=runs_out,
            )
            reports.append(run_inflow_research(icfg, out_dir=runs_out, collector_fn=collector_fn))

    combined = _merge_reports(reports)
    atomic_write_json(ws / "research" / "latest.json", combined)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    per_page = extract_page_research(combined, pages)
    for pid, payload in per_page.items():
        rdir = page_research_dir(ws, pid)
        atomic_write_json(rdir / f"{stamp}.json", payload)
        atomic_write_json(rdir / "latest.json", payload)

    target_sheet = (gsheet_id or cfg.get("gsheet_id") or "").strip()
    target_tab = (gsheet_tab or cfg.get("gsheet_tab") or "Research").strip()
    pages_by_id = {p["page_id"]: p for p in pages}

    sheet_sync: Dict[str, Any] = {"synced": [], "errors": [], "skipped": not sync_gsheet}
    if sync_gsheet:
        sheet_sync = _sync_grouped_sheets(per_page, pages_by_id, target_sheet, target_tab)

    strategies = {p["page_id"]: resolve_page_strategy(p) for p in pages}
    outlier_summary: Optional[Dict[str, Any]] = None
    if run_outliers:
        from loop.viral_analyzer.outlier_research.pipeline import DEFAULT_CREATORS_DB, run_creators_outlier_analysis
        db_file = Path(creators_db) if creators_db else (REPO_ROOT / DEFAULT_CREATORS_DB)
        if db_file.is_file():
            lines = sorted({s["outlier_content_line"] for s in strategies.values() if s.get("outlier_content_line")})
            max_age = max((int(s.get("outlier_max_age_days") or 30) for s in strategies.values()), default=30)
            rep = run_creators_outlier_analysis(db_path=db_file, content_lines=lines or None, max_age_days=max_age)
            outlier_summary = rep.get("stats")

    return {
        "workspace": str(ws),
        "pages_processed": len(pages),
        "total_reels": combined.get("total_reels", 0),
        "matched_count": combined.get("matched_count", 0),
        "latest_json": str(ws / "research" / "latest.json"),
        "strategies": strategies,
        "outlier_summary": outlier_summary,
        "sheet_sync": sheet_sync,
    }


def sync_saved_research_to_gsheets(
    workspace: Path,
    *,
    page_ids: Optional[Sequence[str]] = None,
    gsheet_id: Optional[str] = None,
    gsheet_tab: Optional[str] = None,
) -> Dict[str, Any]:
    """Sync existing per-page research/latest.json snapshots to Google Sheets."""
    ws = Path(workspace)
    cfg = load_workspace_config(ws)
    pages = load_pages(ws, page_ids=page_ids)
    pages_by_id = {p["page_id"]: p for p in pages}

    per_page: Dict[str, Dict[str, Any]] = {}
    for p in pages:
        latest = page_research_dir(ws, p["page_id"]) / "latest.json"
        if latest.exists():
            per_page[p["page_id"]] = json.loads(latest.read_text(encoding="utf-8"))

    target_sheet = (gsheet_id or cfg.get("gsheet_id") or "").strip()
    target_tab = (gsheet_tab or cfg.get("gsheet_tab") or "Research").strip()
    return _sync_grouped_sheets(per_page, pages_by_id, target_sheet, target_tab)
