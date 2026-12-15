"""Format outlier pipeline output into `gsheets mutate batch` JSON."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from loop.viral_analyzer.outlier_research.pipeline import run_outlier_pipeline
from loop.viral_analyzer.runtime import atomic_write_json

DEFAULT_SPREADSHEET_ID = "1jgdzeyfW2uNlBPxMQYzfBu_XswDzVWtXwqe2z1Uonw0"
DEFAULT_OUT_PATH = Path("local/outlier_gsheet_batch.json")
DEFAULT_SHEET_NAME = "AI"
DEFAULT_REACTIONS_SHEET = "Reactions"
REACTION_HEADERS = [
    "Video URL",
    "Views",
    "Outlier Ratio",
    "Duration (s)",
    "Comments Scored",
    "Avg Intensity (0-3)",
    "Top Emotion",
    "Top Emotion Freq (%)",
    "Top Emotion Intensity",
    "Main Subject",
]
SIGNAL_HEADERS = [
    "Signal Type",
    "Query / Topic",
    "Growth / Detail",
    "Source",
]
MATRIX_HEADERS = [
    "Emotion",
    "Frequency (Count)",
    "Frequency (%)",
    "Avg Intensity (0-3)",
    "Peak Intensity",
    "Power (Freq×Int)",
    "Total Likes",
    "Total Replies",
    "Top Sample Quotes",
]
HIGH_INTENSITY_HEADERS = [
    "Emotion",
    "Intensity (0-3)",
    "Likes",
    "Replies",
    "Heat (R/L)",
    "Author",
    "Comment Text",
]
POST_HEADERS = [
    "Week",
    "Date",
    "Creator Handle",
    "Platform",
    "Format",
    "Video URL",
    "Views",
    "Shares + Saves",
    "Creator Followers",
    "Creator Median Views",
    "Outlier Ratio (Views/Median)",
    "Views / Follower",
    "Share+Save Rate",
    "Is Outlier?",
    "ICP Fit (1-10)",
    "Notes",
    "V/F > 1?",
]


def build_gsheet_batch(
    report: Dict[str, Any],
    sheet_name: str = DEFAULT_SHEET_NAME,
    include_params: bool = True,
) -> List[Dict[str, Any]]:
    """Convert an outlier report dict into `gsheets mutate batch` operations."""
    param_rows: List[List[Any]] = [
        ["Parameter", "Value", "Description"],
        ["Outlier Ratio Threshold (x)", 3, f"Min Views/Median to flag Is Outlier? in {sheet_name}"],
        ["V/F Ratio Threshold", 1, f"Min Views/Follower to flag V/F > Threshold? in {sheet_name}"],
        ["Small Account Max Followers", 50000, "Max followers for small-account filtering"],
    ]

    post_rows = []
    for idx, p in enumerate(report.get("posts", []), start=2):
        post_rows.append([
            p["week"],
            p["date"],
            p["handle"],
            p["platform"],
            p.get("niche") or p["format"],
            p["url"],
            p["views"],
            p["shares"],
            p["followers"] if p.get("followers") is not None else "",
            p["median_views"] if p.get("median_views") is not None else "",
            f'=IF(OR(G{idx}="",J{idx}="",J{idx}=0),"",G{idx}/J{idx})',
            f'=IF(OR(G{idx}="",I{idx}="",I{idx}=0),"",G{idx}/I{idx})',
            f'=IF(OR(G{idx}="",H{idx}="",G{idx}=0),"",H{idx}/G{idx})',
            f'=IF(K{idx}="","",IF(K{idx}>=Parameters!$B$2,"Yes","No"))',
            p.get("icp_fit", ""),
            p["title"],
            f'=IF(L{idx}="","",IF(L{idx}>Parameters!$B$3,"Yes","No"))',
        ])

    ops: List[Dict[str, Any]] = [
        {"op": "clear", "range": f"{sheet_name}!A1:Q1000"},
        {"op": "write", "range": f"{sheet_name}!A1", "data": [POST_HEADERS, *post_rows]},
    ]
    if include_params:
        ops.extend([
            {"op": "clear", "range": "Parameters!A1:C20"},
            {"op": "write", "range": "Parameters!A1", "data": param_rows},
        ])
    return ops


def _pad_row(row: List[Any], width: int = 11) -> List[Any]:
    return (row + [""] * max(0, width - len(row)))[:width]


def build_reactions_batch(
    report: Dict[str, Any],
    sheet_name: str = DEFAULT_REACTIONS_SHEET,
) -> List[Dict[str, Any]]:
    """Convert enriched outlier posts into self-contained per-video blocks for `gsheets mutate batch`."""
    rows: List[List[Any]] = []
    enriched = [
        p for p in report.get("posts", [])
        if p.get("intensity_summary") or p.get("emotion_matrix") or p.get("high_intensity_comments")
    ]

    for idx, p in enumerate(enriched, 1):
        isum = p.get("intensity_summary") or {}
        main_subject = str(p.get("main_subject") or "")

        views_val = int(p.get("views") or 0)
        ratio_val = p.get("outlier_ratio")
        ratio_str = f"{ratio_val}x" if ratio_val is not None else ""
        rows.append(_pad_row([
            f"Video #{idx} — {p.get('date', '')} | {p.get('handle', '')} | {views_val:,} views ({ratio_str})"
        ]))
        rows.append(_pad_row(REACTION_HEADERS))
        rows.append(_pad_row([
            p.get("url", ""),
            views_val,
            ratio_val if ratio_val is not None else "",
            p.get("duration_sec", ""),
            isum.get("total_scored", 0),
            isum.get("avg_intensity", 0.0),
            isum.get("top_emotion", ""),
            isum.get("top_emotion_freq_pct", 0.0),
            isum.get("top_emotion_avg_intensity", 0.0),
            main_subject,
        ]))

        matrix = p.get("emotion_matrix") or []
        if matrix:
            rows.append(_pad_row(["Emotion Intensity × Frequency"]))
            rows.append(_pad_row(MATRIX_HEADERS))
            for m in matrix:
                quotes = " | ".join(
                    str(q.get("text") or "")[:120]
                    for q in (m.get("sample_quotes") or [])[:2]
                    if q.get("text")
                )
                rows.append(_pad_row([
                    m.get("emotion", ""),
                    m.get("frequency_count", 0),
                    m.get("frequency_pct", 0.0),
                    m.get("avg_intensity", 0.0),
                    m.get("peak_intensity", 0.0),
                    m.get("power_score", 0.0),
                    m.get("total_likes", 0),
                    m.get("total_replies", 0),
                    quotes,
                ]))

        rt = p.get("rising_trends") or {}
        ac = p.get("autocomplete_suggestions") or []
        signal_rows: List[List[Any]] = []
        for q in (rt.get("rising_queries") or [])[:6]:
            signal_rows.append(_pad_row([
                "Rising Query",
                q.get("query", ""),
                f"{int(q.get('growth_pct') or 0):,}% growth",
                "Google Trends (DataForSEO)",
            ]))
        for t in (rt.get("rising_topics") or [])[:5]:
            tt = f" ({t['topic_type']})" if t.get("topic_type") else ""
            signal_rows.append(_pad_row([
                "Rising Topic",
                t.get("title", ""),
                f"{int(t.get('growth_pct') or 0):,}% growth{tt}",
                "Google Trends (DataForSEO)",
            ]))
        for s in ac[:8]:
            signal_rows.append(_pad_row([
                "Autocomplete",
                s,
                "Live Google suggestion",
                "Google Autocomplete (AnyAPI)",
            ]))
        if signal_rows:
            rows.append(_pad_row([f"Rising Search Demand (Next-Video Signals for: {main_subject})"]))
            rows.append(_pad_row(SIGNAL_HEADERS))
            rows.extend(signal_rows)

        high_comments = (p.get("high_intensity_comments") or [])[:10]
        if high_comments:
            rows.append(_pad_row(["Top High-Intensity Comments"]))
            rows.append(_pad_row(HIGH_INTENSITY_HEADERS))
            for hc in high_comments:
                rows.append(_pad_row([
                    hc.get("emotion", ""),
                    hc.get("emotional_intensity", 0.0),
                    hc.get("likes", 0),
                    hc.get("replies", 0),
                    hc.get("heat_score", 0.0),
                    hc.get("author", ""),
                    str(hc.get("text") or "")[:280],
                ]))

        rows.extend([_pad_row([]), _pad_row([])])

    while len(rows) < 75:
        rows.append(_pad_row([]))

    return [{"op": "write", "range": f"{sheet_name}!A1", "data": rows}]


def export_gsheet_batch(
    report: Dict[str, Any],
    out_path: Path,
    sheet_name: str = DEFAULT_SHEET_NAME,
    include_params: bool = True,
) -> List[Dict[str, Any]]:
    ops = build_gsheet_batch(report, sheet_name=sheet_name, include_params=include_params)
    atomic_write_json(out_path, ops)
    return ops


def _self_test() -> None:
    ops = build_gsheet_batch({
        "posts": [
            {
                "week": "2026-W50",
                "date": "2026-12-08",
                "handle": "alice",
                "platform": "Instagram",
                "format": "Review / Demo",
                "niche": "Review sản phẩm AI",
                "url": "https://www.instagram.com/reel/1",
                "views": 50000,
                "shares": 120,
                "followers": 10000,
                "median_views": 3000,
                "icp_fit": 9,
                "title": "Demo",
            }
        ],
    })
    assert len(ops) == 4
    assert ops[1]["data"][0] == POST_HEADERS
    row = ops[1]["data"][1]
    assert row[4] == "Review sản phẩm AI" and row[8] == 10000 and row[9] == 3000
    assert row[13] == '=IF(K2="","",IF(K2>=Parameters!$B$2,"Yes","No"))'
    assert row[16] == '=IF(L2="","",IF(L2>Parameters!$B$3,"Yes","No"))'

    rx_ops = build_reactions_batch({
        "subjects": ["Phạm Hy Hiếu"],
        "posts": [{
            "date": "2026-12-12",
            "handle": "Ý tưởng Ứng dụng AI",
            "url": "https://www.facebook.com/reel/1",
            "views": 1100000,
            "outlier_ratio": 1381.91,
            "main_subject": "Phạm Hy Hiếu",
            "rising_trends": {
                "rising_queries": [{"query": "tiến sĩ hiếu", "growth_pct": 1211750}],
                "rising_topics": [{"title": "Elon Musk", "topic_type": "Person", "growth_pct": 305100}],
            },
            "autocomplete_suggestions": ["phạm hy hiếu phốt"],
            "intensity_summary": {
                "total_scored": 50,
                "avg_intensity": 1.9,
                "top_emotion": "Anger / Mockery",
                "top_emotion_freq_pct": 42.0,
                "top_emotion_avg_intensity": 2.2,
            },
            "emotion_matrix": [{
                "emotion": "Anger / Mockery",
                "frequency_count": 21,
                "frequency_pct": 42.0,
                "avg_intensity": 2.2,
                "peak_intensity": 2.8,
                "power_score": 9.24,
                "total_likes": 215,
                "total_replies": 105,
                "sample_quotes": [{"text": "Nổ nữa đi cưng"}],
            }],
            "high_intensity_comments": [{
                "author": "User A",
                "emotion": "Anger / Mockery",
                "emotional_intensity": 2.8,
                "likes": 58,
                "replies": 58,
                "heat_score": 1.0,
                "text": "Nổ nữa đi cưng",
            }],
        }],
    })
    assert len(rx_ops) == 1 and rx_ops[0]["op"] == "write" and rx_ops[0]["range"] == "Reactions!A1"
    rx_data = rx_ops[0]["data"]
    assert rx_data[0][0].startswith("Video #1 — 2026-12-12 | Ý tưởng Ứng dụng AI")
    assert rx_data[1][:10] == REACTION_HEADERS
    assert rx_data[2][5] == 1.9 and rx_data[2][6] == "Anger / Mockery" and rx_data[2][9] == "Phạm Hy Hiếu"
    assert any(r[0] == "Emotion Intensity × Frequency" for r in rx_data)
    assert any(str(r[0]).startswith("Rising Search Demand") for r in rx_data)
    assert any(r[0] == "Rising Query" and r[1] == "tiến sĩ hiếu" for r in rx_data)
    assert any(r[0] == "Top High-Intensity Comments" for r in rx_data)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build gsheets mutate batch JSON from outlier report or DB")
    parser.add_argument("--in", dest="in_path", type=Path, help="Input report JSON from pipeline.py")
    parser.add_argument("--dsn", default=os.environ.get("DATABASE_URL", ""), help="Postgres DSN if --in is omitted")
    parser.add_argument("--sheet-name", default=DEFAULT_SHEET_NAME, help="Target niche sheet name (default: AI)")
    parser.add_argument("--reactions-only", action="store_true", help="Export only the Reactions tab batch JSON")
    parser.add_argument("--reactions-sheet", default=DEFAULT_REACTIONS_SHEET, help="Target Reactions tab name")
    parser.add_argument("--no-params", action="store_true", help="Skip overwriting the Parameters sheet")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_PATH, help="Output gsheets batch JSON path")
    parser.add_argument("--self-test", action="store_true", help="Run offline assert check and exit")
    args = parser.parse_args(argv)

    if args.self_test:
        _self_test()
        print("gsheet self-test passed")
        return 0

    if args.in_path:
        report = json.loads(args.in_path.read_text(encoding="utf-8"))
    elif args.dsn:
        report = run_outlier_pipeline(args.dsn)
    else:
        parser.error("Provide --in <report.json> or --dsn / DATABASE_URL")

    if args.reactions_only:
        ops = build_reactions_batch(report, sheet_name=args.reactions_sheet)
        atomic_write_json(args.out, ops)
        print(json.dumps({
            "out": str(args.out),
            "spreadsheet_id": DEFAULT_SPREADSHEET_ID,
            "sheet": args.reactions_sheet,
            "rows": len(ops[0]["data"]),
        }))
        return 0

    export_gsheet_batch(report, args.out, sheet_name=args.sheet_name, include_params=not args.no_params)
    print(json.dumps({"out": str(args.out), "spreadsheet_id": DEFAULT_SPREADSHEET_ID, "sheet": args.sheet_name, **report.get("stats", {})}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
