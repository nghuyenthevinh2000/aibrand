"""Keyword research, campaign hashtag verification, and gated scraping subpackage."""

from loop.viral_analyzer.research.keyword import campaign, collect, config, pipeline
from loop.viral_analyzer.research.keyword.collect import (
    expand_keyword,
    search_platform,
)
from loop.viral_analyzer.research.keyword.config import PLATFORMS
from loop.viral_analyzer.research.keyword.pipeline import (
    build_prompt,
    build_review_prompt,
    collect_probes,
    history_report,
    import_response,
    plan_probes,
    record_review,
    report_collection,
    run_viral_video_search,
    scrape,
)

__all__ = [
    "PLATFORMS",
    "build_prompt",
    "build_review_prompt",
    "campaign",
    "collect",
    "collect_probes",
    "config",
    "expand_keyword",
    "history_report",
    "import_response",
    "pipeline",
    "plan_probes",
    "record_review",
    "report_collection",
    "run_viral_video_search",
    "scrape",
    "search_platform",
]
