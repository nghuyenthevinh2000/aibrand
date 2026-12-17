"""Parallel orchestration, convergence/drift analysis, and CLI for inflow_research."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from loop.viral_analyzer import enrichment, normalize, runtime
from loop.viral_analyzer.inflow_research.collect import (
    collect_channel_inflow,
    enrich_candidates_via_cdp,
    load_snapshots_from_path,
)
from loop.viral_analyzer.inflow_research.config import (
    ChannelSpec,
    InflowConfig,
    load_channels_config,
)
from loop.viral_analyzer.outlier_research.pipeline import _parse_post_dt, classify_format
from loop.viral_analyzer.platforms import canonicalize_reel_url, fallback_video_url
from loop.viral_analyzer.profile_research.config import ViralAnalyzerConfig
from loop.viral_analyzer.profile_research.pipeline import classify_pool

_POOL_CFG = ViralAnalyzerConfig()


def _freshness_bucket(age_hours: Optional[float]) -> str:
    if age_hours is None:
        return "unknown"
    if age_hours < 24.0:
        return "<24h"
    if age_hours < 72.0:
        return "<72h"
    if age_hours < 168.0:
        return "<7d"
    return ">=7d"


def normalize_inflow_reel(
    raw: Dict[str, Any],
    platform: str = "facebook",
    topic: str = "",
    *,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Normalize a captured reel item and enrich with pool tier, format, and velocity."""
    ref_now = now or datetime.now(timezone.utc)
    raw_url = str(raw.get("url") or raw.get("reel_url") or "").strip()
    canon = canonicalize_reel_url(raw_url, resolve_redirects=False) if raw_url else None
    vid = str(raw.get("video_id") or "").strip()
    plat = (canon[1] if canon else str(raw.get("platform") or platform)).strip().lower()
    url = canon[0] if canon else (raw_url or (fallback_video_url(plat, vid) if vid else ""))

    views = normalize.parse_int(raw.get("views") or raw.get("play_count") or raw.get("view_count"))
    likes = normalize.parse_int(raw.get("likes") or raw.get("like_count") or raw.get("reaction_count"))
    comments = normalize.parse_int(raw.get("comments") or raw.get("comment_count"))
    shares = normalize.parse_int(raw.get("shares") or raw.get("share_count"))

    caption = str(raw.get("caption") or raw.get("title") or "").strip()
    author_name = str(raw.get("author_name") or "").strip()
    author_handle = str(raw.get("author_handle") or author_name).strip().lstrip("@").lower()
    author_url = str(raw.get("author_url") or "").strip()
    raw_followers = raw.get("author_followers")
    author_followers = normalize.parse_int(raw_followers) if raw_followers is not None else None
    if author_followers is not None and author_followers <= 0:
        author_followers = None
    outlier_ratio = (
        round(views / author_followers, 2)
        if (author_followers is not None and author_followers > 0 and views > 0)
        else None
    )
    audio_title = str(raw.get("audio_title") or "").strip()

    hashtags = [
        str(t).strip().lstrip("#").lower()
        for t in (raw.get("hashtags") or [])
        if str(t).strip().lstrip("#")
    ]

    dt = _parse_post_dt(raw, ref_now)
    age_hours = max(0.0, (ref_now - dt).total_seconds() / 3600.0) if dt is not None else None
    pool_tier, pool_label = classify_pool(views, _POOL_CFG)
    content_format = classify_format(caption, topic or plat)
    engagement_rate = round((likes + comments + shares) / max(views, 1), 4) if views > 0 else 0.0
    views_per_hour = round(views / max(age_hours, 1.0), 1) if (age_hours is not None and views > 0) else None

    return {
        "video_id": vid or url,
        "url": url,
        "platform": plat,
        "caption": caption,
        "author_name": author_name or author_handle,
        "author_handle": author_handle,
        "author_url": author_url,
        "author_followers": author_followers,
        "outlier_ratio": outlier_ratio,
        "audio_title": audio_title,
        "hashtags": hashtags,
        "views": views,
        "likes": likes,
        "comments": comments,
        "shares": shares,
        "engagement_rate": engagement_rate,
        "post_date": dt.strftime("%Y-%m-%d") if dt is not None else "",
        "published_at": dt.isoformat() if dt is not None else "",
        "age_hours": round(age_hours, 2) if age_hours is not None else None,
        "freshness": _freshness_bucket(age_hours),
        "views_per_hour": views_per_hour,
        "pool_tier": pool_tier,
        "pool_label": pool_label,
        "content_format": content_format,
        "position": raw.get("position"),
    }


