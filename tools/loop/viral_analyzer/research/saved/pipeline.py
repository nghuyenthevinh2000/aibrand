"""Stage 1 discovery brick: read creators and optional cached items from saved DB files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from loop.viral_analyzer.research.contracts import ContentItem, CreatorRef, StageResult

DEFAULT_CREATORS_DB = Path("local/research_db/outlier_research/creators.json")


def load_saved_creators(
    creators_db: Path | str = DEFAULT_CREATORS_DB,
    *,
    page_id: Optional[str] = None,
    content_line: Optional[str] = None,
    include_inactive: bool = False,
    misses: Optional[List[Dict[str, Any]]] = None,
) -> List[CreatorRef]:
    """Load creator references from a saved ``creators.json`` database."""
    path = Path(creators_db)
    if not path.is_file():
        if misses is not None:
            misses.append({"creators_db": str(path), "reason": "file_not_found"})
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    lines = raw.get("content_lines") if isinstance(raw, dict) else None
    out: List[CreatorRef] = []

    def _record_miss(entry: Dict[str, Any], reason: str) -> None:
        if misses is not None:
            misses.append({
                "handle": str(entry.get("handle") or entry.get("name") or ""),
                "platform": str(entry.get("platform") or "").strip().lower(),
                "reason": reason,
            })

    if isinstance(lines, dict):
        for line_key, block in lines.items():
            if not isinstance(block, dict):
                continue
            blk_page = str(block.get("page_id") or "")
            if page_id and blk_page != page_id:
                for c in block.get("creators") or []:
                    if isinstance(c, dict):
                        _record_miss(c, "page_mismatch")
                continue
            if content_line and line_key != content_line:
                for c in block.get("creators") or []:
                    if isinstance(c, dict):
                        _record_miss(c, "content_line_mismatch")
                continue
            for c in block.get("creators") or []:
                if not isinstance(c, dict):
                    continue
                if not include_inactive and c.get("active", True) is False:
                    _record_miss(c, "inactive")
                    continue
                handle = str(c.get("handle") or c.get("name") or "").strip()
                url = str(c.get("url") or "").strip()
                if not handle and not url:
                    _record_miss(c, "missing_id")
                    continue
                out.append(
                    CreatorRef(
                        handle=handle,
                        platform=str(c.get("platform") or "").strip().lower(),
                        url=url,
                        name=str(c.get("name") or handle),
                        followers=int(c["followers"]) if c.get("followers") is not None else None,
                        source="saved",
                        page_id=blk_page,
                        content_line=str(line_key),
                        meta={k: v for k, v in c.items() if k not in ("handle", "platform", "url", "name", "followers")},
                    )
                )
    elif isinstance(raw, list):
        for c in raw:
            if not isinstance(c, dict):
                continue
            if page_id and str(c.get("page_id") or "") != page_id:
                _record_miss(c, "page_mismatch")
                continue
            if not include_inactive and c.get("active", True) is False:
                _record_miss(c, "inactive")
                continue
            handle = str(c.get("handle") or c.get("name") or "").strip()
            url = str(c.get("url") or "").strip()
            if not handle and not url:
                _record_miss(c, "missing_id")
                continue
            out.append(
                CreatorRef(
                    handle=handle,
                    platform=str(c.get("platform") or "").strip().lower(),
                    url=url,
                    name=str(c.get("name") or handle),
                    followers=int(c["followers"]) if c.get("followers") is not None else None,
                    source="saved",
                    page_id=str(c.get("page_id") or ""),
                    content_line=str(c.get("content_line") or ""),
                )
            )
    return out


def run_saved_research(config: Optional[Dict[str, Any]] = None) -> StageResult:
    """Execute the saved DB discovery step and return a ``StageResult``."""
    cfg = config or {}
    db_path = Path(cfg.get("creators_db") or DEFAULT_CREATORS_DB)
    misses: List[Dict[str, Any]] = []
    creators = load_saved_creators(
        db_path,
        page_id=cfg.get("page_id") or cfg.get("page"),
        content_line=cfg.get("content_line"),
        include_inactive=bool(cfg.get("include_inactive", False)),
        misses=misses,
    )
    hits = [{"key": c.key(), "handle": c.handle, "platform": c.platform} for c in creators]

    items: List[ContentItem] = []
    items_path = cfg.get("items_path")
    if items_path and Path(items_path).is_file():
        payload = json.loads(Path(items_path).read_text(encoding="utf-8"))
        for p in (payload.get("posts") or payload.get("items") or []):
            url = str(p.get("url") or "").strip()
            if not url:
                continue
            items.append(
                ContentItem(
                    url=url,
                    platform=str(p.get("platform") or "").lower(),
                    handle=str(p.get("handle") or ""),
                    title=str(p.get("title") or ""),
                    views=int(p.get("views") or 0),
                    followers=int(p["followers"]) if p.get("followers") is not None else None,
                    shares=int(p["shares"]) if p.get("shares") is not None else None,
                    format=str(p.get("format") or ""),
                    median_views=float(p["median_views"]) if p.get("median_views") is not None else None,
                    outlier_ratio=float(p["outlier_ratio"]) if p.get("outlier_ratio") is not None else None,
                    is_outlier=bool(p.get("is_outlier", False)),
                    source="saved",
                    raw=dict(p),
                )
            )

    return StageResult(
        stage="saved",
        creators=creators,
        items=items,
        metrics={"creators": len(creators), "items": len(items)},
        artifacts={"creators_db": str(db_path)},
        hits=hits,
        misses=misses,
    )
