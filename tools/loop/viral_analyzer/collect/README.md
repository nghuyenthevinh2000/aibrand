# `collect/` — Reusable Platform Data Collection

| Goal | Mechanism | Guarantee |
|---|---|---|
| **Purpose** | Shared lower-layer acquisition for `viral_analyzer` research modes and `backend/`. | Single source of truth for objects, parsers, and fetchers. |
| **Reusability** | Composable `$0 -> paid` stages, shared Glasser runners, and injectable I/O hooks. | Zero imports from any `*_research` package (enforced by AST test). |
| **Adaptability** | Declarative `PlatformSpec` registry dispatches URL, endpoint, HTML/DOM, and transcript hooks. | Platform changes stay inside `collect/<platform>/`. |

```text
*_research / backend
       |
       v
collect facade (enrichment, glasser_runner, normalize)
       |
       v
PlatformSpec registry (platforms.py) -> facebook/ youtube/ tiktok/ instagram/
       |
       v
Primitives (urls.py, media.py, cdp.py)
```

## Layout

| Path | Role | Key Exports |
|---|---|---|
| `__init__.py` | Thin package facade; lazy cache re-exports for test monkey-patching. | `PLATFORMS`, `get_platform`, `fetch_target_reels`, `resolve_profile_cache_keys` |
| `platforms.py` | Declarative `PlatformSpec` dataclass and URL/handle/endpoint registry. | `PlatformSpec`, `register_platform`, `detect_platform`, `canonicalize_reel_url`, `social_handle`, `extract_video_id` |
| `glasser_runner.py` | Shared Glasser API execution, envelope unwrap, single-flight cache, dedupe. | `unwrap_output`, `fetch_target_reels`, `run_keyword_search`, `fetch_reel_transcript` |
| `enrichment.py` | Staged `$0 -> paid` extractors, fetchers, stages, and multi-stage assemblers. | `enrich_creators`, `enrich_items`, `stage_*`, `fetch_public_html`, `fetch_profile_meta_glasser` |
| `normalize.py` | Cross-platform numeric/text/container parsing and `PlatformSpec` dispatchers. | `parse_int`, `parse_compact_count`, `parse_follower_token`, `raw_media_items`, `normalize_search_result`, `extract_transcript_text` |
| `urls.py` | Pure-stdlib IPv4-first short-URL and redirect resolution. | `SHORT_REDIRECT_MARKERS`, `is_short_redirect_url`, `resolve_short_url` |
| `media.py` | Video download, FFmpeg audio/frame extraction, and 7-day retention manifest. | `download_video_stream`, `extract_audio_ffmpeg`, `extract_video_frames`, `register_video`, `purge_expired_videos` |
| `cdp.py` | Minimal Chrome DevTools Protocol client, browser launch, auth/challenge detection. | `CDPClient`, `ensure_browser`, `detect_auth_or_challenge` |
| `<platform>/channel.py` | Profile URL parsing, metadata query/extraction, HTML/DOM follower parsing. | `parse_handle`, `profile_meta_query`, `extract_profile_meta`, `fetch_via_glasser`, `fetch_via_html` |
| `<platform>/content.py` | Video/reel profile queries, normalization, HTML engagement, transcripts. | `build_profile_query`, `normalize_profile`, `extract_transcript`, `parse_engagement_from_html` |
| `<platform>/keyword_search.py` | Search request builders and payload normalization (uses `run_keyword_search`). | `default_search_queries`, `build_requests`, `normalize_search`, `fetch_via_glasser` |
| `facebook/cdp_reels.py` | Isolated Facebook GraphQL parser, CDP suggested-reel inflow, and tab enrichment. | `extract_reels_from_graphql`, `fetch_inflow_via_cdp`, `enrich_reels_via_cdp`, `fetch_engagement_via_cdp` |
| `facebook/comments.py` | Facebook comment pagination and heat ranking (`likes + 2 * replies`). | `normalize_comments`, `fetch_via_glasser` |
| `facebook/interactions.py` | Optional CDP actions (`follow_page`, `like_reel`). | `follow_pages_via_cdp`, `like_reels_via_cdp` |

## Reusability Across Research Modes

| Pattern | How to Use | Why It Reuses Cleanly |
|---|---|---|
| **Downward-only deps** | Pass config, `cache_dir`, `base_dir`, or callbacks into `collect/`; never import `*_research`. | Any new research mode can compose collectors without coupling to existing modes. |
| **Staged enrichment** | Select a subset of `stages=("cache", "html", "dom", "html_engagement", "glasser_profile", "glasser_metrics")`. | Modes trade cost vs coverage declaratively with short-circuiting per stage. |
| **Injectable I/O** | Supply `html_fetcher`, `dom_fetcher`, `glasser_fn`, `cdp_factory`, or `ctx` (`EngineContext`). | Swap HTTP/CDP/API transports or run offline unit tests with zero patching. |
| **Shared Glasser runners** | Call `fetch_target_reels`, `run_keyword_search`, or `fetch_reel_transcript` from `glasser_runner.py`. | Centralizes single-flight locks, cost telemetry, retries, and envelope unwrapping. |
| **Uniform object contract** | Import `channel`, `content`, or `keyword_search` from any platform package (`facebook`, `youtube`, `tiktok`, `instagram`). | Identical module names across platforms; platform-only extras live beside them (`facebook/cdp_reels.py`). |

## Adaptability to Platform Changes

| Change Type | File(s) to Edit | `PlatformSpec` Hook / Entry Point |
|---|---|---|
| **URL format or canonicalizer** | `<platform>/__init__.py`, `<platform>/content.py` | `reel_patterns`, `canonicalize_url_fn`, `handle_fn`, `fallback_url_fn` |
| **Profile/search/transcript endpoint** | `<platform>/channel.py`, `<platform>/content.py`, `<platform>/keyword_search.py` | `profile_meta_query_fn`, `profile_query_fn`, `search_queries_fn`, `transcript_endpoint` |
| **Response schema change** | `<platform>/channel.py`, `<platform>/content.py`, `<platform>/keyword_search.py` | `extract_profile_meta_fn`, `normalize_profile_fn`, `normalize_search_fn`, `extract_transcript_fn` |
| **HTML or DOM selector change** | `<platform>/channel.py`, `<platform>/content.py`, `<platform>/cdp_reels.py` | `parse_followers_html_fn`, `parse_engagement_html_fn`, `parse_top_videos_html_fn`, `parse_profile_reels_dom_fn`, `reels_tab_url_fn` |
| **HTTP header / anti-bot tweak** | `<platform>/channel.py` | `fetch_headers_fn` |
| **Add a new platform** | New `collect/<name>/` (`__init__.py`, `channel.py`, `content.py`, `keyword_search.py`) + 1 line in `platforms.py` and `__init__.py` | `register_platform(<name>.PLATFORM_SPEC)` — zero edits to `enrichment.py` or `normalize.py`. |

## Verification

| Check | Command |
|---|---|
| **Offline unit + AST boundary tests** | `PYTHONPATH=tools uv run python -m unittest tools/loop/tests/test_collect.py tools/loop/tests/test_enrichment.py -v` |
| **Targeted rule** | Add new tests to `tools/loop/tests/test_collect.py` whenever a `PlatformSpec` hook or parser changes. |
