"""Pure-stdlib configuration and constants for channel_research (reverse engineering)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Dict, List, Pattern, Tuple

DEFAULT_MAX_VIDEOS = 120
DEFAULT_BLOCK_COUNT = 10
DEFAULT_OUTLIER_RATIO = 2.0
DEFAULT_WEAK_AGE_DAYS = 30
DEFAULT_STRONG_HOOK_COUNT = 5
DEFAULT_WEAK_HOOK_COUNT = 2
HOOK_WINDOW_SEC = 30
HOOK_WORD_FALLBACK = 90  # ponytail: ~3 words/sec proxy when transcript lacks timed events

BEAT_LABELS: Tuple[str, ...] = (
    "hook",
    "promise",
    "stakes",
    "open_loop",
    "proof",
    "re_hook",
    "mini_payoff",
    "payoff",
    "call_to_action",
)

MONETIZATION_PATTERNS: Dict[str, Tuple[Pattern[str], ...]] = {
    "sponsor": (
        re.compile(r"\b(sponsored by|tài trợ bởi|use code|mã giảm giá|promo code)\b", re.I),
    ),
    "affiliate": (
        re.compile(r"(amzn\.to|ref=|aff=|affiliate|bit\.ly|tinyurl\.com|s\.shopee\.vn)", re.I),
    ),
    "newsletter": (
        re.compile(r"(substack\.com|beehiiv\.com|convertkit|newsletter|bản tin)", re.I),
    ),
    "community": (
        re.compile(r"(skool\.com|patreon\.com|discord\.gg|membership|hội viên|cộng đồng)", re.I),
    ),
    "course": (
        re.compile(r"(khóa học|course|bootcamp|masterclass|gumroad\.com|stan\.store)", re.I),
    ),
    "product": (
        re.compile(r"(shop\.|store\.|merch|mua ngay|sản phẩm|template|ebook|notion)", re.I),
    ),
    "services": (
        re.compile(r"(calendly\.com|book a call|tư vấn|agency|dịch vụ|coaching|work with me)", re.I),
    ),
}

# Lightweight URL extractor for surfacing actual links found in video descriptions
URL_RE = re.compile(r"https?://[^\s)\]>\"']+")


@dataclass
class ChannelResearchConfig:
    max_videos: int = DEFAULT_MAX_VIDEOS
    max_blocks: int = DEFAULT_BLOCK_COUNT
    outlier_ratio: float = DEFAULT_OUTLIER_RATIO
    turning_point_jump: float = 1.8
    turning_point_drop: float = 0.55
    skip_recent_days_for_flops: int = DEFAULT_WEAK_AGE_DAYS
    strong_hook_count: int = DEFAULT_STRONG_HOOK_COUNT
    weak_hook_count: int = DEFAULT_WEAK_HOOK_COUNT
    fetch_transcripts: bool = False
    output_file: Path = field(default_factory=lambda: Path("local/research_db/channel_research/latest.json"))
