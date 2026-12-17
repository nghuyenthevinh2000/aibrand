"""Thin stdlib subprocess wrappers for gdrive and gsheets CLIs."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

DRIVE_ID_RE = re.compile(r"\b([A-Za-z0-9_-]{15,})\b")
_MARKDOWN_VIOLATIONS = (
    (re.compile(r"\*\*"), "bold '**'"),
    (re.compile(r"__[^\s_][^_]*__"), "underline '__...__'"),
    (re.compile(r"(?m)^#{1,6}[ \t]+"), "heading '#'"),
    (re.compile(r"\[[^\]]+\]\(https?://[^)]+\)"), "link '[text](url)'"),
    (re.compile(r"```"), "code fence '```'"),
)


def validate_post_caption(text: str) -> None:
    """Reject raw Markdown syntax before sending a caption to social platforms."""
    for pattern, label in _MARKDOWN_VIOLATIONS:
        m = pattern.search(text)
        if m:
            raise ValueError(f"Caption contains raw Markdown ({label}) near {m.group(0)!r}; strip Markdown before posting.")

def _run_cli(cmd: Sequence[str], *, env: Optional[Dict[str, str]] = None) -> Tuple[Any, str]:
    proc = subprocess.run(list(cmd), capture_output=True, text=True, env=env)
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    if proc.returncode != 0:
        detail = stderr or stdout or f"exit code {proc.returncode}"
        raise RuntimeError(f"Command failed ({' '.join(cmd)}): {detail}")
    if not stdout:
        return None, ""
    try:
        return json.loads(stdout), stdout
    except json.JSONDecodeError:
        return None, stdout


def _extract_id(payload: Any, raw_text: str = "") -> Optional[str]:
    if isinstance(payload, dict):
        if payload.get("id"):
            return str(payload["id"])
        for list_key in ("files", "items", "results"):
            items = payload.get(list_key)
            if isinstance(items, list) and items and isinstance(items[0], dict) and items[0].get("id"):
                return str(items[0]["id"])
    elif isinstance(payload, list) and payload:
        first = payload[0]
        if isinstance(first, dict) and first.get("id"):
            return str(first["id"])
    if raw_text:
        m = DRIVE_ID_RE.search(raw_text)
        if m:
            return m.group(1)
    return None


def ensure_gdrive_folder(name: str, *, parent_id: Optional[str] = None) -> str:
    """Find an existing Google Drive folder by exact name (and parent) or create it."""
    search_cmd = ["gdrive", "readonly", "search", "--name-exact", name, "--type", "folder", "--json"]
    if parent_id:
        search_cmd.extend(["--parent-id", parent_id])
    payload, raw = _run_cli(search_cmd)
    found_id = _extract_id(payload)
    if found_id:
        return found_id

    mkdir_cmd = ["gdrive", "mutate", "mkdir", name, "--json"]
    if parent_id:
        mkdir_cmd.extend(["--parent", parent_id])
    payload, raw = _run_cli(mkdir_cmd)
    created_id = _extract_id(payload, raw)
    if not created_id:
        raise RuntimeError(f"Could not determine folder ID after creating Drive folder {name!r}: {raw}")
    return created_id


def upload_video_bundle(page_folder_id: str, slug: str, final_dir: Path) -> Dict[str, Any]:
    """Upload final.mp4, template.json, and caption.md into <page_folder_id>/<slug>/."""
    final_dir = Path(final_dir)
    if not final_dir.exists():
        raise FileNotFoundError(f"Final video directory does not exist: {final_dir}")

    slug_folder_id = ensure_gdrive_folder(slug, parent_id=page_folder_id)
    uploaded: Dict[str, str] = {}
    for fname in ("final.mp4", "template.json", "caption.md"):
        fpath = final_dir / fname
        if not fpath.exists():
            continue
        cmd = ["gdrive", "mutate", "upload", str(fpath), "--parent", slug_folder_id, "--json"]
        payload, raw = _run_cli(cmd, env=_buffer_env())
        uploaded[fname] = _extract_id(payload, raw) or "uploaded"

    if not uploaded:
        raise FileNotFoundError(f"No deliverable files (final.mp4/template.json/caption.md) found in {final_dir}")

    return {"slug_folder_id": slug_folder_id, "uploaded": uploaded}


def find_rclone() -> Optional[str]:
    """Resolve rclone binary matching scripts/gdrive_sync.sh ($RCLONE, ~/.local/bin/rclone, PATH)."""
    env_bin = os.environ.get("RCLONE", "").strip()
    if env_bin and Path(env_bin).exists():
        return env_bin
    local_bin = Path.home() / ".local" / "bin" / "rclone"
    if local_bin.exists():
        return str(local_bin)
    return shutil.which("rclone")


def _clean_folder_id(value: str) -> str:
    """Return stripped Drive folder ID, ignoring template placeholders like REPLACE_WITH_*."""
    cleaned = str(value or "").strip()
    if not cleaned or cleaned.upper().startswith("REPLACE_WITH_") or (cleaned.startswith("<") and cleaned.endswith(">")):
        return ""
    return cleaned


def build_rclone_upload_cmd(
    final_dir: Path,
    *,
    page_id: str,
    slug: str,
    remote: str = "gdrive:",
    remote_dir: str = "factory-pages",
    page_folder_id: str = "",
    root_folder_id: str = "",
    page_gdrive_path: str = "",
    transfers: int = 16,
    checkers: int = 16,
    chunk_size: str = "64M",
    dry_run: bool = False,
) -> List[str]:
    """Build a fast rclone copy command for one <page>/<slug> video bundle."""
    rclone_bin = find_rclone() or "rclone"
    rem = remote if remote.endswith(":") else f"{remote}:"
    page_folder_id = _clean_folder_id(page_folder_id)
    root_folder_id = _clean_folder_id(root_folder_id)
    extra_flags: List[str] = []

    if page_gdrive_path:
        dest = f"{page_gdrive_path.rstrip('/')}/{slug}"
    elif page_folder_id:
        dest = f"{rem}{slug}"
        extra_flags.extend(["--drive-root-folder-id", page_folder_id])
    elif root_folder_id:
        dest = f"{rem}{page_id}/{slug}"
        extra_flags.extend(["--drive-root-folder-id", root_folder_id])
    else:
        base = remote_dir.strip("/")
        dest = f"{rem}{base}/{page_id}/{slug}" if base else f"{rem}{page_id}/{slug}"

    cmd = [
        rclone_bin, "copy", str(final_dir), dest,
        "--transfers", str(transfers),
        "--checkers", str(checkers),
        "--drive-chunk-size", chunk_size,
        "--drive-skip-gdocs",
        "--include", "/final.mp4",
        "--include", "/template.json",
        "--include", "/caption.md",
        "--exclude", "*",
        *extra_flags,
    ]
    if dry_run:
        cmd.append("--dry-run")
    return cmd


def build_rclone_batch_sync_cmd(
    workspace_pages_dir: Path,
    *,
    remote: str = "gdrive:",
    remote_dir: str = "factory-pages",
    root_folder_id: str = "",
    transfers: int = 16,
    checkers: int = 16,
    chunk_size: str = "64M",
    dry_run: bool = False,
) -> List[str]:
    """Build a one-shot parallel rclone copy command syncing all pages/*/videos/* bundles."""
    rclone_bin = find_rclone() or "rclone"
    rem = remote if remote.endswith(":") else f"{remote}:"
    root_folder_id = _clean_folder_id(root_folder_id)
    extra_flags: List[str] = []

    if root_folder_id:
        dest = rem
        extra_flags.extend(["--drive-root-folder-id", root_folder_id])
    else:
        base = remote_dir.strip("/")
        dest = f"{rem}{base}" if base else rem

    cmd = [
        rclone_bin, "copy", str(workspace_pages_dir), dest,
        "--fast-list",
        "--transfers", str(transfers),
        "--checkers", str(checkers),
        "--drive-chunk-size", chunk_size,
        "--drive-skip-gdocs",
        "--include", "/*/videos/*/final.mp4",
        "--include", "/*/videos/*/template.json",
        "--include", "/*/videos/*/caption.md",
        "--exclude", "*",
        *extra_flags,
    ]
    if dry_run:
        cmd.append("--dry-run")
    return cmd


def rclone_upload_video_bundle(
    final_dir: Path,
    *,
    page_id: str,
    slug: str,
    remote: str = "gdrive:",
    remote_dir: str = "factory-pages",
    page_folder_id: str = "",
    root_folder_id: str = "",
    page_gdrive_path: str = "",
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Upload final.mp4, template.json, and caption.md for one video using rclone."""
    final_dir = Path(final_dir)
    if not final_dir.exists():
        raise FileNotFoundError(f"Final video directory does not exist: {final_dir}")
    cmd = build_rclone_upload_cmd(
        final_dir,
        page_id=page_id,
        slug=slug,
        remote=remote,
        remote_dir=remote_dir,
        page_folder_id=page_folder_id,
        root_folder_id=root_folder_id,
        page_gdrive_path=page_gdrive_path,
        dry_run=dry_run,
    )
    _, raw = _run_cli(cmd)
    return {"backend": "rclone", "dest": cmd[3], "cmd": cmd, "output": raw}


def rclone_batch_sync_videos(
    workspace_pages_dir: Path,
    *,
    remote: str = "gdrive:",
    remote_dir: str = "factory-pages",
    root_folder_id: str = "",
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Parallel-sync all pages/*/videos/* deliverables in one rclone pass."""
    pages_dir = Path(workspace_pages_dir)
    if not pages_dir.exists():
        raise FileNotFoundError(f"Pages directory does not exist: {pages_dir}")
    cmd = build_rclone_batch_sync_cmd(
        pages_dir,
        remote=remote,
        remote_dir=remote_dir,
        root_folder_id=root_folder_id,
        dry_run=dry_run,
    )
    _, raw = _run_cli(cmd)
    return {"backend": "rclone", "dest": cmd[3], "cmd": cmd, "output": raw}


def _write_temp_ops(ops: List[Dict[str, Any]]) -> Path:
    fd, tmp_name = tempfile.mkstemp(prefix="gsheets_ops_", suffix=".json")
    os.close(fd)
    tmp_path = Path(tmp_name)
    tmp_path.write_text(json.dumps(ops, ensure_ascii=False), encoding="utf-8")
    return tmp_path


def _extract_sheet_titles(payload: Any) -> List[str]:
    if isinstance(payload, list):
        return [str(s.get("title") or s.get("name") or "") for s in payload if isinstance(s, dict)]
    if isinstance(payload, dict):
        sheets = payload.get("sheets")
        if isinstance(sheets, list):
            titles = []
            for s in sheets:
                if not isinstance(s, dict):
                    continue
                props = s.get("properties") if isinstance(s.get("properties"), dict) else s
                title = props.get("title") or props.get("name") or ""
                if title:
                    titles.append(str(title))
            return titles
    return []


def ensure_gsheet_tab(spreadsheet_id: str, tab: str, headers: Sequence[str]) -> None:
    """Ensure the target sheet tab exists and has the header row in A1."""
    payload, _ = _run_cli(["gsheets", "readonly", "list-sheets", spreadsheet_id, "--json"])
    titles = _extract_sheet_titles(payload)
    if tab not in titles:
        _run_cli(["gsheets", "mutate", "add-sheet", spreadsheet_id, "--title", tab, "--json"])

    col_end = chr(ord("A") + min(25, max(0, len(headers) - 1)))
    range_ref = f"'{tab}'!A1:{col_end}1"
    existing, _ = _run_cli(["gsheets", "readonly", "read", spreadsheet_id, range_ref, "--json"])
    has_header = False
    if isinstance(existing, list) and existing and existing[0]:
        has_header = True
    elif isinstance(existing, dict) and (existing.get("values") or existing.get("data")):
        vals = existing.get("values") or existing.get("data")
        has_header = bool(vals and vals[0])

    if not has_header:
        tmp = _write_temp_ops([{"op": "write", "range": f"'{tab}'!A1", "data": [list(headers)], "value_input": "RAW"}])
        try:
            _run_cli(["gsheets", "mutate", "batch", spreadsheet_id, "-f", str(tmp), "--value-input", "RAW", "--json"])
        finally:
            tmp.unlink(missing_ok=True)


def sync_rows_to_gsheet(
    spreadsheet_id: str,
    rows: List[List[Any]],
    *,
    tab: str = "Research",
    headers: Sequence[str] = (),
    chunk_size: int = 200,
) -> Dict[str, Any]:
    """Append rows to a Google Sheet tab in chunks via `gsheets mutate batch`."""
    if not spreadsheet_id:
        raise ValueError("Missing Google Spreadsheet ID.")
    if headers:
        ensure_gsheet_tab(spreadsheet_id, tab, headers)

    appended = 0
    for i in range(0, len(rows), max(1, chunk_size)):
        chunk = rows[i : i + max(1, chunk_size)]
        if not chunk:
            continue
        ops = [{"op": "append", "range": f"'{tab}'!A1", "data": chunk, "value_input": "RAW"}]
        tmp = _write_temp_ops(ops)
        try:
            _run_cli(["gsheets", "mutate", "batch", spreadsheet_id, "-f", str(tmp), "--value-input", "RAW", "--json"])
        finally:
            tmp.unlink(missing_ok=True)
        appended += len(chunk)

    return {"spreadsheet_id": spreadsheet_id, "tab": tab, "appended_rows": appended}


def find_buffer() -> Optional[str]:
    """Resolve the `@bufferapp/cli` binary (`buffer`)."""
    return shutil.which("buffer")


def _buffer_env() -> Dict[str, str]:
    """Build subprocess env with BUFFER_API_KEY loaded from local .env files if unset."""
    env = os.environ.copy()
    if env.get("BUFFER_API_KEY"):
        return env
    repo_root = Path(__file__).resolve().parents[1]
    for env_path in (repo_root / ".env", repo_root / "local" / "deployment-service" / ".env"):
        if not env_path.exists():
            continue
        for line in env_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("BUFFER_API_KEY=") and not s.startswith("#"):
                val = s.split("=", 1)[1].strip().strip("'\"")
                if val:
                    env["BUFFER_API_KEY"] = val
                    return env
    return env


def buffer_channels_list(*, organization_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """List connected Buffer channels via `buffer channels list --output json`."""
    buf = find_buffer() or "buffer"
    env = _buffer_env()
    org_ids = [organization_id] if organization_id else []
    if not org_ids:
        acct, _ = _run_cli([buf, "account", "--fields", "organizations.{id,name}", "--output", "json"], env=env)
        if isinstance(acct, dict):
            org_ids = [str(o["id"]) for o in (acct.get("organizations") or []) if isinstance(o, dict) and o.get("id")]

    channels: List[Dict[str, Any]] = []
    for org_id in org_ids:
        payload, _ = _run_cli(
            [buf, "channels", "list", "--organization-id", org_id, "--fields", "id,service,name,displayName", "--output", "json"],
            env=env,
        )
        items = payload.get("items") if isinstance(payload, dict) else payload
        if isinstance(items, list):
            channels.extend(x for x in items if isinstance(x, dict))
    return channels


def resolve_buffer_channel_id(page: Dict[str, Any]) -> str:
    """Resolve Buffer channelId from page config or by matching connected Buffer channels."""
    explicit = str(page.get("buffer_channel_id") or "").strip()
    if explicit:
        return explicit

    platform = str(page.get("platform") or "tiktok").strip().lower()
    handle = str(page.get("handle") or page.get("name") or page.get("page_id") or "").strip().lstrip("@").lower()
    channels = [c for c in buffer_channels_list() if str(c.get("service") or "").strip().lower() == platform]
    for ch in channels:
        names = {
            str(ch.get("name") or "").strip().lstrip("@").lower(),
            str(ch.get("displayName") or "").strip().lstrip("@").lower(),
        }
        if handle and handle in names:
            return str(ch["id"])
    if len(channels) == 1:
        return str(channels[0]["id"])
    raise RuntimeError(
        f"Could not auto-resolve Buffer channel for {page.get('page_id')!r} ({platform}). "
        "Run `buffer channels list` and pass `--channel-id` or set `buffer_channel_id` on the page."
    )


def build_buffer_post_cmd(
    channel_id: str,
    video_path: Path,
    *,
    text: str = "",
    mode: str = "addToQueue",
    due_at: Optional[str] = None,
    draft: bool = False,
    dry_run: bool = False,
) -> List[str]:
    """Build `buffer posts create` command for a local video post."""
    validate_post_caption(text)
    payload: Dict[str, Any] = {
        "channelId": channel_id,
        "schedulingType": "automatic",
        "mode": mode,
        "text": text,
        "assets": [{"video": {"url": str(Path(video_path).resolve())}}],
    }
    if due_at:
        payload["dueAt"] = due_at
    if draft:
        payload["saveToDraft"] = True

    cmd = [find_buffer() or "buffer", "posts", "create", "--json", json.dumps(payload, ensure_ascii=False), "--output", "json"]
    if dry_run:
        cmd.append("--dry-run")
    return cmd


def publish_video_to_buffer(
    channel_id: str,
    final_dir: Path,
    *,
    text: Optional[str] = None,
    mode: str = "addToQueue",
    due_at: Optional[str] = None,
    draft: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Upload final.mp4 + caption.md from <final_dir> and create a Buffer post."""
    final_dir = Path(final_dir)
    video_path = final_dir / "final.mp4"
    if not video_path.exists():
        raise FileNotFoundError(f"Missing final.mp4 in {final_dir}")

    if text is None:
        cap_path = final_dir / "caption.md"
        text = cap_path.read_text(encoding="utf-8").strip() if cap_path.exists() else ""

    cmd = build_buffer_post_cmd(
        channel_id,
        video_path,
        text=text,
        mode=mode,
        due_at=due_at,
        draft=draft,
        dry_run=dry_run,
    )
    payload, raw = _run_cli(cmd, env=_buffer_env())
    return {"channel_id": channel_id, "video": str(video_path), "dry_run": dry_run, "response": payload or raw}
