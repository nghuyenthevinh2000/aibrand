# Repository instructions

## Routing

| Trigger | Required behavior |
|---|---|
| Code changes, fixing, refactoring, or review | Load `ponytail` (`.agents/skills/ponytail/SKILL.md`) before any code changes. Follow the ladder: YAGNI, existing codebase helpers, stdlib/native features first; shortest working diff and root-cause fix. |
| Guides, plans, explanations, recommendations, comparisons, or analysis | Load `structured-writing` (`.agents/skills/structured-writing/SKILL.md`) before drafting or substantially revising. Apply to both chat responses and authored documents. |
| Video editing, templates, effects, or reference-edit replication | Load `video-editing` (`.agents/skills/video-editing/SKILL.md`) and use `tools/video_engine/` (`python -m tools.video_engine <group>`). **Mandatory voiceover rule:** ALWAYS use ElevenLabs (`eleven_v3`) via `tools/video_engine/sound/elevenlabs.py` (key in `tools/video_engine/.env` or `.env`); never use Gemini TTS, Kokoro, or other fallback TTS providers. **Mandatory output directory:** Always move/write final video outcomes only (`final.mp4`, `template.json`, `caption.md` — never `work/` or temp files) under `local/AI Branding/video/<slug>/` and sync with `bash scripts/gdrive_sync.sh`. **Mandatory channel template rule:** Before designing or rendering any video for a channel, inspect existing `local/AI Branding/video/*/template.json` files for that channel and match its established `base_template` (e.g., `nas-daily-review` `60/40` paper `#F4F2EE` + `#63F2F7` `boxed_highlight` for `Review Ứng dụng AI`) unless explicitly overridden. **Mandatory plain-text social caption rule:** `caption.md` and every caption posted to Facebook/Instagram/TikTok/Threads/YouTube MUST be plain text with zero Markdown syntax (`**`, `*`, `__`, `` ` ``, `# ` headings, `[text](url)` links) and zero em/en dashes (`—`, `–`); use `•` bullets, commas/periods, line breaks, and emojis instead. Assert none of those tokens remain before calling any publish API. |

## Repository layout

| Path | Purpose |
|---|---|
| `index.html`, `brand.json` | GitHub Pages landing page and brand metadata at repository root. |
| `backend/` | Python web+API server (`server.py`), job queues, research engine, video engine, DM sync, and Docker setup. |
| `browser-app/` | Ionic React + Vite + Capacitor frontend (`src/`, `e2e/`). |
| `tools/` | Self-contained backend dependencies: `video_engine` (centralized brand, motion_library, edit, sound, analyze, generate), `loop/viral_analyzer` (research pipelines), `facebook_agent/dm_crawl` (Page DM crawler), `common` (`config`, `errors`, `cli_support`). |
| `.agents/skills/` | Repository skills (`ponytail`, `structured-writing`, `video-editing`). |
| `adr/` | Architecture Decision Records. |

## Code changes

Always load `ponytail` for any code writing, refactoring, fixing, reviewing, or designing in this repository.

| Rule | Action |
|---|---|
| Load first | Read `.agents/skills/ponytail/SKILL.md` or invoke the `ponytail` skill before writing or editing code. |
| Ladder enforcement | Stop at the earliest rung: (1) YAGNI, (2) reuse existing repository helpers, (3) stdlib, (4) native platform features, (5) existing dependencies, (6) one-liner, (7) minimum working code. |
| Root cause | Trace real flow and callers first; fix once at the root rather than patching symptoms. |
| Minimal diff | Ship the shortest working diff; avoid unrequested abstractions, boilerplate, and speculative scaffolding. |
| Secrets & keys | Always write secrets and keys to gitignored `.env` / `.env.local` files; never hardcode directly in source code, tests, or commits. Provide `.env.example` templates. |
| Verification | Accompany non-trivial logic with one minimal runnable check (`assert`-based self-check or test). |

## Structured writing

Before drafting or substantially revising guides, plans, explanations, recommendations, comparisons, or analysis, load `structured-writing` (`.agents/skills/structured-writing/SKILL.md`).

| Requirement | Rule |
|---|---|
| Format | Use tables for substantive information and at least one useful chart or diagram per deliverable (omit diagram when writing to CLI). Text outside tables has a hard cap of 100 words total. |
| Default tier | Discovery, unless the user requests Medium or Deep, or explicitly requests equivalent detail. |
| Word ceilings | Discovery: 1,500; Medium: 4,000; Deep: 10,000. Count all authored content. The 100-word outside-table cap is included, not additional. |
| Quality | No padding, invented data, redundant charts, or silent truncation. |
| Exclusions | Brief acknowledgments, clarification questions, code-only output, and creative/social copy do not require this format. |
