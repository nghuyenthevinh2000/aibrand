"""Channel reverse-engineering pipeline: time-block baselines, turning points, formats, flops, hooks."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import statistics
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from loop.viral_analyzer import runtime
from loop.viral_analyzer.collect import normalize
from loop.viral_analyzer.research.channel import collect, config
from loop.viral_analyzer.research.outlier.pipeline import _parse_post_dt, classify_format

_NUM_RE = re.compile(r"\b\d+(?:[.,]\d+)?\b")
_YEAR_RE = re.compile(r"\b20\d{2}\b")


def _normalize_channel_video(raw: Dict[str, Any], platform: str, now: datetime) -> Dict[str, Any]:
    views = normalize.parse_int(raw.get("view_count") or raw.get("views") or raw.get("play_count"))
    likes = normalize.parse_int(raw.get("likes") or raw.get("like_count"))
    comments = normalize.parse_int(raw.get("comments") or raw.get("comment_count"))
    title = str(raw.get("title") or raw.get("description") or "").strip()
    description = str(raw.get("description") or "").strip()
    url = str(raw.get("url") or raw.get("reel_url") or "").strip()
    dt = _parse_post_dt(raw, now=now)
    return {
        "video_id": str(raw.get("video_id") or raw.get("id") or url),
        "url": url,
        "platform": str(raw.get("platform") or platform),
        "title": title[:160],
        "description": description,
        "views": views,
        "likes": likes,
        "comments": comments,
        "published_at": dt.isoformat() if dt is not None else "",
        "_dt": dt,
        "duration_sec": normalize.parse_int(raw.get("duration") or raw.get("duration_sec")),
    }


def _to_title_slot_pattern(title: str) -> str:
    """Collapse numbers and years into [Number]/[Year] slots to detect recurring title shapes."""
    text = _YEAR_RE.sub("[Year]", (title or "").strip())
    text = _NUM_RE.sub("[Number]", text)
    return re.sub(r"\s+", " ", text)[:100]


def build_time_blocks(
    videos: List[Dict[str, Any]],
    max_blocks: int = config.DEFAULT_BLOCK_COUNT,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Sort oldest->newest, split into <=max_blocks chronological blocks, score vs block median."""
    if not videos:
        return [], []
    ordered = sorted(
        videos,
        key=lambda v: v["_dt"] if v.get("_dt") is not None else datetime.min.replace(tzinfo=timezone.utc),
    )
    n = len(ordered)
    block_count = max(1, min(max_blocks, n // 3 if n >= 6 else 1))
    overall_avg = statistics.mean(v["views"] for v in ordered) if ordered else 0.0

    blocks: List[Dict[str, Any]] = []
    for bi in range(block_count):
        start = (bi * n) // block_count
        end = ((bi + 1) * n) // block_count
        chunk = ordered[start:end]
        if not chunk:
            continue
        block_median = float(statistics.median(v["views"] for v in chunk))
        blocks.append({
            "block": bi + 1,
            "count": len(chunk),
            "from": chunk[0]["published_at"],
            "to": chunk[-1]["published_at"],
            "median_views": round(block_median, 1),
        })
        for v in chunk:
            v["block"] = bi + 1
            v["block_median_views"] = round(block_median, 1)
            v["beats_neighbors"] = v["views"] > block_median if block_median > 0 else v["views"] > 0
            v["neighbor_ratio"] = round(v["views"] / block_median, 2) if block_median > 0 else 0.0
            v["outlier_ratio"] = round(v["views"] / overall_avg, 2) if overall_avg > 0 else 0.0
    return ordered, blocks


def detect_turning_points(
    blocks: List[Dict[str, Any]],
    *,
    jump_ratio: float = 1.8,
    drop_ratio: float = 0.55,
) -> List[Dict[str, Any]]:
    """Detect lasting jumps or falls between consecutive block medians."""
    points: List[Dict[str, Any]] = []
    for prev_b, cur_b in zip(blocks, blocks[1:]):
        pm, cm = prev_b["median_views"], cur_b["median_views"]
        if pm <= 0:
            continue
        ratio = cm / pm
        if ratio >= jump_ratio or ratio <= drop_ratio:
            points.append({
                "direction": "jump" if ratio >= jump_ratio else "drop",
                "at_block": cur_b["block"],
                "from_date": cur_b["from"],
                "prev_median_views": pm,
                "new_median_views": cm,
                "change_ratio": round(ratio, 2),
            })
    return points


def _hook_excerpt(transcript: str, max_words: int = config.HOOK_WORD_FALLBACK) -> str:
    words = (transcript or "").split()
    return " ".join(words[:max_words]).strip()


def _public_video(v: Dict[str, Any]) -> Dict[str, Any]:
    return {k: val for k, val in v.items() if k != "_dt"}


def analyze_channel_history(
    target: Dict[str, Any],
    raw_items: Sequence[Dict[str, Any]],
    *,
    cfg: Optional[config.ChannelResearchConfig] = None,
    transcripts: Optional[Dict[str, str]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Pure in-memory channel reverse-engineering analyzer (zero network I/O)."""
    c = cfg or config.ChannelResearchConfig()
    ref_now = now or datetime.now(timezone.utc)
    plat = str(target.get("platform") or "youtube").lower()
    videos = [_normalize_channel_video(r, plat, ref_now) for r in raw_items if isinstance(r, dict)]
    videos = videos[: c.max_videos]

    ordered, blocks = build_time_blocks(videos, max_blocks=c.max_blocks)
    turning_points = detect_turning_points(
        blocks,
        jump_ratio=c.turning_point_jump,
        drop_ratio=c.turning_point_drop,
    )

    overall_avg = round(statistics.mean(v["views"] for v in ordered), 1) if ordered else 0.0
    overall_median = round(float(statistics.median(v["views"] for v in ordered)), 1) if ordered else 0.0

    # Outliers: >= outlier_ratio x channel average (or top 3 if none meet threshold)
    outliers = [v for v in ordered if v.get("outlier_ratio", 0.0) >= c.outlier_ratio]
    if not outliers:
        outliers = sorted(ordered, key=lambda v: v["views"], reverse=True)[:3]
    else:
        outliers.sort(key=lambda v: v["views"], reverse=True)

    # Format clustering (working vs. what doesn't work)
    cutoff_recent = ref_now - timedelta(days=c.skip_recent_days_for_flops)
    by_format: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for v in ordered:
        fmt = classify_format(v["title"], str(target.get("category") or plat))
        v["format"] = fmt
        by_format[fmt].append(v)

    formats_working: List[Dict[str, Any]] = []
    what_doesnt_work: List[Dict[str, Any]] = []
    for fmt, group in by_format.items():
        wins = sum(1 for v in group if v.get("beats_neighbors"))
        win_rate = round(wins / len(group), 2)
        med_ratio = round(float(statistics.median(v.get("neighbor_ratio", 0.0) for v in group)), 2)
        top_ex = max(group, key=lambda v: v.get("neighbor_ratio", 0.0))
        entry = {
            "format": fmt,
            "count": len(group),
            "beats_neighbors": wins,
            "win_rate": win_rate,
            "median_neighbor_ratio": med_ratio,
            "example_title": top_ex["title"],
            "example_url": top_ex["url"],
            "example_views": top_ex["views"],
        }
        if wins >= 1 and win_rate >= 0.5:
            formats_working.append(entry)
        else:
            mature = [
                v for v in group
                if v.get("_dt") is None or v["_dt"] <= cutoff_recent
            ]
            if mature:
                worst = min(mature, key=lambda v: v.get("neighbor_ratio", 0.0))
                what_doesnt_work.append({
                    **entry,
                    "worst_title": worst["title"],
                    "worst_url": worst["url"],
                    "worst_views": worst["views"],
                    "worst_neighbor_ratio": worst.get("neighbor_ratio", 0.0),
                })

    formats_working.sort(key=lambda x: (x["win_rate"], x["median_neighbor_ratio"], x["count"]), reverse=True)
    what_doesnt_work.sort(key=lambda x: (x["win_rate"], x["median_neighbor_ratio"]))

    # Recurring slot-based title shapes from winning videos
    shape_counts = Counter(_to_title_slot_pattern(v["title"]) for v in ordered if v.get("beats_neighbors") and v["title"])
    title_formulas = [
        {"pattern": pat, "winning_count": cnt}
        for pat, cnt in shape_counts.most_common(6)
        if cnt >= 1
    ]

    # Hook comparison: strong vs weak videos (only populated when transcripts are supplied)
    mature_videos = [v for v in ordered if v.get("_dt") is None or v["_dt"] <= cutoff_recent]
    strong_candidates = sorted(ordered, key=lambda v: v.get("neighbor_ratio", 0.0), reverse=True)[: c.strong_hook_count]
    weak_candidates = sorted(mature_videos, key=lambda v: v.get("neighbor_ratio", 0.0))[: c.weak_hook_count]

    tmap = transcripts or {}
    hooks = {
        "strong": [
            {
                "title": v["title"],
                "url": v["url"],
                "views": v["views"],
                "neighbor_ratio": v.get("neighbor_ratio", 0.0),
                "opening_hook": _hook_excerpt(tmap.get(v["url"], "")),
            }
            for v in strong_candidates
            if tmap.get(v["url"])
        ],
        "weak": [
            {
                "title": v["title"],
                "url": v["url"],
                "views": v["views"],
                "neighbor_ratio": v.get("neighbor_ratio", 0.0),
                "opening_hook": _hook_excerpt(tmap.get(v["url"], "")),
            }
            for v in weak_candidates
            if tmap.get(v["url"])
        ],
    }

    # Monetization forensics across top 10 + newest 5 descriptions
    top_10 = sorted(ordered, key=lambda v: v["views"], reverse=True)[:10]
    newest_5 = ordered[-5:] if ordered else []
    monetization = collect.extract_monetization_signals(
        top_10 + newest_5,
        channel_bio=str(target.get("bio") or target.get("description") or ""),
    )

    return {
        "metadata": {
            "generated_at": ref_now.isoformat(),
            "platform": plat,
            "handle": target.get("handle", "unknown"),
            "url": target.get("url", ""),
            "sample_size": len(ordered),
            "avg_views": overall_avg,
            "median_views": overall_median,
            "outlier_threshold_ratio": c.outlier_ratio,
        },
        "time_blocks": blocks,
        "turning_points": turning_points,
        "outliers": [_public_video(v) for v in outliers[:6]],
        "formats_working": formats_working[:4],
        "what_doesnt_work": what_doesnt_work[:3],
        "title_formulas": title_formulas,
        "hooks": hooks,
        "monetization": monetization,
        "videos": [_public_video(v) for v in ordered],
    }


def run_channel_research(
    target: Dict[str, Any],
    *,
    cfg: Optional[config.ChannelResearchConfig] = None,
    cache_dir: Optional[Path] = None,
    legacy_cache: bool = True,
    progress_cb: Optional[Callable[[str], None]] = None,
    ctx: Optional[runtime.EngineContext] = None,
) -> Dict[str, Any]:
    """Acquire channel history, optionally fetch top/weak transcripts, analyze, and write JSON."""
    c = cfg or config.ChannelResearchConfig()
    normalized_target, raw_items = collect.fetch_channel_videos(
        target,
        max_videos=c.max_videos,
        cache_dir=cache_dir,
        legacy_cache=legacy_cache,
        progress_cb=progress_cb,
        ctx=ctx,
    )
    report = analyze_channel_history(normalized_target, raw_items, cfg=c)

    if c.fetch_transcripts and report["videos"]:
        top_urls = sorted(report["videos"], key=lambda v: v.get("neighbor_ratio", 0.0), reverse=True)[: c.strong_hook_count]
        weak_urls = sorted(report["videos"], key=lambda v: v.get("neighbor_ratio", 0.0))[: c.weak_hook_count]
        seen = set()
        selected = []
        for item in top_urls + weak_urls:
            u = item.get("url", "")
            if u and u not in seen:
                seen.add(u)
                selected.append(item)
        tmap = collect.fetch_transcript_map(selected, progress_cb=progress_cb)
        if tmap:
            report = analyze_channel_history(normalized_target, raw_items, cfg=c, transcripts=tmap)

    if c.output_file:
        runtime.atomic_write_json(c.output_file, report)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Reverse engineer a creator channel (time blocks, turning points, formats, flops, hooks, monetization).")
    parser.add_argument("--url", required=True, help="Channel/profile URL")
    parser.add_argument("--platform", default="", help="Optional platform override")
    parser.add_argument("--max-videos", type=int, default=config.DEFAULT_MAX_VIDEOS)
    parser.add_argument("--fetch-transcripts", action="store_true", help="Fetch transcripts for top 5 strong + 2 weak videos")
    parser.add_argument("--out", default="local/research_db/channel_research/latest.json")
    args = parser.parse_args()

    cfg = config.ChannelResearchConfig(
        max_videos=args.max_videos,
        fetch_transcripts=args.fetch_transcripts,
        output_file=Path(args.out),
    )
    target = {"url": args.url}
    if args.platform:
        target["platform"] = args.platform
    report = run_channel_research(target, cfg=cfg)
    meta = report["metadata"]
    print(f"[done] {meta['handle']} ({meta['sample_size']} videos, {len(report['outliers'])} outliers, {len(report['turning_points'])} turning points) -> {cfg.output_file}")


if __name__ == "__main__":
    main()
