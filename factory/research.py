"""Batch inflow_research runner across all managed pages with local JSON + GSheet sync."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from factory import atomic_write_json, ensure_tools_on_path
from factory.cloud import sync_rows_to_gsheet
from factory.registry import (
    load_pages,
    load_workspace_config,
    page_research_dir,
    pages_to_channel_specs,
)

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

        out[pid] = {
            "run_at": run_at,
            "page_id": pid,
            "page_name": page.get("name") or pid,
            "topic": topic,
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
    collector_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run inflow_research across managed pages, save per-page JSONs, and sync to Google Sheets."""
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

    return {
        "workspace": str(ws),
        "pages_processed": len(pages),
        "total_reels": combined.get("total_reels", 0),
        "matched_count": combined.get("matched_count", 0),
        "latest_json": str(ws / "research" / "latest.json"),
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
