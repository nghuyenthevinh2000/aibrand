"""Configuration, channel specs, and JSON loader for inflow_research."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import shutil
from typing import Any, Dict, List, Optional, Tuple

from loop.viral_analyzer.cache import default_runs_root

FEED_URLS: Dict[str, str] = {
    "facebook": "https://www.facebook.com/reel/",
    "tiktok": "https://www.tiktok.com/foryou",
    "instagram": "https://www.instagram.com/reels/",
    "youtube": "https://www.youtube.com/shorts",
}

DEFAULT_CDP_PORT = 9222


@dataclass(frozen=True)
class ChannelSpec:
    """One controlled channel/page whose algorithmic feed will be scanned."""

    channel_id: str
    topic: str
    platform: str = "facebook"
    handle: str = ""
    profile_dir: Optional[str] = None
    cdp_url: Optional[str] = None
    cdp_port: Optional[int] = None
    proxy_server: Optional[str] = None
    feed_url: Optional[str] = None
    follow_pages: Tuple[str, ...] = ()

    @property
    def resolved_feed_url(self) -> str:
        if self.feed_url:
            return self.feed_url
        return FEED_URLS.get(self.platform.strip().lower(), FEED_URLS["facebook"])

    @property
    def profile_key(self) -> str:
        """Stable lock key: channels sharing a browser profile serialize automatically."""
        if self.cdp_url:
            return f"cdp:{self.cdp_url.strip().rstrip('/')}"
        if self.profile_dir:
            return f"dir:{Path(self.profile_dir).expanduser().resolve()}"
        if self.cdp_port is not None:
            return f"port:{self.cdp_port}"
        return f"channel:{self.channel_id}"


@dataclass
class InflowConfig:
    """Execution parameters for inflow_research scans."""

    channels: List[ChannelSpec] = field(default_factory=list)
    target_reels: int = 100
    max_workers: int = 3
    min_dwell_sec: float = 2.0
    max_dwell_sec: float = 4.5
    channel_cooldown_sec: float = 30.0
    max_stagnant_steps: int = 12
    chrome_binary: Optional[str] = None
    runs_dir: Path = field(default_factory=lambda: default_runs_root() / "inflow")
    pause_before_scan: bool = False
    headless: Optional[bool] = None
    min_views: int = 0
    max_followers: Optional[int] = None
    enrich_followers: bool = True
    min_likes_enrich: int = 500
    like_matched: bool = False

    def resolved_chrome_binary(self) -> Optional[str]:
        if self.chrome_binary:
            return self.chrome_binary
        for candidate in ("google-chrome", "chromium", "chromium-browser", "chrome"):
            found = shutil.which(candidate)
            if found:
                return found
        return None


def _parse_channel_entry(raw: Dict[str, Any], default_topic: str = "default") -> ChannelSpec:
    channel_id = str(raw.get("channel_id") or raw.get("id") or raw.get("handle") or "").strip()
    if not channel_id:
        raise ValueError("Channel entry requires 'channel_id' (or 'id'/'handle').")
    topic = str(raw.get("topic") or default_topic).strip() or "default"
    platform = str(raw.get("platform") or "facebook").strip().lower()
    if platform not in FEED_URLS:
        raise ValueError(f"Unsupported platform {platform!r} for channel {channel_id!r}.")
    port_raw = raw.get("cdp_port")
    cdp_port = int(port_raw) if port_raw is not None else None
    raw_follows = raw.get("follow_pages") or ()
    follow_pages = tuple(str(u).strip() for u in raw_follows if str(u).strip())
    return ChannelSpec(
        channel_id=channel_id,
        topic=topic,
        platform=platform,
        handle=str(raw.get("handle") or channel_id).strip(),
        profile_dir=str(raw["profile_dir"]).strip() if raw.get("profile_dir") else None,
        cdp_url=str(raw["cdp_url"]).strip() if raw.get("cdp_url") else None,
        cdp_port=cdp_port,
        proxy_server=str(raw["proxy_server"]).strip() if raw.get("proxy_server") else None,
        feed_url=str(raw["feed_url"]).strip() if raw.get("feed_url") else None,
        follow_pages=follow_pages,
    )


def load_channels_config(path: Path) -> List[ChannelSpec]:
    """Load ChannelSpec list from JSON (list, {'channels': [...]}, or {'topics': {...}})."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    specs: List[ChannelSpec] = []

    if isinstance(data, list):
        for entry in data:
            if isinstance(entry, dict):
                specs.append(_parse_channel_entry(entry))
    elif isinstance(data, dict):
        if isinstance(data.get("channels"), list):
            for entry in data["channels"]:
                if isinstance(entry, dict):
                    specs.append(_parse_channel_entry(entry))
        elif isinstance(data.get("topics"), dict):
            for topic_name, entries in data["topics"].items():
                if not isinstance(entries, list):
                    continue
                for entry in entries:
                    if isinstance(entry, dict):
                        specs.append(_parse_channel_entry(entry, default_topic=str(topic_name)))
        else:
            raise ValueError("Channels config JSON must contain 'channels' list or 'topics' mapping.")
    else:
        raise ValueError("Channels config JSON must be a list or object.")

    if not specs:
        raise ValueError(f"No channels found in {path}.")

    # Assign deterministic default CDP ports per unique profile_dir when omitted.
    assigned_ports: Dict[str, int] = {}
    next_port = DEFAULT_CDP_PORT
    resolved: List[ChannelSpec] = []
    for spec in specs:
        if spec.cdp_url or spec.cdp_port is not None:
            resolved.append(spec)
            continue
        key = spec.profile_key
        if key not in assigned_ports:
            assigned_ports[key] = next_port
            next_port += 1
        resolved.append(
            ChannelSpec(
                channel_id=spec.channel_id,
                topic=spec.topic,
                platform=spec.platform,
                handle=spec.handle,
                profile_dir=spec.profile_dir,
                cdp_url=spec.cdp_url,
                cdp_port=assigned_ports[key],
                proxy_server=spec.proxy_server,
                feed_url=spec.feed_url,
                follow_pages=spec.follow_pages,
            )
        )
    return resolved
