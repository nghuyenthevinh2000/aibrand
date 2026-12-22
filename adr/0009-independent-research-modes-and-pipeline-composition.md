# ADR 0009: Independent Research Modes and Pipeline Composition

```text
seed keyword ─> [keyword_trend_7d] ─> per-platform >50 ─> [keyword] ─> contents ─> [creator_discovery] ─> creators
                     │                                        │                          │
                     └────────────── composed only by pipeline/ (StageResult + PipelineState) ──────────────┘
```

| Field | Value |
|---|---|
| ADR Number | 0009 |
| Title | Independent research modes with typed I/O contracts composed exclusively in `pipeline/` |
| Status | Accepted |
| Decision Date | 2026-12-22 |
| Scope | `tools/loop/viral_analyzer/research/`, `tools/loop/viral_analyzer/pipeline/`, `backend/research_engine/`, `backend/mcp/` |

| Context & Driver | Description |
|---|---|
| Monolithic `keyword/` coupling | Previously, `keyword/` bundled search (`keyword -> contents`), follower scraping, `ffmpeg` thumbnail extraction, and relevance scoring (`contents -> creators`), taking 7+ minutes even when only content discovery was needed. |
| Platform-asymmetric virality | A keyword can be dead (`0`) on Google Trends 7d while viral (`50–79`) on TikTok 7d; a single cross-platform query list wastes calls and drops platform-specific winners. |
| Provider-specific time enums | Callers leaked provider strings (`"this-week"`, `datePosted=7`) instead of a shared research time contract. |

| Decision | Choice | Alternative Rejected | Rationale |
|---|---|---|---|
| Single-purpose research bricks | Each `research/<mode>/` owns one transformation (`keyword_trend_7d`, `keyword`, `creator_discovery`, `content_48h`, `outlier`, `video`) with zero cross-mode orchestration or coupling flags (`discover_creators` removed) | Keeping toggle flags inside `keyword/` | Keeps every mode runnable standalone via CLI/Python, prevents hidden latency, and isolates unit tests. |
| Typed I/O & canonical `TimeRange` | Share `CreatorRef`, `ContentItem`, `StageResult`, `PipelineState`, and `TIME_RANGES = ("48h", "7d", "1m")` via `contracts.py`; map to provider enums (`this-week`, `datePosted`) only at provider boundaries | Untyped dicts or per-module timeframe lists | Enforces uniform handoffs across steps and keeps provider quirks out of callers and presets. |
| Composition & gating in `pipeline/` | `registry.py`, `runner.py`, and `presets.py` own step chaining, `> 50` per-platform trend gating, parallel fan-out, and presets (`keyword_trend_7d_to_creators`) | Hardcoded mode-to-mode calls inside `research/` | Lets flows swap or skip stages cleanly without modifying research bricks; backend callers (`research.py`, `mcp/tools.py`) compose steps explicitly. |
| History vs cache separation | `keyword_trend_7d` disables API caching (`cache_dir=None`) for fresh randomized exploration while persisting run snapshots to `local/research_db/keyword_trend_7d/runs/` | Disk-caching trend API responses | Ensures repeated trend runs explore fresh angles while preserving full auditability in `factory/web`. |

| Mode / Module | Input | Output | Link |
|---|---|---|---|
| `contracts.py` | Raw or normalized records; `time_range` (`48h`, `7d`, `1m`) | `CreatorRef`, `ContentItem`, `StageResult`, `PipelineState`, `normalize_time_range` | [contracts.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/research/contracts.py) |
| `keyword_trend_7d` | `keyword`, `geo` (`VN`), `time_range` (`7d`), `engine` (`both`\|`google`\|`tiktok`) | Per-platform 7d scores (`platforms`), `trendy_by_platform`, `evaluated`, `rejected` | [__init__.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/research/keyword_trend_7d/__init__.py) |
| `keyword` | `platform_queries` (or `queries` / `keyword`), `time_range`, `region` | Content items (`reels`), `queries`, `source_breakdown` | [pipeline.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/research/keyword/pipeline.py) |
| `creator_discovery` | `contents` (`ContentItem` or reel dicts) + `keyword` | Relevance-scored `creators`, filtered `reels`, `filtered_out_count` | [__init__.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/research/creator_discovery/__init__.py) |
| `pipeline/` | `steps` / `preset` + per-step `config` | Merged `PipelineState` (`creators`, `items`, `stage_outputs`, `_trace`) | [registry.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/pipeline/registry.py), [runner.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/pipeline/runner.py), [presets.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/pipeline/presets.py) |

| Consequence / Guardrail | Detail | Link |
|---|---|---|
| Fast isolated stages | `keyword` with `time_range="7d"` runs in ~6.3s (`19` fresh TikTok videos) without triggering `ffmpeg` or relevance scoring | [registry.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/pipeline/registry.py#L335-L405) |
| Explicit backend composition | `backend/research_engine/research.py` and `backend/mcp/tools.py` explicitly call `discover_creators_from_contents` after `run_viral_video_search` | [research.py](file:///home/vinh/computer-science/social-content/projects/aibrand/backend/research_engine/research.py#L364-L390), [tools.py](file:///home/vinh/computer-science/social-content/projects/aibrand/backend/mcp/tools.py#L280-L306) |
| Offline verification | 14 unit tests cover contracts, `keyword_trend_7d`, per-platform `keyword` routing, `creator_discovery`, and 3-step pipeline handoff | [test_research_pipeline.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/tests/test_research_pipeline.py) |
