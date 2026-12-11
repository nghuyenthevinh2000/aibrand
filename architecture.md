| Aspect | Summary |
|---|---|
| System | AIBrand — viral social research, AI video studio, Facebook DM reel sync, and MCP server |
| Interactive diagram | `architecture.html` (open in browser; 5 flows, 2 deployment modes, grounded at `749d87d`) |
| Uncommitted note | Working tree had untracked `.agents/skills/architecture-diagram/` and `skills-lock.json` at generation time |

```text
[MCP Client]   [DM Poller]      [Video Engine]     [External APIs]
     |              |                 |                   ^
     v              v                 v                   |
[Browser App] -> [API Server] -> [Research Worker] -> [PostgreSQL]
                    |                 |                   ^
                    v                 v                   |
               [OAuth & MCP]    [Agent Runner]      [RustFS (S3)]
```

| Component | Role | Tech & Port | Evidence (`749d87d`) |
|---|---|---|---|
| Browser App | Client UI & WebCodecs render | Ionic React, Vite (`:8765` / `:5173`) | `browser-app/src/api.ts:61-120`, `browser-app/src/videoClientRender.ts:34-60` |
| MCP / AI Client | External tool caller | ChatGPT, Claude, Cursor (JSON-RPC) | `backend/mcp/server.py:31-60` |
| API & Web Server | HTTP API, static SPA, auth proxy | `BoundedHTTPServer` (`:8765`, 64 threads) | `backend/server.py:1826-1954` |
| OAuth & MCP | OAuth 2.0 PKCE & MCP router | `MCPServer` (`/oauth/*`, `/mcp`) | `backend/mcp/tools.py:1-80`, `backend/server.py:292-335` |
| Research Worker | Async channel/topic analysis | `handler.py` process pool + `viral_analyzer` | `backend/handler.py:76-136`, `backend/research_engine/research.py:152-233` |
| Video Engine | AI video gen, edit plan, FFmpeg | `VideoRunner` thread pools | `backend/video_engine/jobs.py:399-470` |
| Agent Runner | LLM prompt & CLI bridge | `agent.py`, `agy_host_bridge` (`:8766`) | `backend/agent.py:15-59`, `start.sh:1-18` |
| DM Poller | 24/7 Facebook Page DM ingest | `DmPollerService` (5s–30s poll) | `backend/services/dm_service.py:178-255` |
| PostgreSQL 16 | Jobs, users, credits, profiles | `psycopg_pool` + `schema.sql` (`:5432`) | `backend/db.py:29-58`, `backend/docker-compose.yml:2-20` |
| RustFS (S3) | Media, keyframes, report blobs | `boto3` S3v4 (`:9000`) | `backend/blobs.py:30-70`, `backend/docker-compose.yml:21-41` |
| External APIs | Data, auth, video & LLM APIs | Glasser, Gemini/Veo, Firebase, Meta Graph | `backend/docker-compose.yml:87-91`, `backend/server.py:1714-1742` |

| Mode | Services & Topology | Agent Bridge & Storage |
|---|---|---|
| Docker Compose (`docker`) | `postgres`, `rustfs`, `app` (`:8765`), `dm-service` containers | `agy_host_bridge.py` on macOS host `:8766`; `postgres:5432`, `rustfs:9000` |
| Local Dev (`local`) | `python -m backend.server --role all` (`:8765`), Vite (`:5173`), daemon DM thread | In-process cloud/CLI agent; `localhost:5432`, `localhost:9000` |

| Flow | Step Sequence |
|---|---|
| 1. Viral Research (`POST /api/jobs`) | Browser submits job -> API persists & deducts credits in PostgreSQL -> Worker claims job -> Worker fetches reels/transcripts from Glasser -> Worker runs LLM synthesis via Agent Runner -> Worker uploads report/media to RustFS -> Worker marks completed -> Browser polls `GET /api/jobs/{id}` |
| 2. Video Edit Plan (`POST /api/videos/edit-plan`) | Browser decomposes video locally (WebCodecs + AudioContext) -> Browser sends keyframes/audio -> API stores payload in RustFS -> API enqueues `edit_plan` in PostgreSQL -> Video Engine claims job -> Video Engine calls Gemini for `EditPlan` -> Video Engine saves JSON -> Browser fetches plan & renders locally |
| 3. Server Video Render (`POST /api/videos`) | Browser submits prompt/template -> API queues `generate` job in PostgreSQL -> Video Engine claims job -> Video Engine calls Gemini/Veo + FFmpeg -> Video Engine records metadata in PostgreSQL -> API streams MP4 from RustFS (`GET /api/videos/{id}/file`) -> Browser plays MP4 |
| 4. Facebook DM Sync (`DmPollerService`) | DM Poller polls Meta Graph API -> Poller deduplicates message & matches PSID/LINK code in PostgreSQL -> Poller saves shared Reel URL -> Poller sends Messenger confirmation reply |
| 5. MCP Tool Call (`POST /mcp`) | MCP Client authenticates via OAuth PKCE -> Client sends JSON-RPC `tools/call` to API Server -> API dispatches to `MCPServer` -> Tool reads/writes PostgreSQL -> Tool queries External APIs -> API returns JSON-RPC result |
