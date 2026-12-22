"""Standardized typed I/O envelopes shared across research bricks and pipeline stages."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Literal, Optional

TimeRange = Literal["48h", "7d", "1m"]
TIME_RANGES: tuple[str, ...] = ("48h", "7d", "1m")
TIME_RANGE_HOURS: Dict[str, int] = {"48h": 48, "7d": 168, "1m": 720}
TIME_RANGE_GOOGLE_TRENDS: Dict[str, str] = {"48h": "7d", "7d": "7d", "1m": "1m"}
TIME_RANGE_TIKTOK_DAYS: Dict[str, int] = {"48h": 1, "7d": 7, "1m": 30}
TIME_RANGE_TIKTOK_SEARCH: Dict[str, str] = {"48h": "yesterday", "7d": "this-week", "1m": "this-month"}


def normalize_time_range(value: Optional[str], default: TimeRange = "7d") -> TimeRange:
    """Normalize a research time range to one of `48h`, `7d`, or `1m`."""
    raw = str(value or "").strip().lower()
    if raw in TIME_RANGES:
        return raw  # type: ignore[return-value]
    return default


@dataclass
class CreatorRef:
    """Normalized creator/channel reference passed between discovery and in-depth stages."""

    handle: str
    platform: str = ""
    url: str = ""
    name: str = ""
    followers: Optional[int] = None
    source: str = ""
    page_id: str = ""
    content_line: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)

    def key(self) -> str:
        plat = self.platform.strip().lower()
        ident = (self.handle or self.url).strip().lower().lstrip("@")
        return f"{plat}:{ident}" if plat else ident

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ContentItem:
    """Normalized video/post record flowing from discovery/in-depth -> outlier -> video."""

    url: str
    platform: str = ""
    handle: str = ""
    title: str = ""
    video_id: str = ""
    views: int = 0
    followers: Optional[int] = None
    likes: Optional[int] = None
    comments: Optional[int] = None
    shares: Optional[int] = None
    published_at: str = ""
    format: str = ""
    median_views: Optional[float] = None
    outlier_ratio: Optional[float] = None
    is_outlier: bool = False
    transcript: str = ""
    analysis: Dict[str, Any] = field(default_factory=dict)
    source: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)

    def key(self) -> str:
        return (self.url or self.video_id).strip()

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class StageResult:
    """Uniform output envelope returned by every research brick."""

    stage: str
    creators: List[CreatorRef] = field(default_factory=list)
    items: List[ContentItem] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)
    artifacts: Dict[str, Any] = field(default_factory=dict)
    hits: List[Dict[str, Any]] = field(default_factory=list)
    misses: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stage": self.stage,
            "creators": [c.to_dict() for c in self.creators],
            "items": [it.to_dict() for it in self.items],
            "metrics": self.metrics,
            "artifacts": self.artifacts,
            "hit_count": len(self.hits),
            "miss_count": len(self.misses),
            "hits": list(self.hits),
            "misses": list(self.misses),
            "errors": list(self.errors),
        }


@dataclass
class PipelineState:
    """Mutable state carried and merged across Lego pipeline steps."""

    creators: List[CreatorRef] = field(default_factory=list)
    items: List[ContentItem] = field(default_factory=list)
    stage_outputs: Dict[str, Any] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)

    def merge(self, result: StageResult) -> None:
        """Merge creators and items by normalized key, updating enriched fields in place."""
        creator_idx: Dict[str, int] = {c.key(): i for i, c in enumerate(self.creators) if c.key()}
        for c in result.creators:
            k = c.key()
            if not k:
                continue
            if k in creator_idx:
                cur = self.creators[creator_idx[k]]
                if not cur.url and c.url:
                    cur.url = c.url
                if not cur.name and c.name:
                    cur.name = c.name
                if cur.followers is None and c.followers is not None:
                    cur.followers = c.followers
                if c.meta:
                    cur.meta.update(c.meta)
            else:
                creator_idx[k] = len(self.creators)
                self.creators.append(c)

        item_idx: Dict[str, int] = {it.key(): i for i, it in enumerate(self.items) if it.key()}
        for it in result.items:
            k = it.key()
            if not k:
                continue
            if k in item_idx:
                cur = self.items[item_idx[k]]
                if it.views and not cur.views:
                    cur.views = it.views
                if it.followers is not None and cur.followers is None:
                    cur.followers = it.followers
                if it.format and not cur.format:
                    cur.format = it.format
                if it.median_views is not None:
                    cur.median_views = it.median_views
                if it.outlier_ratio is not None:
                    cur.outlier_ratio = it.outlier_ratio
                if it.is_outlier:
                    cur.is_outlier = True
                if it.transcript:
                    cur.transcript = it.transcript
                if it.analysis:
                    cur.analysis.update(it.analysis)
                if it.raw:
                    cur.raw.update(it.raw)
            else:
                item_idx[k] = len(self.items)
                self.items.append(it)

        self.stage_outputs[result.stage] = {
            "metrics": result.metrics,
            "artifacts": result.artifacts,
            "creators_added": len(result.creators),
            "items_added": len(result.items),
            "hit_count": len(result.hits),
            "miss_count": len(result.misses),
            "hits": list(result.hits),
            "misses": list(result.misses),
        }
        self.errors.extend(result.errors)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "creators": [c.to_dict() for c in self.creators],
            "items": [it.to_dict() for it in self.items],
            "stage_outputs": self.stage_outputs,
            "errors": list(self.errors),
        }
