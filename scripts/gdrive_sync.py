#!/usr/bin/env python3
"""Two-way folder sync between local/ and Google Drive using the `gdrive` CLI."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

FOLDER_MIME = "application/vnd.google-apps.folder"
GOOGLE_APP_PREFIX = "application/vnd.google-apps."
SKIP_NAMES = {".env", ".git", ".agents", "node_modules", "__pycache__"}
DEFAULT_ENV = Path(__file__).resolve().parent.parent / "local/deployment-service/.env"


def load_env(path: Path) -> dict[str, str]:
    """Read KEY=VALUE pairs from a .env file without external dependencies."""
    env: dict[str, str] = {}
    if not path.is_file():
        return env
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def should_skip(name: str) -> bool:
    """Skip secrets (.env*) and heavy/VCS directories."""
    return name in SKIP_NAMES or name.startswith(".env.")


def parse_iso_ts(value: str) -> float:
    """Convert Drive RFC3339 timestamp to UTC epoch seconds."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def decide_action(
    local_mtime: float | None,
    remote_mtime: float | None,
    direction: str,
    tolerance: float = 2.0,
) -> str:
    """Return 'pull', 'push', or 'skip' based on existence, mtime, and direction."""
    if local_mtime is None and remote_mtime is not None:
        return "pull" if direction in ("both", "pull") else "skip"
    if remote_mtime is None and local_mtime is not None:
        return "push" if direction in ("both", "push") else "skip"
    if local_mtime is None or remote_mtime is None:
        return "skip"
    diff = remote_mtime - local_mtime
    if diff > tolerance and direction in ("both", "pull"):
        return "pull"
    if -diff > tolerance and direction in ("both", "push"):
        return "push"
    return "skip"


def run_gdrive(*args: str, parse_json: bool = False):
    """Execute `gdrive` with retry on Drive API rateLimitExceeded."""
    for attempt in range(4):
        res = subprocess.run(["gdrive", *args], capture_output=True, text=True)
        if res.returncode == 0:
            return json.loads(res.stdout) if parse_json and res.stdout.strip() else res.stdout
        err = res.stderr.strip() or res.stdout.strip()
        if "rateLimitExceeded" in err and attempt < 3:
            time.sleep(5 * (2**attempt))
            continue
        raise RuntimeError(f"gdrive {' '.join(args)} failed:\n{err}")


def sync_dir(folder_id: str, local_dir: Path, direction: str, dry_run: bool) -> dict[str, int]:
    """Recursively sync `local_dir` with Drive `folder_id` (non-destructive)."""
    stats = {"pulled": 0, "pushed": 0, "mkdir": 0, "skipped": 0}
    remote_items = {
        item["name"]: item
        for item in (run_gdrive("readonly", "ls", folder_id, "--max", "0", "--json", parse_json=True) or [])
        if not should_skip(item["name"])
    }
    local_items = (
        {p.name: p for p in local_dir.iterdir() if not should_skip(p.name)}
        if local_dir.exists()
        else {}
    )

    for name in sorted(set(remote_items) | set(local_items)):
        r = remote_items.get(name)
        l = local_items.get(name)

        if (r and r["mimeType"] == FOLDER_MIME) or (l and l.is_dir()):
            if r and r["mimeType"] != FOLDER_MIME or (l and not l.is_dir()):
                print(f"[skip] type mismatch: {local_dir / name}")
                stats["skipped"] += 1
                continue
            sub_local = local_dir / name
            sub_id = r["id"] if r else None
            if not l and direction in ("both", "pull"):
                print(f"[mkdir local] {sub_local}")
                stats["mkdir"] += 1
                if not dry_run:
                    sub_local.mkdir(parents=True, exist_ok=True)
            if not r and direction in ("both", "push"):
                print(f"[mkdir drive] {name} (parent={folder_id})")
                stats["mkdir"] += 1
                if not dry_run:
                    sub_id = run_gdrive("mutate", "mkdir", name, "--parent", folder_id, "--json", parse_json=True)["id"]
            if sub_id and (sub_local.exists() or dry_run):
                sub_stats = sync_dir(sub_id, sub_local, direction, dry_run)
                for k, v in sub_stats.items():
                    stats[k] += v
            continue

        if r and r["mimeType"].startswith(GOOGLE_APP_PREFIX):
            stats["skipped"] += 1
            continue

        l_mtime = l.stat().st_mtime if l else None
        r_mtime = parse_iso_ts(r["modifiedTime"]) if r else None
        action = decide_action(l_mtime, r_mtime, direction)
        target = local_dir / name

        if action == "pull":
            print(f"[pull] {target}")
            stats["pulled"] += 1
            if not dry_run:
                target.parent.mkdir(parents=True, exist_ok=True)
                run_gdrive("readonly", "download", r["id"], "--out", str(target))
                os.utime(target, (r_mtime, r_mtime))
        elif action == "push":
            print(f"[push] {target}")
            stats["pushed"] += 1
            if not dry_run:
                if r:
                    run_gdrive("mutate", "update", r["id"], str(target))
                else:
                    run_gdrive("mutate", "upload", str(target), "--parent", folder_id)
        else:
            stats["skipped"] += 1
    return stats


def _self_test() -> None:
    assert should_skip(".env") and should_skip(".env.local") and not should_skip("data.json")
    assert decide_action(None, 100.0, "both") == "pull"
    assert decide_action(None, 100.0, "push") == "skip"
    assert decide_action(100.0, None, "both") == "push"
    assert decide_action(100.0, 101.0, "both") == "skip"
    assert decide_action(100.0, 110.0, "both") == "pull"
    assert decide_action(110.0, 100.0, "both") == "push"
    print("self-test ok")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--direction", choices=("both", "pull", "push"), default="both")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without modifying files")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        _self_test()
        return 0

    env = load_env(args.env_file)
    folder_id = os.environ.get("GDRIVE_SYNC_FOLDER_ID") or env.get("GDRIVE_SYNC_FOLDER_ID")
    local_dir = Path(os.environ.get("GDRIVE_SYNC_LOCAL_DIR") or env.get("GDRIVE_SYNC_LOCAL_DIR") or (Path(__file__).resolve().parent.parent / "local/AI Branding"))
    if not folder_id:
        print(f"Missing GDRIVE_SYNC_FOLDER_ID in {args.env_file}", file=sys.stderr)
        return 1

    stats = sync_dir(folder_id, local_dir, args.direction, args.dry_run)
    print(f"Done (dry_run={args.dry_run}): {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
