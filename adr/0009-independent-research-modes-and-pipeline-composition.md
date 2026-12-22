# ADR 0009: Independent Research Modes and Pipeline Composition

```text
[Stage 1: Discover] saved | celebrity | inflow | keyword_trend_7d -> keyword -> creator_discovery | hashtag
        │  (FREE_ENRICH_STAGES: cache, html, html_engagement)
        ▼
[Stage 2: In-Depth] content_7d (168h) | content_48h (48h) | channel
        │
        ▼
[Stage 3: Outlier]  score median/ratio -> backfill creators -> PAID_ENRICH_STAGES (glasser_* till fulfilled)
        │
        ▼
[Stage 4: Video]    top_n -> transcript + frames/hooks ──> pipeline_*/latest.json + pipeline_progress.json ──> factory/web
```

| Field | Value |
|---|---|
| ADR Number | 0009 |
| Title | Independent research modes with typed I/O contracts composed exclusively in `pipeline/` |
| Status | Accepted |
| Decision Date | 2026-12-22 |
| Scope | `tools/loop/viral_analyzer/research/`, `tools/loop/viral_analyzer/pipeline/`, `collect/{enrichment,normalize}.py`, `backend/{research_engine,mcp}/`, `factory/web/` |

| Context & Driver | Description |
|---|---|
| Flat `*_research/` silos | Eight independent packages lacked shared contracts (`CreatorRef`, `ContentItem`, `StageResult`), a `saved/` DB brick, or a composable orchestrator connecting discovery → in-depth → `outlier` → `video`. |
| Monolithic `keyword/` coupling | `keyword/` previously bundled search, follower scraping, `ffmpeg` thumbnails, and relevance scoring, taking 7+ min; platform-asymmetric virality also needs per-platform `> 50` trend gating (`keyword_trend_7d` → `keyword` → `creator_discovery`). |
| Provider-specific time enums | Callers leaked provider strings (`"this-week"`, `datePosted=7`) instead of a canonical `TimeRange` contract. |
| Unfiltered & repeated enrichment | `celebrity` ran 5-stage enrichment on 100% of search hits across fragmented caches, while `outlier` re-enriched baseline `< 3x` items. |
| Hidden normalizer & import blocks | `_infer_serper_author` made synchronous `youtube.com/oembed` HTTP calls (339s/celebrity), `check_glasser_key()` spawned `glasser keys list` per call, and parallel Stage 1 imports hit Python's `_ModuleLock`. |
| Split dashboard truth | `factory/web` read standalone `outlier_research/latest.json` (`saved`-only), hiding `inflow` and `celebrity` results scored inside `pipeline_*/latest.json`. |

| Decision | Choice | Alternative Rejected | Rationale |
|---|---|---|---|
| `research/` + `pipeline/` split | Move all bricks under `research/` (`saved`, `celebrity`, `inflow`, `keyword_trend_7d`, `keyword`, `creator_discovery`, `hashtag`, `content_48h`, `channel`, `outlier`, `video`) with zero cross-mode coupling; compose in `pipeline/` (`registry.py`, `runner.py`, `presets.py`) | Toggle flags inside bricks or hardcoded brick-to-brick calls | Keeps every mode runnable standalone and lets flows swap bricks (e.g. `content_7d` vs `content_48h` vs `channel`) without touching brick internals. |
| Typed I/O & canonical `TimeRange` | Share `CreatorRef`, `ContentItem`, `StageResult` (`hits`/`misses`), `PipelineState`, and `TIME_RANGES = ("48h", "7d", "1m")` in `contracts.py`; map to provider enums only at provider boundaries | Untyped dicts or per-module timeframe lists | Enforces uniform handoffs, key-based deduplication, and explicit `hits`/`misses` audit trails per stage. |
| `content_7d` via `window_hours=168` | Register `content_7d` in `registry.py` delegating to `content_48h` with `window_hours=168`, and use `content_7d` in default presets (`page_1_clipping`, `full_flow`) | Duplicating a `research/content_7d/` package | Gives 7-day baseline coverage for `outlier` while preserving `content_48h` for 48h flows with zero duplicated scraping code. |
| Tiered, gated enrichment | Run `FREE_ENRICH_STAGES` (`cache`, `html`, `html_engagement`) in discovery; in `outlier`, backfill `followers` from `state.creators` free, then run `PAID_ENRICH_STAGES` (`cache`, `glasser_profile`, `glasser_metrics`) only on unfulfilled outliers (`stop_when_fulfilled=True`) with shared `local/research_db/enrichment_cache` | Running all 5 stages on every discovered item | Eliminates redundant Glasser spend on `< 3x` baselines and stops early once `views > 0` and `followers > 0`. |
| Pure normalizers & `@handle` identity | Remove `youtube.com/oembed` HTTP calls from `normalize.py`; emit `@handle` + canonical `author_url` in `celebrity` (`_resolve_author_identity`); cache `check_glasser_key()`; pre-import parallel modules on main thread | Network I/O inside payload normalizers or lazy threaded imports | Drops 1-celebrity discovery from **339.46s → 0.53s** and prevents `_ModuleLock` deadlocks. |
| Live progress & single-source dashboard | Write atomic `pipeline_progress.json` per stage, expose `GET /api/progress` + `discovery_mode` badges in `factory/web`, and read `outlier_topic` strictly from `local/app-runs/pipeline_*/latest.json` (raise `FileNotFoundError` if missing) | Polling logs or falling back to legacy `outlier_research/latest.json` | Surfaces live stage status (`hits`/`misses`/ms) and true multi-mode discovery (`inflow`, `celebrity`, `saved`) with fail-fast clarity. |

