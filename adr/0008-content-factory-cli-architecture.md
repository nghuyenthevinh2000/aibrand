# ADR 0008: Local Batch Content Factory CLI

```text
pages.json (100+ pages) + pages/<id>/template.json
   ├── Research: inflow_research (chunked) ──> pages/<id>/research/latest.json ──> gsheets mutate batch
   ├── Video: ElevenLabs eleven_v3 + HyperFrames + BT.709 ──> pages/<id>/videos/<slug>/ (resumable state)
   └── Cloud: rclone copy (--transfers 16, --drive-chunk-size 64M) ──> gdrive:video/<id>/<slug>/
```

| Field | Value |
|---|---|
| ADR Number | 0008 |
| Title | Local batch content factory CLI for 100+ pages, per-page brand templates, research, and Drive sync |
| Status | Accepted |
| Decision Date | 2026-12-16 |
| Scope | `factory/`, `local/AI Branding/video/<page_id>/` |

| Context & Driver | Description |
|---|---|
| Multi-page scale | Operate 100+ pages, 100 research scans, and 100 video renders from one local workspace without per-video manual scripts. |
| Brand consistency per page | Each page owns a `template.json` following `composio-pitch/template.json` and the mandatory ElevenLabs `eleven_v3` voiceover policy. |
| Clean deliverables vs work | Separate final outputs (`final.mp4`, `template.json`, `caption.md`) from intermediates (`work/<page_id>/<slug>/`) before syncing to Drive. |
| Zero-bloat stdlib runtime | `python3 -m factory` runs on standard Python 3 (`urllib.request`, `subprocess`, `concurrent.futures`) with no extra Python dependencies. |

| Decision | Choice | Alternative Rejected | Rationale |
|---|---|---|---|
| Workspace & page registry | Single local workspace (`local/factory/`) with `pages.json`, JSON/CSV bulk import, and validated per-page `template.json` | Database or SaaS CMS | Keeps 100+ page configs, templates, and research portable, gitignored, and inspectable as plain JSON. |
| Research orchestration | Reuse `tools/loop/viral_analyzer/inflow_research` in chunked batches (`batch_size=25`), writing per-page `research/latest.json` and appending via `gsheets mutate batch` | Custom scraper or row-by-row sheet API calls | Reuses existing CDP-first inflow scanner and avoids rate-limit/timeout failures at 100-channel scale. |
| Video rendering & voiceover | Template-driven HTML/HyperFrames renderer + stdlib ElevenLabs `eleven_v3` TTS with SHA256 cache + `normalize_video.py` BT.709 + `state/video_batch.json` | Per-video hardcoded scripts or non-ElevenLabs TTS | Enforces per-page palette/caption/voice fidelity and makes 100-video batches crash-safe and resumable. |
| Google Drive sync | `rclone` default (`--transfers 16 --checkers 16 --drive-chunk-size 64M --fast-list`, matching `scripts/gdrive_sync.sh`) with `upload --all` and `gdrive` CLI fallback | Serial `gdrive mutate upload` only | 16-way parallel chunked transfers and `--fast-list` handle 100+ video bundles without stalling. |
| Per-page Drive storage | Reorganized `local/AI Branding/video/<page_id>/<slug>/` with page-root `template.json` matching `gdrive:video/<page_id>/<slug>/` | Flat `local/AI Branding/video/<slug>/` | Aligns local sync directory and `factory` per-page Drive layout 1:1. |

| Artifact / Module | Role |
|---|---|
| [registry.py](file:///home/vinh/computer-science/social-content/projects/aibrand/factory/registry.py) | Workspace init, 100-page JSON/CSV import, `pages.json`, and `template.json` validation |
| [research.py](file:///home/vinh/computer-science/social-content/projects/aibrand/factory/research.py) | Chunked `inflow_research` execution, per-page JSON snapshots, and `gsheets` sync |
| [video.py](file:///home/vinh/computer-science/social-content/projects/aibrand/factory/video.py) | ElevenLabs `eleven_v3` TTS, template-driven HyperFrames HTML, BT.709 mix, resumable batching |
| [cloud.py](file:///home/vinh/computer-science/social-content/projects/aibrand/factory/cloud.py) | Fast `rclone` upload/batch-sync commands, `gdrive` fallback, and `gsheets` batch ops |
| [cli.py](file:///home/vinh/computer-science/social-content/projects/aibrand/factory/cli.py) | CLI subcommands (`init`, `page`, `template`, `research`, `sync-sheets`, `video`, `upload`, `status`, `--check`) |
| [README.md](file:///home/vinh/computer-science/social-content/projects/aibrand/factory/README.md) | Workspace layout and quickstart commands |
