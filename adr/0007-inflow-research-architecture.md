# ADR 0007: Algorithmic Inflow Research via Isolated Chrome CDP

```text
Controlled Channels (per-channel profile_dir + cdp_port)
   ├── Parallel scan (SINGLE_FLIGHT lock per profile_key)
   │     └── Chrome CDP (GraphQL + SSR + DOM) ──> Raw snapshots ($0)
   ├── Two-tier enrichment
   │     ├── 1. Chrome CDP (profile sk=reels_tab) ──> followers + views ($0)
   │     └── 2. Glasser fallback (likes > 500 only) ──> profile + reels API
   └── analyze_inflow() ──> convergence, wave_score, post_date, matched_reels
```

| Field | Value |
|---|---|
| ADR Number | 0007 |
| Title | Algorithmic inflow research via isolated Chrome CDP and CDP-first enrichment |
| Status | Accepted |
| Decision Date | 2026-12-16 |
| Scope | `tools/loop/viral_analyzer/inflow_research`, `tools/loop/viral_analyzer/outlier_research/pipeline.py` |

| Context & Driver | Description |
|---|---|
| Graph API Limitation | Meta Graph API exposes Page-owned reels and DMs, but has **no endpoint** for Facebook's personalized algorithmic Reels feed ("For You"). |
| Pure-Stdlib `tools/loop` Constraint | `tools/loop` must remain standalone with zero third-party browser dependencies (`playwright`, `selenium`, `websocket-client`) and zero `backend`/`tools`/`psycopg` imports. |
| Cost & Account Safety | Enriching 100 reels blindly via paid APIs costs ~$0.34/run; parallelizing multiple Pages on one account risks session/Page-switch collisions and checkpoints. |

| Decision | Choice | Alternative Rejected | Rationale |
|---|---|---|---|
| Feed acquisition | Pure-stdlib RFC 6455 `_CDPWebSocket` + `CDPClient` over local Chrome (`--headless=new --password-store=basic` when headless) | Playwright / Graph API | Zero extra dependencies; intercepts GraphQL/SSR/DOM in real logged-in sessions |
| Parallelism & isolation | 1 `profile_dir` + `cdp_port` per channel; `ThreadPoolExecutor` + `SINGLE_FLIGHT` lock per `profile_key` | Shared profile across parallel tabs; 100-browser farm upfront | Enables 2–3× parallel cross-compare within a topic while safely serializing shared profiles; `cdp_url` stays pluggable for AdsPower/GoLogin later |
| Enrichment order | **CDP-first** (`sk=reels_tab` DOM for `followers` + `views`, `$0.00`), then **Glasser fallback** only if unresolved and `likes > 500` | Glasser-only enrichment | Cuts recurring enrichment cost to `$0` while keeping off-session fallback for missed creators |
| Date & engagement parsing | Parse numeric epoch & `{"timestamp": ...}` in `_parse_post_dt`; backfill `likes`/`comments`/`shares` via CDP | String-only ISO dates; views-only metrics | Ensures 100% `post_date`/`freshness` coverage and accurate `engagement_rate` |
| Clipping source sync | Per-channel `follow_pages` in `channels.json` + `interactions.py` | Shared global follow list | Supports clipping workflows where each Page tracks distinct news/source Pages |
| Guardrails & secrets | Stop immediately on `auth_required` / `challenge_detected`; store configs & profiles in gitignored `local/` | Automated challenge bypass; tracked configs | Zero credentials in git; never defeats anti-bot/login gates |

| Artifact / Module | Role |
|---|---|
| [config.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/inflow_research/config.py) | `ChannelSpec` (`profile_dir`, `cdp_port`, `cdp_url`, `follow_pages`), `InflowConfig`, `load_channels_config()` |
| [collect.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/inflow_research/collect.py) | `_CDPWebSocket`, `CDPClient`, `extract_reels_from_graphql()`, `collect_channel_inflow()`, `enrich_candidates_via_cdp()`, `enrich_candidates_via_glasser()`, `backfill_engagement_via_cdp()` |
| [pipeline.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/inflow_research/pipeline.py) | `analyze_inflow()`, `wave_score` ranking, `--min-views`/`--max-followers`/`--min-likes-enrich` filtering, JSON & Markdown reports |
| [interactions.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/viral_analyzer/inflow_research/interactions.py) | `follow_page_on_channel()`, `follow_pages()` CLI for per-channel `follow_pages` |
| [test_inflow_research.py](file:///home/vinh/computer-science/social-content/projects/aibrand/tools/loop/tests/test_inflow_research.py) | Offline `unittest` suite (`15/15` passing): AST isolation, GraphQL/DOM parsing, concurrency locking, filtering, and interactions |