| Module / Brick | Input | Output | Link |
|---|---|---|---|
| `contracts.py` | Raw/normalized records, `time_range` (`48h`, `7d`, `1m`) | `CreatorRef`, `ContentItem`, `StageResult` (`hits`/`misses`), `PipelineState`, `normalize_time_range` | [contracts.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/research/contracts.py) |
| `saved` | `creators.json`, `page_id`, `content_line`, `include_inactive` | Filtered `creators`, skipped `misses` (`inactive`, `page_mismatch`) | [saved/pipeline.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/research/saved/pipeline.py) |
| `celebrity` | `celebrities.json`, `platforms`, `window`, `max_queries_per_celebrity` | Activities with `@handle` + `author_url` (`FREE_ENRICH_STAGES` in pipeline) | [celebrity/pipeline.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/research/celebrity/pipeline.py) |
| `inflow` | `channels.json`, `topics`, live CDP or snapshot `from_path` | Matched FB reels, `CreatorRef`s, `artifacts.run_dir` | [inflow/pipeline.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/research/inflow/pipeline.py) |
| `keyword_trend_7d` | `keyword`, `geo` (`VN`), `time_range` (`7d`), `engine` | Per-platform 7d scores, `trendy_by_platform` (`> 50`), snapshot run | [keyword_trend_7d/\_\_init\_\_.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/research/keyword_trend_7d/__init__.py) |
| `keyword` | `platform_queries` (or `queries`/`keyword`), `time_range`, `region` | Content items (`reels`), `queries`, `source_breakdown` | [keyword/pipeline.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/research/keyword/pipeline.py) |
| `creator_discovery` | `contents` (`ContentItem`/dicts) + `keyword` | Relevance-scored `creators`, filtered `reels`, `filtered_out_count` | [creator_discovery/\_\_init\_\_.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/research/creator_discovery/__init__.py) |
| `hashtag` | `keywords`, `platforms`, `run_dir` | Hashtag candidate creators & videos | [hashtag/\_\_init\_\_.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/research/hashtag/__init__.py) |
| `content_7d` / `content_48h` / `channel` | `state.creators`, `window_hours` (`168` or `48`) or full history | Per-creator `ContentItem`s, pool distribution / channel metadata | [registry.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/pipeline/registry.py) |
| `outlier` | `state.items`, `state.creators`, `outlier_ratio` (`3.0`), `max_enrich` (`0`=all) | Ranked items (`median_views`, `outlier_ratio`, `is_outlier`), `PAID_ENRICH_STAGES` | [registry.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/pipeline/registry.py) |
| `video` | Top `N` ranked `state.items` (`top_n`) | Enriched `transcript`, visual/hook `analysis`; `outside_top_n` misses | [video/pipeline.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/research/video/pipeline.py) |
| `pipeline/` & `factory/web/` | `steps`/`preset` + `config`, `progress_path` | `PipelineState`, `pipeline_progress.json`, `/api/progress`, 4-metric 9:16 dashboard | [runner.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/pipeline/runner.py), [server.py](file:///home/vinh/computer-science/social-content/projects/aibrand/factory/web/server.py), [index.html](file:///home/vinh/computer-science/social-content/projects/aibrand/factory/web/index.html) |

| Consequence / Guardrail | Detail | Link |
|---|---|---|
| Verified end-to-end speed | `page_1_clipping` (`celebrity + inflow + saved -> content_48h -> outlier -> video`) ran in **60s** (`56` creators, `184` items, `13` outliers, `2` transcripts); isolated `keyword` (`7d`) ran in ~6.3s | [runner.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/pipeline/runner.py) |
| Explicit backend composition | `backend/research_engine/research.py` and `backend/mcp/tools.py` explicitly compose `discover_creators_from_contents` after `run_viral_video_search` | [research.py](file:///home/vinh/computer-science/social-content/projects/aibrand/backend/research_engine/research.py#L364-L390), [tools.py](file:///home/vinh/computer-science/social-content/projects/aibrand/backend/mcp/tools.py#L280-L306) |
| Offline test coverage | `test_research_pipeline.py` (and `test_celebrity_research.py`) cover contracts, `saved`, `content_7d`, tiered enrichment, `hits`/`misses`, `progress_path`, `keyword_trend_7d`, and `creator_discovery` | [test_research_pipeline.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/tests/test_research_pipeline.py) |
