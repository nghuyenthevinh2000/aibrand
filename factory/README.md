# Content Factory CLI (`factory`)

Batch CLI for managing **100+ pages**, per-page **brand templates** (`template.json`), **`inflow_research`** scans (local JSON + Google Sheets sync), and **template-precise batch video creation** (ElevenLabs `eleven_v3` + HyperFrames + BT.709 + per-page Google Drive upload).

## Workspace Layout

Default workspace: `local/factory/` (override with `--workspace <dir>`):

```text
local/factory/
├── factory.json                      # Workspace defaults (gsheet_id, gdrive_root_folder_id)
├── pages.json                        # Registered pages + per-page Drive/Sheet/CDP config
├── research/latest.json              # Combined inflow_research snapshot
├── state/video_batch.json            # Crash-safe resumable video batch state
├── work/<page_id>/<slug>/            # Intermediate TTS/HTML/silent MP4 files
└── pages/<page_id>/
    ├── template.json                 # Per-page brand template (composio-pitch schema)
    ├── research/latest.json          # Per-page inflow_research snapshot
    └── videos/<slug>/                # Final deliverables only: final.mp4, template.json, caption.md
```

## Quickstart

```bash
# 1. Initialize workspace (optionally importing existing inflow_channels.json)
python3 -m factory init \
  --gsheet-id "<SPREADSHEET_ID>" \
  --gdrive-root "<GDRIVE_ROOT_FOLDER_ID>" \
  --from-inflow local/research_db/inflow_research/channels.json

# 2. Bulk-import 100 pages from JSON or CSV
python3 -m factory page import factory/pages.example.json

# 3. Customize or validate per-page brand templates
python3 -m factory template show ai_page_1
python3 -m factory template set ai_page_1 theme.cyan "#63F2F7"
python3 -m factory template validate

# 4. Run batch inflow_research across all pages -> local JSON + Google Sheets
python3 -m factory research --limit 100 --workers 3 --batch-size 25 --headless

# 5. Plan starter video jobs from research & batch-render + upload per-page to Google Drive (uses fast rclone by default)
python3 -m factory video plan --top-n 1 --out local/factory/jobs.json
python3 -m factory video build --jobs local/factory/jobs.json --workers 2

# 6. Or render locally first (--no-upload) and parallel-sync all 100 pages' videos in one rclone pass:
python3 -m factory video build --jobs local/factory/jobs.json --workers 2 --no-upload
python3 -m factory upload --all
```

Upload uses `rclone` (`$HOME/.local/bin/rclone`, `gdrive:` remote, `--transfers 16 --checkers 16 --drive-chunk-size 64M --fast-list`, matching `scripts/gdrive_sync.sh`) by default; pass `--backend gdrive` to use the `gdrive` CLI instead.

## Self-Check

```bash
python3 -m factory --check
```
