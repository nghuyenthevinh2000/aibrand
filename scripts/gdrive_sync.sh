#!/usr/bin/env bash
set -euo pipefail

RCLONE="${RCLONE:-$HOME/.local/bin/rclone}"
LOCAL_DIR="${GDRIVE_SYNC_LOCAL_DIR:-/home/vinh/computer-science/social-content/projects/aibrand/local/AI Branding}"

exec "$RCLONE" bisync gdrive: "$LOCAL_DIR" \
  --transfers 16 --checkers 16 \
  --drive-skip-gdocs --resilient --recover \
  --conflict-resolve newer --max-delete 25 \
  --exclude ".env" --exclude ".env.*" --exclude ".agents/**" \
  --exclude ".git/**" --exclude "node_modules/**" --exclude "__pycache__/**" \
  "$@"
