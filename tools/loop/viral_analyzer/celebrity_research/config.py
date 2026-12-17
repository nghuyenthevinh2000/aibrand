"""Configuration, geo/window presets, activity rules, and roster loader for celebrity_research."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from loop.viral_analyzer.cache import default_runs_root

DEFAULT_PLATFORMS: Tuple[str, ...] = ("youtube", "google", "tiktok")
SUPPORTED_PLATFORMS: Tuple[str, ...] = ("youtube", "google", "tiktok", "instagram", "facebook")
DEFAULT_MIN_VIEWS = 100_000

GEO_PRESETS: Dict[str, Dict[str, Any]] = {
    "global": {
        "gl": "us",
        "hl": "en",
        "region": "US",
        "activity_terms": ("podcast", "interview", "keynote", "conference", "announcement"),
    },
    "vn": {
        "gl": "vn",
        "hl": "vi",
        "region": "VN",
        "activity_terms": ("podcast", "phỏng vấn", "hội nghị", "ra mắt", "công bố"),
    },
}

_GEO_ALIASES: Dict[str, str] = {
    "vietnam": "vn",
    "viet nam": "vn",
    "việt nam": "vn",
    "vn": "vn",
    "global": "global",
    "world": "global",
    "worldwide": "global",
}

WINDOW_PRESETS: Dict[str, Dict[str, Any]] = {
    "day": {
        "max_age_days": 1,
        "youtube_upload_date": "today",
        "tiktok_date_posted": "yesterday",
        "instagram_date_posted": "last-week",
        "serper_tbs": "qdr:d",
    },
    "week": {
        "max_age_days": 7,
        "youtube_upload_date": "this_week",
        "tiktok_date_posted": "this-week",
        "instagram_date_posted": "last-week",
        "serper_tbs": "qdr:w",
    },
    "month": {
        "max_age_days": 30,
        "youtube_upload_date": "this_month",
        "tiktok_date_posted": "this-month",
        "instagram_date_posted": "last-month",
        "serper_tbs": "qdr:m",
    },
}

ACTIVITY_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    (
        "podcast",
        (
            "podcast",
            "interview",
            "phỏng vấn",
            "talkshow",
            "talk show",
            "trò chuyện",
            "have a sip",
            "vietcetera",
            "lex fridman",
            "joe rogan",
            "full episode",
        ),
    ),
    (
        "conference",
        (
            "conference",
            "keynote",
            "summit",
            "panel",
            "fireside",
            "symposium",
            "hội nghị",
            "diễn thuyết",
            "tọa đàm",
            "ted talk",
            "tedx",
        ),
    ),
    (
        "announcement",
        (
            "announce",
            "announcement",
            "launch",
            "reveal",
            "unveil",
            "release",
            "teaser",
            "trailer",
            "ra mắt",
            "công bố",
            "thông báo",
            "chính thức",
            "mv ",
        ),
    ),
    (
        "livestream_qa",
        ("livestream", "live stream", "ama", "q&a", "spaces", "town hall", "trực tiếp"),
    ),
)


def resolve_geo(
    geo: str,
    gl: Optional[str] = None,
    hl: Optional[str] = None,
    region: Optional[str] = None,
) -> Dict[str, Any]:
    """Normalize geo string to Glasser search parameters (gl, hl, region, activity_terms)."""
    raw = (geo or "global").strip().lower()
    canonical = _GEO_ALIASES.get(raw, raw)
    if canonical in GEO_PRESETS:
        base = dict(GEO_PRESETS[canonical])
        base["geo"] = canonical
    elif len(canonical) == 2 and canonical.isalpha():
        base = {
            "geo": canonical,
            "gl": canonical.lower(),
            "hl": "en",
            "region": canonical.upper(),
            "activity_terms": GEO_PRESETS["global"]["activity_terms"],
        }
    else:
        base = dict(GEO_PRESETS["global"])
        base["geo"] = raw or "global"
    if gl:
        base["gl"] = gl.strip().lower()
    if hl:
        base["hl"] = hl.strip().lower()
    if region:
        base["region"] = region.strip().upper()
    return base


def resolve_window(window: str = "week", max_age_days: Optional[int] = None) -> Dict[str, Any]:
    """Resolve recency window preset and exact max_age_days cutoff."""
    if max_age_days is not None:
        days = max(1, int(max_age_days))
        key = "day" if days <= 1 else ("week" if days <= 7 else "month")
        preset = dict(WINDOW_PRESETS[key])
        preset["window"] = key
        preset["max_age_days"] = days
        return preset
    key = (window or "week").strip().lower()
    if key not in WINDOW_PRESETS:
        raise ValueError(f"Unsupported window {window!r}; expected one of {tuple(WINDOW_PRESETS)}.")
    preset = dict(WINDOW_PRESETS[key])
    preset["window"] = key
    return preset


@dataclass(frozen=True)
class CelebritySpec:
    """One celebrity target with geography coverage and optional channel/platform overrides."""

    name: str
    geo: str = "global"
    category: str = ""
    aliases: Tuple[str, ...] = ()
    activity_types: Tuple[str, ...] = ()
    platforms: Tuple[str, ...] = ()
    profile_urls: Tuple[str, ...] = ()
    gl: Optional[str] = None
    hl: Optional[str] = None
    region: Optional[str] = None


@dataclass
class CelebrityResearchConfig:
    """Execution parameters for celebrity_research scans."""

    celebrities: List[CelebritySpec] = field(default_factory=list)
    platforms: Tuple[str, ...] = DEFAULT_PLATFORMS
    window: str = "week"
    max_age_days: Optional[int] = None
    strict_date: bool = False
    include_profiles: bool = True
    enrich: bool = True
    min_views: int = DEFAULT_MIN_VIEWS
    max_queries_per_celebrity: int = 2
    runs_dir: Path = field(default_factory=lambda: default_runs_root() / "celebrity_research")
    output_path: Path = Path("local/research_db/celebrity_research/latest.json")
    glasser_task: Optional[str] = None
    max_workers: int = 4


def _parse_celebrity_entry(raw: Dict[str, Any]) -> CelebritySpec:
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ValueError("Celebrity entry requires a non-empty 'name'.")
    geo = str(raw.get("geo") or "global").strip() or "global"
    aliases = tuple(str(a).strip() for a in (raw.get("aliases") or ()) if str(a).strip())
    activity_types = tuple(
        str(t).strip().lower() for t in (raw.get("activity_types") or ()) if str(t).strip()
    )
    plats = tuple(
        str(p).strip().lower() for p in (raw.get("platforms") or ()) if str(p).strip()
    )
    for p in plats:
        if p not in SUPPORTED_PLATFORMS:
            raise ValueError(f"Unsupported platform {p!r} for celebrity {name!r}.")
    profile_urls = tuple(str(u).strip() for u in (raw.get("profile_urls") or ()) if str(u).strip())
    return CelebritySpec(
        name=name,
        geo=geo,
        category=str(raw.get("category") or "").strip().lower(),
        aliases=aliases,
        activity_types=activity_types,
        platforms=plats,
        profile_urls=profile_urls,
        gl=str(raw["gl"]).strip() if raw.get("gl") else None,
        hl=str(raw["hl"]).strip() if raw.get("hl") else None,
        region=str(raw["region"]).strip() if raw.get("region") else None,
    )


def load_celebrities_config(path: Path) -> List[CelebritySpec]:
    """Load CelebritySpec list from JSON (list or {'celebrities': [...]})."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    entries = data.get("celebrities") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise ValueError(f"Expected list or {{'celebrities': [...]}} in {path}.")
    return [_parse_celebrity_entry(e) for e in entries if isinstance(e, dict)]