def _top_counts(counter: Counter[str], limit: int = 10) -> List[Dict[str, Any]]:
    return [{"name": name, "count": count} for name, count in counter.most_common(limit) if name]


def _summarize_reels(reels: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    pools: Counter[str] = Counter()
    formats: Counter[str] = Counter()
    freshness: Counter[str] = Counter()
    creators: Counter[str] = Counter()
    hashtags: Counter[str] = Counter()
    audio: Counter[str] = Counter()

    for r in reels:
        pools[r["pool_label"]] += 1
        formats[r["content_format"]] += 1
        freshness[r["freshness"]] += 1
        if r["author_handle"]:
            creators[r["author_handle"]] += 1
        for tag in r["hashtags"]:
            hashtags[tag] += 1
        if r["audio_title"]:
            audio[r["audio_title"]] += 1

    return {
        "pool_distribution": dict(pools),
        "format_distribution": dict(formats),
        "freshness_distribution": dict(freshness),
        "top_creators": _top_counts(creators, 10),
        "top_hashtags": _top_counts(hashtags, 15),
        "top_audio": _top_counts(audio, 10),
    }


def _convergence_items(
    channel_sets: Dict[str, set[str]],
    min_channels: int = 2,
    limit: int = 15,
) -> List[Dict[str, Any]]:
    """Find items appearing in >= min_channels distinct channels."""
    item_channels: Dict[str, List[str]] = defaultdict(list)
    for ch_id, values in channel_sets.items():
        for val in values:
            if val:
                item_channels[val].append(ch_id)

    total_ch = len(channel_sets)
    converged = [
        {
            "name": name,
            "channel_count": len(chs),
            "total_channels": total_ch,
            "channels": sorted(chs),
        }
        for name, chs in item_channels.items()
        if len(chs) >= min_channels
    ]
    converged.sort(key=lambda x: (-x["channel_count"], x["name"]))
    return converged[:limit]


def _score_wave_reel(reel: Dict[str, Any], channel_count: int) -> float:
    velocity = reel["views_per_hour"] if reel["views_per_hour"] is not None else (reel["views"] / 24.0)
    vel_term = math.log10(max(1.0, velocity) + 1.0)
    eng_term = min(1.0, reel["engagement_rate"] * 5.0)
    return round(channel_count * 3.0 + vel_term + eng_term + reel["pool_tier"] * 0.4, 3)


def _compute_drift(
    topic_name: str,
    topic_summary: Dict[str, Any],
    previous_report: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    if not previous_report:
        return None
    prev_topic = (previous_report.get("topics") or {}).get(topic_name)
    if not isinstance(prev_topic, dict):
        return None

    prev_creators = {c["name"] for c in (prev_topic.get("top_creators") or []) if c.get("name")}
    cur_creators = {c["name"] for c in (topic_summary.get("top_creators") or []) if c.get("name")}

    prev_tags = {h["name"] for h in (prev_topic.get("top_hashtags") or []) if h.get("name")}
    cur_tags = {h["name"] for h in (topic_summary.get("top_hashtags") or []) if h.get("name")}

    prev_audio = {a["name"] for a in (prev_topic.get("top_audio") or []) if a.get("name")}
    cur_audio = {a["name"] for a in (topic_summary.get("top_audio") or []) if a.get("name")}

    prev_fmt = prev_topic.get("format_distribution") or {}
    cur_fmt = topic_summary.get("format_distribution") or {}
    all_fmts = sorted(set(prev_fmt) | set(cur_fmt))
    format_deltas = {
        fmt: int(cur_fmt.get(fmt, 0)) - int(prev_fmt.get(fmt, 0))
        for fmt in all_fmts
        if int(cur_fmt.get(fmt, 0)) - int(prev_fmt.get(fmt, 0)) != 0
    }

    return {
        "new_creators": sorted(cur_creators - prev_creators),
        "new_hashtags": sorted(cur_tags - prev_tags),
        "new_audio": sorted(cur_audio - prev_audio),
        "format_count_deltas": format_deltas,
    }


def _matches_filter(
    reel: Dict[str, Any],
    *,
    min_views: int = 0,
    max_followers: Optional[int] = None,
) -> bool:
    if reel.get("views", 0) < min_views:
        return False
    if max_followers is not None:
        followers = reel.get("author_followers")
        if followers is None or followers <= 0 or followers >= max_followers:
            return False
    return True


def analyze_inflow(
    channel_captures: Sequence[Dict[str, Any]],
    *,
    previous_report: Optional[Dict[str, Any]] = None,
    now: Optional[datetime] = None,
    min_views: int = 0,
    max_followers: Optional[int] = None,
) -> Dict[str, Any]:
    """Compute per-channel, intra-topic convergence, cross-topic overlap, and drift."""
    ref_now = now or datetime.now(timezone.utc)
    channels_out: List[Dict[str, Any]] = []
    topic_buckets: Dict[str, List[Tuple[str, List[Dict[str, Any]]]]] = defaultdict(list)

    for cap in channel_captures:
        ch_id = str(cap.get("channel_id") or "unknown")
        topic = str(cap.get("topic") or "default")
        plat = str(cap.get("platform") or "facebook").lower()
        norm_reels = [
            normalize_inflow_reel(r, platform=plat, topic=topic, now=ref_now)
            for r in (cap.get("reels") or [])
            if isinstance(r, dict)
        ]
        summary = _summarize_reels(norm_reels)
        channels_out.append({
            "channel_id": ch_id,
            "topic": topic,
            "platform": plat,
            "status": cap.get("status") or "ok",
            "error": cap.get("error"),
            "scanned_at": cap.get("scanned_at"),
            "reel_count": len(norm_reels),
            **summary,
        })
        topic_buckets[topic].append((ch_id, norm_reels))

    topics_out: Dict[str, Any] = {}
    cross_topic_reels: Dict[str, set[str]] = defaultdict(set)
    cross_topic_creators: Dict[str, set[str]] = defaultdict(set)
    cross_topic_hashtags: Dict[str, set[str]] = defaultdict(set)
    cross_topic_audio: Dict[str, set[str]] = defaultdict(set)

    for topic, ch_entries in sorted(topic_buckets.items()):
        all_topic_reels: List[Dict[str, Any]] = []
        reel_sets: Dict[str, set[str]] = {}
        creator_sets: Dict[str, set[str]] = {}
        hashtag_sets: Dict[str, set[str]] = {}
        audio_sets: Dict[str, set[str]] = {}
        reel_channels: Dict[str, set[str]] = defaultdict(set)
        best_reel_by_vid: Dict[str, Dict[str, Any]] = {}

        for ch_id, norm_reels in ch_entries:
            all_topic_reels.extend(norm_reels)
            r_ids = set()
            c_ids = set()
            h_ids = set()
            a_ids = set()
            for r in norm_reels:
                vid = r["video_id"]
                r_ids.add(vid)
                reel_channels[vid].add(ch_id)
                cross_topic_reels[topic].add(vid)
                if vid not in best_reel_by_vid or r["views"] > best_reel_by_vid[vid]["views"]:
                    best_reel_by_vid[vid] = r
                if r["author_handle"]:
                    c_ids.add(r["author_handle"])
                    cross_topic_creators[topic].add(r["author_handle"])
                for tag in r["hashtags"]:
                    h_ids.add(tag)
                    cross_topic_hashtags[topic].add(tag)
                if r["audio_title"]:
                    a_ids.add(r["audio_title"])
                    cross_topic_audio[topic].add(r["audio_title"])
            reel_sets[ch_id] = r_ids
            creator_sets[ch_id] = c_ids
            hashtag_sets[ch_id] = h_ids
            audio_sets[ch_id] = a_ids

        topic_summary = _summarize_reels(all_topic_reels)
        top_reels: List[Dict[str, Any]] = []
        topic_matched: List[Dict[str, Any]] = []
        for vid, r in best_reel_by_vid.items():
            ch_cnt = len(reel_channels[vid])
            entry = {
                "video_id": vid,
                "url": r["url"],
                "author_handle": r["author_handle"],
                "author_url": r["author_url"],
                "author_followers": r["author_followers"],
                "outlier_ratio": r["outlier_ratio"],
                "caption": r["caption"][:140],
                "views": r["views"],
                "likes": r["likes"],
                "comments": r["comments"],
                "shares": r["shares"],
                "engagement_rate": r["engagement_rate"],
                "post_date": r["post_date"],
                "published_at": r["published_at"],
                "age_hours": r["age_hours"],
                "views_per_hour": r["views_per_hour"],
                "pool_label": r["pool_label"],
                "content_format": r["content_format"],
                "freshness": r["freshness"],
                "channel_convergence": ch_cnt,
                "channels": sorted(reel_channels[vid]),
                "wave_score": _score_wave_reel(r, ch_cnt),
            }
            top_reels.append(entry)
            if _matches_filter(r, min_views=min_views, max_followers=max_followers):
                topic_matched.append(entry)
        top_reels.sort(key=lambda x: (-x["wave_score"], -x["channel_convergence"], -x["views"]))
        topic_matched.sort(key=lambda x: (-x["channel_convergence"], -x["views"], -(x["outlier_ratio"] or 0)))

        topics_out[topic] = {
            "channel_count": len(ch_entries),
            "total_reels_scanned": len(all_topic_reels),
            "unique_reels": len(best_reel_by_vid),
            "matched_count": len(topic_matched),
            "matched_reels": topic_matched,
            "convergence": {
                "reels": _convergence_items(reel_sets, min_channels=2, limit=15),
                "creators": _convergence_items(creator_sets, min_channels=2, limit=15),
                "hashtags": _convergence_items(hashtag_sets, min_channels=2, limit=15),
                "audio": _convergence_items(audio_sets, min_channels=2, limit=10),
            },
            "top_wave_reels": top_reels[:15],
            "drift": _compute_drift(topic, topic_summary, previous_report),
            **topic_summary,
        }

    all_matched: Dict[str, Dict[str, Any]] = {}
    for topic, tdata in topics_out.items():
        for mr in tdata.get("matched_reels") or []:
            vid = mr["video_id"]
            if vid not in all_matched or mr["views"] > all_matched[vid]["views"]:
                all_matched[vid] = {"topic": topic, **mr}
    matched_list = sorted(
        all_matched.values(),
        key=lambda x: (-x["channel_convergence"], -x["views"], -(x["outlier_ratio"] or 0)),
    )

    cross_topic = {
        "reels": _convergence_items(cross_topic_reels, min_channels=2, limit=15),
        "creators": _convergence_items(cross_topic_creators, min_channels=2, limit=15),
        "hashtags": _convergence_items(cross_topic_hashtags, min_channels=2, limit=15),
        "audio": _convergence_items(cross_topic_audio, min_channels=2, limit=10),
    }

    return {
        "generated_at": ref_now.isoformat(),
        "total_channels": len(channels_out),
        "total_reels": sum(c["reel_count"] for c in channels_out),
        "filter_criteria": {"min_views": min_views, "max_followers": max_followers},
        "matched_count": len(matched_list),
        "matched_reels": matched_list,
        "channels": channels_out,
        "topics": topics_out,
        "cross_topic_convergence": cross_topic,
    }


def render_inflow_markdown(report: Dict[str, Any]) -> str:
    """Render a compact table-first Markdown summary of an inflow_research report."""
    lines = [
        "# Inflow Research Report",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Generated | {report.get('generated_at', '')} |",
        f"| Channels scanned | {report.get('total_channels', 0)} |",
        f"| Total reels captured | {report.get('total_reels', 0)} |",
        "",
        "## Channels",
        "",
        "| Channel | Topic | Status | Reels | Top Format |",
        "|---|---|---|---:|---|",
    ]
    for ch in report.get("channels") or []:
        fmts = ch.get("format_distribution") or {}
        top_fmt = max(fmts.items(), key=lambda kv: kv[1])[0] if fmts else "-"
        lines.append(
            f"| {ch['channel_id']} | {ch['topic']} | {ch['status']} | {ch['reel_count']} | {top_fmt} |"
        )

    for topic, tdata in (report.get("topics") or {}).items():
        lines.extend([
            "",
            f"## Topic: {topic}",
            "",
            "| Signal | Top Converged Items |",
            "|---|---|",
        ])
        conv = tdata.get("convergence") or {}
        for label in ("creators", "hashtags", "audio", "reels"):
            items = conv.get(label) or []
            rendered = ", ".join(
                f"{it['name']} ({it['channel_count']}/{it['total_channels']})" for it in items[:5]
            ) or "-"
            lines.append(f"| {label.title()} | {rendered} |")

        top_reels = tdata.get("top_wave_reels") or []
        if top_reels:
            lines.extend([
                "",
                "| Wave Score | Convergence | Views | Format | Author | URL |",
                "|---:|---:|---:|---|---|---|",
            ])
            for r in top_reels[:10]:
                lines.append(
                    f"| {r['wave_score']} | {r['channel_convergence']}/{tdata['channel_count']} | "
                    f"{r['views']} | {r['content_format']} | {r['author_handle'] or '-'} | {r['url']} |"
                )

    fc = report.get("filter_criteria") or {}
    if fc.get("min_views", 0) > 0 or fc.get("max_followers") is not None:
        matched = report.get("matched_reels") or []
        lines.extend([
            "",
            f"## Matched Reels (views >= {fc.get('min_views', 0)}, followers < {fc.get('max_followers')})",
            "",
            "| Views | Likes | Comments | Shares | Eng % | Followers | Ratio | Post Date | Author | URL |",
            "|---:|---:|---:|---:|---:|---:|---:|---|---|---|",
        ])
        for r in matched[:25]:
            eng_pct = f"{(r.get('engagement_rate') or 0) * 100:.2f}%"
            lines.append(
                f"| {r['views']} | {r.get('likes', 0)} | {r.get('comments', 0)} | {r.get('shares', 0)} | "
                f"{eng_pct} | {r.get('author_followers') or '-'} | {r.get('outlier_ratio') or '-'} | "
                f"{r.get('post_date') or '-'} | {r.get('author_handle') or '-'} | {r['url']} |"
            )

    return "\n".join(lines) + "\n"


def run_inflow_research(
    config: InflowConfig,
    *,
    from_path: Optional[Path] = None,
    out_dir: Optional[Path] = None,
    collector_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Execute parallel inflow collection (or offline replay) and write JSON + Markdown reports."""
    runs_root = Path(out_dir) if out_dir is not None else Path(config.runs_dir)
    run_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = runs_root / run_stamp

    latest_path = runs_root / "latest.json"
    previous_report: Optional[Dict[str, Any]] = None
    if latest_path.exists():
        try:
            previous_report = json.loads(latest_path.read_text(encoding="utf-8"))
        except Exception:
            previous_report = None

    if from_path is not None:
        captures = load_snapshots_from_path(Path(from_path))
    else:
        if not config.channels:
            raise ValueError("InflowConfig.channels is empty and no --from-file was provided.")
        fn = collector_fn or collect_channel_inflow
        workers = max(1, min(config.max_workers, len(config.channels)))
        captures = []
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [
                runtime.submit_with_context(executor, fn, ch, config, run_dir=run_dir)
                for ch in config.channels
            ]
            for fut in futures:
                captures.append(fut.result())

    if config.enrich_followers and (config.min_views > 0 or config.max_followers is not None):
        if config.channels:
            enrich_candidates_via_cdp(
                captures,
                config.channels,
                config,
                min_views=config.min_views,
                max_followers=config.max_followers,
                min_likes_enrich=config.min_likes_enrich,
                cache_dir=runs_root / "follower_cache",
            )
        fb_reels = [
            reel
            for cap in captures
            if str(cap.get("platform") or "facebook").lower() == "facebook"
            for reel in (cap.get("reels") or [])
            if isinstance(reel, dict)
        ]
        if fb_reels:
            enrichment.enrich_items(
                fb_reels,
                stages=("glasser_profile", "glasser_metrics"),
                min_views=config.min_views,
                max_followers=config.max_followers,
                min_likes_enrich=config.min_likes_enrich,
                cache_dir=runs_root / "follower_cache",
            )

    report = analyze_inflow(
        captures,
        previous_report=previous_report,
        min_views=config.min_views,
        max_followers=config.max_followers,
    )
    report["run_dir"] = str(run_dir)

    if config.like_matched and config.channels and report.get("matched_reels"):
        from loop.viral_analyzer.inflow_research.interactions import like_reels

        by_ch: Dict[str, List[str]] = {}
        for mr in report["matched_reels"]:
            url = str(mr.get("url") or "").strip()
            if not url:
                continue
            for ch_id in mr.get("channels") or []:
                by_ch.setdefault(ch_id, []).append(url)
        report["like_results"] = like_reels(config.channels, by_ch, config)

    runtime.atomic_write_json(run_dir / "report.json", report)
    runtime.atomic_write_text(run_dir / "report.md", render_inflow_markdown(report))
    runtime.atomic_write_json(latest_path, report)
    return report


def _write_example_channels(path: Path) -> None:
    example_path = Path(__file__).with_name("channels.example.json")
    runtime.atomic_write_text(path, example_path.read_text(encoding="utf-8"))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m loop.viral_analyzer.inflow_research",
        description="Scan algorithmic suggested reels across controlled channels (3 parallel profiles by default).",
    )
    parser.add_argument("--channels", type=Path, help="Path to channels JSON config (e.g. local/research_db/inflow_research/channels.json)")
    parser.add_argument(
        "--topic",
        action="append",
        default=[],
        help="Filter channels by topic (repeatable or comma-separated, e.g. --topic topic_1)",
    )
    parser.add_argument("--limit", type=int, default=100, help="Unique reels to capture per channel (default: 100)")
    parser.add_argument("--workers", type=int, default=3, help="Parallel browser workers (default: 3)")
    parser.add_argument("--min-dwell", type=float, default=2.0, help="Min seconds between reel steps (default: 2.0)")
    parser.add_argument("--max-dwell", type=float, default=4.5, help="Max seconds between reel steps (default: 4.5)")
    parser.add_argument("--cooldown", type=float, default=30.0, help="Cooldown seconds between channels sharing a profile")
    parser.add_argument("--pause-before-scan", action="store_true", help="Pause after opening each feed for manual login/Page check")
    parser.add_argument("--headless", action="store_true", help="Force headless Chrome (auto-enabled when DISPLAY is unset)")
    parser.add_argument("--min-views", type=int, default=0, help="Filter matched reels with views >= N")
    parser.add_argument("--max-followers", type=int, default=None, help="Filter matched reels with author followers < N")
    parser.add_argument("--no-enrich-followers", action="store_true", help="Skip Glasser follower lookup for missing author_followers")
    parser.add_argument(
        "--min-likes-enrich",
        type=int,
        default=500,
        help="Only invoke Glasser enrichment when likes > N (default: 500; 0 to disable)",
    )
    parser.add_argument(
        "--like-matched",
        action="store_true",
        help="Automatically drop a Like on all qualifying matched reels in the same run",
    )
    parser.add_argument("--from-file", type=Path, help="Offline replay from snapshot JSON file or snapshots directory")
    parser.add_argument("--out", type=Path, help="Output directory for run reports (default: local/research_db/inflow_research/runs)")
    parser.add_argument("--init-example", type=Path, help="Write a 3-topic x 3-channel example JSON config and exit")
    args = parser.parse_args(argv)

    if args.init_example:
        _write_example_channels(args.init_example)
        print(f"Wrote example channels config to {args.init_example}")
        return 0

    if not args.from_file and not args.channels:
        parser.error("Provide --channels <path> or --from-file <path> (or --init-example <path>).")

    channels: List[ChannelSpec] = load_channels_config(args.channels) if args.channels else []
    selected_topics = {
        t.strip()
        for raw in (args.topic or [])
        for t in str(raw).split(",")
        if t.strip()
    }
    if selected_topics and channels:
        channels = [c for c in channels if c.topic in selected_topics]
        if not channels:
            parser.error(f"No channels matched --topic {sorted(selected_topics)}.")
    cfg = InflowConfig(
        channels=channels,
        target_reels=max(1, args.limit),
        max_workers=max(1, args.workers),
        min_dwell_sec=max(0.2, args.min_dwell),
        max_dwell_sec=max(args.min_dwell, args.max_dwell),
        channel_cooldown_sec=max(0.0, args.cooldown),
        pause_before_scan=bool(args.pause_before_scan),
        headless=True if args.headless else None,
        min_views=max(0, args.min_views),
        max_followers=args.max_followers,
        enrich_followers=not bool(args.no_enrich_followers),
        min_likes_enrich=max(0, args.min_likes_enrich),
        like_matched=bool(args.like_matched),
    )
    if args.out:
        cfg.runs_dir = args.out

    report = run_inflow_research(cfg, from_path=args.from_file, out_dir=args.out)
    print(
        json.dumps(
            {
                "run_dir": report["run_dir"],
                "total_channels": report["total_channels"],
                "total_reels": report["total_reels"],
                "matched_count": report["matched_count"],
                "topics": list((report.get("topics") or {}).keys()),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
