"""Pure-stdlib declarative platform registry, URL/handle parsers, and endpoint routing."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

from loop.viral_analyzer.collect.urls import (
    SHORT_REDIRECT_MARKERS as _SHORT_REDIRECT_MARKERS,
    is_short_redirect_url as _is_short_redirect_url,
    resolve_short_url,
)

SUPPORTED_PLATFORMS = ("facebook", "youtube", "tiktok", "instagram")


@dataclass(frozen=True)
class PlatformSpec:
    """Declarative specification for one supported social/video platform."""

    name: str
    domains: Tuple[str, ...]
    reel_patterns: Tuple[re.Pattern[str], ...]
    handle_fn: Callable[[str], Tuple[str, str]]
    fallback_url_fn: Callable[[str, str], str]
    default_profile_url_fn: Optional[Callable[[str], str]] = None
    profile_query_fn: Optional[Callable[[str, str, Any], Tuple[str, str, int, Dict[str, Any]]]] = None
    search_queries_fn: Optional[Callable[[str], List[Tuple[str, str, int, Dict[str, Any], str]]]] = None
    transcript_endpoint: Optional[Tuple[str, int]] = None
    transcript_url_re: Optional[re.Pattern[str]] = None
    normalize_profile_fn: Optional[Callable[[Any, str], List[Dict[str, Any]]]] = None
    normalize_search_fn: Optional[Callable[..., List[Dict[str, Any]]]] = None
    canonicalize_url_fn: Optional[Callable[[re.Match[str], str], str]] = None
    profile_meta_query_fn: Optional[Callable[[str, str], Tuple[str, str, int, Dict[str, Any], str]]] = None
    extract_profile_meta_fn: Optional[Callable[..., Dict[str, Any]]] = None
    parse_followers_html_fn: Optional[Callable[[str], int]] = None
    parse_engagement_html_fn: Optional[Callable[[str], Dict[str, Any]]] = None
    extract_transcript_fn: Optional[Callable[[Dict[str, Any]], Optional[str]]] = None
    reels_tab_url_fn: Optional[Callable[[str], str]] = None
    parse_profile_reels_dom_fn: Optional[Callable[[str, Sequence[Dict[str, Any]]], Tuple[Optional[int], Dict[str, int]]]] = None
    parse_top_videos_html_fn: Optional[Callable[..., List[Dict[str, Any]]]] = None
    fetch_headers_fn: Optional[Callable[[], Dict[str, str]]] = None
    normalize_author_url_fn: Optional[Callable[[str], str]] = None


PLATFORMS_REGISTRY: Dict[str, PlatformSpec] = {}
REEL_PATTERNS: List[re.Pattern[str]] = []


def _sync_reel_patterns() -> None:
    patterns: List[re.Pattern[str]] = []
    for spec in PLATFORMS_REGISTRY.values():
        patterns.extend(spec.reel_patterns)
    REEL_PATTERNS[:] = patterns


def register_platform(spec: PlatformSpec) -> PlatformSpec:
    """Register or replace a PlatformSpec and refresh compiled URL patterns."""
    PLATFORMS_REGISTRY[spec.name.strip().lower()] = spec
    _sync_reel_patterns()
    return spec


def unregister_platform(name: str) -> Optional[PlatformSpec]:
    """Remove a registered PlatformSpec (primarily for tests) and refresh patterns."""
    removed = PLATFORMS_REGISTRY.pop(name.strip().lower(), None)
    _sync_reel_patterns()
    return removed


def get_platform(name: str) -> Optional[PlatformSpec]:
    """Return PlatformSpec by normalized platform name."""
    return PLATFORMS_REGISTRY.get((name or "").strip().lower())


def detect_platform(url: str) -> str:
    """Identify social platform from a URL."""
    lowered = (url or "").lower()
    for spec in PLATFORMS_REGISTRY.values():
        if any(dom in lowered for dom in spec.domains):
            return spec.name
    return "web"


def social_handle(url: str) -> Tuple[str, str]:
    """Return (handle, canonical_url) preserving platform URLs."""
    cleaned = (url or "").strip()
    if not cleaned.lower().startswith(("http://", "https://")):
        return cleaned or "unknown", cleaned
    platform = detect_platform(cleaned)
    spec = get_platform(platform)
    if spec is not None:
        return spec.handle_fn(cleaned)
    parsed = urlparse(cleaned)
    parts = [part for part in parsed.path.split("/") if part]
    return (parts[0] if parts else parsed.netloc or platform), cleaned


def canonicalize_reel_url(
    url: str,
    resolve_redirects: bool = True,
    resolver: Optional[Callable[[str], str]] = None,
) -> Optional[Tuple[str, str]]:
    """Clean tracking params from Reel URL and detect platform."""
    if not url:
        return None
    resolve_fn = resolver or resolve_short_url
    target_url = resolve_fn(url) if resolve_redirects else url
    for spec in PLATFORMS_REGISTRY.values():
        for pattern in spec.reel_patterns:
            match = pattern.search(target_url)
            if match:
                if spec.canonicalize_url_fn is not None:
                    return spec.canonicalize_url_fn(match, target_url), spec.name
                return match.group(0).rstrip("/"), spec.name
    return None


def is_reel_url(url: str) -> bool:
    """Return True if the URL points directly to an individual Reel or video."""
    if not url:
        return False
    return any(p.search(url) for spec in PLATFORMS_REGISTRY.values() for p in spec.reel_patterns)


def extract_video_id(url: str) -> Optional[str]:
    """Extract numeric or alphanumeric video ID from a reel/video URL."""
    if not url:
        return None
    for spec in PLATFORMS_REGISTRY.values():
        for pattern in spec.reel_patterns:
            m = pattern.search(url)
            if m and m.groups():
                return m.group(1)
    return None


def fallback_video_url(platform: str, video_id: str, author_handle: str = "") -> str:
    """Build a canonical platform video URL from platform, video_id, and optional handle."""
    vid = str(video_id or "").strip()
    if not vid:
        return ""
    spec = get_platform(platform) or get_platform("facebook")
    if spec is not None:
        return spec.fallback_url_fn(vid, author_handle)
    return f"https://www.facebook.com/reel/{vid}"


def default_profile_url(platform: str, handle: str) -> str:
    """Build a canonical creator profile URL from platform and handle."""
    spec = get_platform(platform) or get_platform("facebook")
    if spec is not None and spec.default_profile_url_fn is not None:
        return spec.default_profile_url_fn(handle)
    return f"https://www.facebook.com/{handle}"


def resolve_transcript_endpoint(reel_url: str) -> Optional[Tuple[str, str, int]]:
    """Map an individual video URL to (platform, gl_endpoint, endpoint_version)."""
    cleaned = (reel_url or "").strip()
    if not cleaned:
        return None
    for spec in PLATFORMS_REGISTRY.values():
        if spec.transcript_endpoint and spec.transcript_url_re and spec.transcript_url_re.match(cleaned):
            ep, ver = spec.transcript_endpoint
            return (spec.name, ep, ver)
    return None


# Register built-in platform packages (each owns its PlatformSpec).
from loop.viral_analyzer.collect import facebook as _fb, instagram as _ig, tiktok as _tt, youtube as _yt  # noqa: E402

for _spec in (_yt.PLATFORM_SPEC, _tt.PLATFORM_SPEC, _ig.PLATFORM_SPEC, _fb.PLATFORM_SPEC):
    register_platform(_spec)

register_platform(PlatformSpec(
    name="google",
    domains=(),
    reel_patterns=(),
    handle_fn=lambda u: (urlparse(u).netloc or "google", u),
    fallback_url_fn=lambda vid, _h="": vid,
    search_queries_fn=lambda q: [
        ("serper", "/videos", 2, {"q": f'"{q}"', "gl": "vn", "hl": "vi"}, "google"),
        ("serper", "/search", 2, {"q": f'site:facebook.com "{q}"', "gl": "vn", "hl": "vi", "num": 20}, "google"),
    ],
))

# Backward-compatible re-exports from per-platform channel modules.
FACEBOOK_RESERVED_SEGMENTS = _fb.channel.FACEBOOK_RESERVED_SEGMENTS
INSTAGRAM_RESERVED_SEGMENTS = _ig.channel.INSTAGRAM_RESERVED_SEGMENTS
YOUTUBE_RESERVED_SEGMENTS = _yt.channel.YOUTUBE_RESERVED_SEGMENTS
facebook_handle = _fb.channel.facebook_handle
