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


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build gsheets mutate batch JSON from outlier report or DB")
    parser.add_argument("--in", dest="in_path", type=Path, help="Input report JSON from pipeline.py")
    parser.add_argument("--dsn", default=os.environ.get("DATABASE_URL", ""), help="Postgres DSN if --in is omitted")
    parser.add_argument("--sheet-name", default=DEFAULT_SHEET_NAME, help="Target niche sheet name (default: AI)")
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

    export_gsheet_batch(report, args.out, sheet_name=args.sheet_name, include_params=not args.no_params)
    print(json.dumps({"out": str(args.out), "spreadsheet_id": DEFAULT_SPREADSHEET_ID, "sheet": args.sheet_name, **report.get("stats", {})}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
