"""Page registry and per-page brand template store for the content factory."""

from __future__ import annotations

import copy
import csv
import json
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence

from factory import (
    BASE_TEMPLATES_DIR,
    COMPOSIO_TEMPLATE,
    REPO_ROOT,
    atomic_write_json,
    ensure_tools_on_path,
)

PAGE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")
SUPPORTED_PLATFORMS = {"facebook", "tiktok", "instagram", "youtube"}
DEFAULT_CDP_PORT = 9222

DEFAULT_WORKSPACE_CONFIG: Dict[str, Any] = {
    "gsheet_id": "",
    "gsheet_tab": "Research",
    "gdrive_root_folder_id": "",
    "gdrive_remote": "gdrive:",
    "gdrive_remote_dir": "video",
    "upload_backend": "rclone",
    "default_base_template": "nas-daily-review",
    "default_voice_id": "6adFm46eyy74snVn6YrT",
    "default_render_engine": "hyperframes@0.8.34",
}

REQUIRED_TEMPLATE_KEYS = (
    "width",
    "height",
    "fps",
    "theme",
    "caption_look",
    "caption_box",
    "voice",
    "audio_mix",
)


def _workspace_config_path(workspace: Path) -> Path:
    return Path(workspace) / "factory.json"


def _pages_path(workspace: Path) -> Path:
    return Path(workspace) / "pages.json"


def page_dir(workspace: Path, page_id: str) -> Path:
    return Path(workspace) / "pages" / page_id


def page_template_path(workspace: Path, page_id: str) -> Path:
    return page_dir(workspace, page_id) / "template.json"


def page_research_dir(workspace: Path, page_id: str) -> Path:
    return page_dir(workspace, page_id) / "research"


def page_videos_dir(workspace: Path, page_id: str) -> Path:
    return page_dir(workspace, page_id) / "videos"


def page_work_dir(workspace: Path, page_id: str, slug: str) -> Path:
    return Path(workspace) / "work" / page_id / slug


def load_workspace_config(workspace: Path) -> Dict[str, Any]:
    path = _workspace_config_path(workspace)
    cfg = copy.deepcopy(DEFAULT_WORKSPACE_CONFIG)
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            cfg.update(raw)
    return cfg


def save_workspace_config(workspace: Path, cfg: Dict[str, Any]) -> Path:
    merged = copy.deepcopy(DEFAULT_WORKSPACE_CONFIG)
    merged.update(cfg)
    return atomic_write_json(_workspace_config_path(workspace), merged)


def init_workspace(
    workspace: Path,
    *,
    gsheet_id: str = "",
    gsheet_tab: str = "Research",
    gdrive_root_folder_id: str = "",
    gdrive_remote: str = "",
    gdrive_remote_dir: str = "",
    from_inflow: Optional[Path] = None,
) -> Dict[str, Any]:
    """Initialize a factory workspace directory, config, and optional initial page import."""
    ws = Path(workspace)
    for sub in ("pages", "work", "state", "research", "profiles"):
        (ws / sub).mkdir(parents=True, exist_ok=True)

    cfg = load_workspace_config(ws)
    if gsheet_id:
        cfg["gsheet_id"] = gsheet_id.strip()
    if gsheet_tab:
        cfg["gsheet_tab"] = gsheet_tab.strip()
    if gdrive_root_folder_id:
        cfg["gdrive_root_folder_id"] = gdrive_root_folder_id.strip()
    if gdrive_remote:
        cfg["gdrive_remote"] = gdrive_remote.strip()
    if gdrive_remote_dir:
        cfg["gdrive_remote_dir"] = gdrive_remote_dir.strip()
    save_workspace_config(ws, cfg)

    if not _pages_path(ws).exists():
        atomic_write_json(_pages_path(ws), {"pages": []})

    imported_count = 0
    if from_inflow is not None:
        imported = import_pages(ws, Path(from_inflow))
        imported_count = len(imported)

    return {
        "workspace": str(ws),
        "config": cfg,
        "imported_pages": imported_count,
    }


def deep_merge(base: Dict[str, Any], overrides: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge overrides onto a copy of base."""
    out = copy.deepcopy(base)
    for k, v in (overrides or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def parse_typed_value(raw: str) -> Any:
    """Parse JSON literals (bool, int, float, list, dict) or fall back to raw string."""
    stripped = raw.strip()
    if stripped == "":
        return ""
    if stripped in ("true", "false", "null") or stripped[0] in ('"', "[", "{", "-") or stripped[0].isdigit():
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            pass
    return raw


def set_dotted_key(obj: Dict[str, Any], dotted_key: str, value: Any) -> Dict[str, Any]:
    """Set a nested key like 'theme.bgTop' or 'voice.voice_id' on obj in place."""
    parts = [p for p in dotted_key.split(".") if p]
    if not parts:
        raise ValueError("Empty key path.")
    cur = obj
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = parse_typed_value(value) if isinstance(value, str) else value
    return obj


def load_base_template(base_name: str = "nas-daily-review") -> Dict[str, Any]:
    """Load a base brand template from video_engine/templates/ or composio-pitch."""
    name = (base_name or "nas-daily-review").strip()
    candidate = BASE_TEMPLATES_DIR / f"{name}.template.json"
    if candidate.exists():
        tmpl = json.loads(candidate.read_text(encoding="utf-8"))
    elif name == "composio-pitch" and COMPOSIO_TEMPLATE.exists():
        tmpl = json.loads(COMPOSIO_TEMPLATE.read_text(encoding="utf-8"))
    else:
        fallback = BASE_TEMPLATES_DIR / "nas-daily-review.template.json"
        if fallback.exists():
            tmpl = json.loads(fallback.read_text(encoding="utf-8"))
        elif COMPOSIO_TEMPLATE.exists():
            tmpl = json.loads(COMPOSIO_TEMPLATE.read_text(encoding="utf-8"))
        else:
            raise FileNotFoundError(f"Base template {name!r} not found in {BASE_TEMPLATES_DIR}")

    tmpl.setdefault("base_template", name)
    tmpl.setdefault("render_engine", "hyperframes@0.8.34")
    tmpl.setdefault("show_step_header", False)
    tmpl.setdefault("caption_look", "boxed_highlight")
    tmpl.setdefault(
        "caption_box",
        {
            "top": 1152,
            "height": 768,
            "font_size": 48,
            "max_lines": 2,
            "highlight_bg": "#63F2F7",
            "highlight_border": "#111111",
        },
    )
    return tmpl


def validate_template(tmpl: Dict[str, Any]) -> List[str]:
    """Return a list of validation errors for a brand template (empty list = valid)."""
    errors: List[str] = []
    if not isinstance(tmpl, dict):
        return ["Template must be a JSON object."]

    for key in REQUIRED_TEMPLATE_KEYS:
        if key not in tmpl:
            errors.append(f"Missing required key: {key}")

    for dim in ("width", "height", "fps"):
        val = tmpl.get(dim)
        if not isinstance(val, (int, float)) or val <= 0:
            errors.append(f"'{dim}' must be a positive number (got {val!r}).")

    theme = tmpl.get("theme")
    if isinstance(theme, dict):
        for color_key in ("bgTop", "bgBot", "card", "cardBorder", "text", "muted", "cyan", "orange"):
            cval = theme.get(color_key)
            if cval is not None and (not isinstance(cval, str) or not HEX_COLOR_RE.match(cval)):
                errors.append(f"Invalid hex color theme.{color_key}: {cval!r}")
    elif "theme" in tmpl:
        errors.append("'theme' must be an object.")

    voice = tmpl.get("voice")
    if isinstance(voice, dict):
        if voice.get("provider") != "elevenlabs":
            errors.append(f"voice.provider must be 'elevenlabs' (got {voice.get('provider')!r}).")
        if voice.get("model_id") != "eleven_v3":
            errors.append(f"voice.model_id must be 'eleven_v3' (got {voice.get('model_id')!r}).")
        if not str(voice.get("voice_id") or "").strip():
            errors.append("voice.voice_id must be a non-empty string.")
    elif "voice" in tmpl:
        errors.append("'voice' must be an object.")

    cbox = tmpl.get("caption_box")
    if isinstance(cbox, dict):
        for ck in ("highlight_bg", "highlight_border"):
            cval = cbox.get(ck)
            if cval is not None and (not isinstance(cval, str) or not HEX_COLOR_RE.match(cval)):
                errors.append(f"Invalid hex color caption_box.{ck}: {cval!r}")
    elif "caption_box" in tmpl:
        errors.append("'caption_box' must be an object.")

    return errors


def validate_video_bundle(final_dir: Path, page: Dict[str, Any]) -> List[str]:
    """Verify a video bundle's final.mp4, template.json, and caption.md match the target page."""
    errors: List[str] = []
    final_dir = Path(final_dir)
    if not (final_dir / "final.mp4").is_file():
        errors.append(f"Missing final.mp4 in {final_dir}")

    page_id = str(page.get("page_id") or "").strip().lower()
    expected_base = str(page.get("base_template") or "").strip()

    tmpl_path = final_dir / "template.json"
    if tmpl_path.is_file():
        try:
            tmpl = json.loads(tmpl_path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"Invalid template.json in {final_dir}: {exc}")
            tmpl = {}
        if isinstance(tmpl, dict):
            t_name = str(tmpl.get("name") or "").strip().lower()
            if t_name and page_id and t_name != page_id:
                errors.append(f"template.json name {t_name!r} does not match target page {page_id!r}")
            t_base = str(tmpl.get("base_template") or "").strip()
            if t_base and expected_base and t_base != expected_base:
                errors.append(f"template.json base_template {t_base!r} != page base_template {expected_base!r}")

    cap_path = final_dir / "caption.md"
    if cap_path.is_file():
        for raw in cap_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            m = re.match(r"^\s*-\s*Page\s*:\s*(.+)$", raw, re.I)
            if m and page_id:
                cap_page = m.group(1).strip().split()[0].lower()
                if cap_page != page_id:
                    errors.append(f"caption.md Page {cap_page!r} does not match target page {page_id!r}")
    return errors


def _resolve_template_path(workspace: Path, page: Dict[str, Any]) -> Path:
    raw = str(page.get("template_path") or "").strip()
    if raw:
        p = Path(raw)
        return p if p.is_absolute() else Path(workspace) / p
    return page_template_path(workspace, page["page_id"])


def load_page_template(workspace: Path, page_id: str) -> Dict[str, Any]:
    pages = {p["page_id"]: p for p in load_pages(workspace)}
    page = pages.get(page_id)
    path = _resolve_template_path(workspace, page) if page else page_template_path(workspace, page_id)
    if not path.exists():
        raise FileNotFoundError(f"Template not found for page {page_id!r}: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def save_page_template(workspace: Path, page_id: str, tmpl: Dict[str, Any]) -> Path:
    errs = validate_template(tmpl)
    if errs:
        raise ValueError(f"Invalid template for {page_id!r}: {'; '.join(errs)}")
    pages = {p["page_id"]: p for p in load_pages(workspace)}
    page = pages.get(page_id)
    path = _resolve_template_path(workspace, page) if page else page_template_path(workspace, page_id)
    return atomic_write_json(path, tmpl)


def _normalize_page_record(
    raw: Dict[str, Any],
    workspace: Path,
    cfg: Dict[str, Any],
    default_topic: str = "default",
) -> Dict[str, Any]:
    page_id = str(raw.get("page_id") or raw.get("channel_id") or raw.get("id") or raw.get("handle") or "").strip().lower()
    if not page_id or not PAGE_ID_RE.match(page_id):
        raise ValueError(f"Invalid or missing page_id {page_id!r}; must match {PAGE_ID_RE.pattern}.")

    platform = str(raw.get("platform") or "facebook").strip().lower()
    if platform not in SUPPORTED_PLATFORMS:
        raise ValueError(f"Unsupported platform {platform!r} for page {page_id!r}.")

    raw_follows = raw.get("follow_pages") or ()
    if isinstance(raw_follows, str):
        follow_pages = [u.strip() for u in re.split(r"[|;,]", raw_follows) if u.strip()]
    else:
        follow_pages = [str(u).strip() for u in raw_follows if str(u).strip()]

    port_raw = raw.get("cdp_port")
    cdp_port = int(port_raw) if port_raw not in (None, "") else None
    profile_dir = str(raw.get("profile_dir") or (Path(workspace) / "profiles" / page_id)).strip()
    base_template = str(raw.get("base_template") or cfg.get("default_base_template") or "nas-daily-review").strip()
    tmpl_rel = str(raw.get("template_path") or f"pages/{page_id}/template.json").strip()

    return {
        "page_id": page_id,
        "name": str(raw.get("name") or raw.get("handle") or page_id).strip(),
        "topic": str(raw.get("topic") or default_topic).strip() or "default",
        "platform": platform,
        "handle": str(raw.get("handle") or page_id).strip(),
        "profile_dir": profile_dir,
        "cdp_port": cdp_port,
        "cdp_url": str(raw.get("cdp_url") or "").strip() or None,
        "proxy_server": str(raw.get("proxy_server") or "").strip() or None,
        "feed_url": str(raw.get("feed_url") or "").strip() or None,
        "follow_pages": follow_pages,
        "base_template": base_template,
        "template_path": tmpl_rel,
        "content_strategy": str(raw.get("content_strategy") or raw.get("strategy") or raw.get("topic") or default_topic).strip() or "default",
        "strategy_summary": str(raw.get("strategy_summary") or "").strip(),
        "outlier_content_line": str(raw.get("outlier_content_line") or raw.get("content_strategy") or raw.get("topic") or default_topic).strip(),
        "research_tools": list(raw.get("research_tools") or ()),
        "gdrive_folder_id": (
            ""
            if str(raw.get("gdrive_folder_id") or "").strip().upper().startswith("REPLACE_WITH_")
            else str(raw.get("gdrive_folder_id") or "").strip()
        ),
        "gdrive_path": str(raw.get("gdrive_path") or "").strip(),
        "gsheet_id": str(raw.get("gsheet_id") or "").strip(),
        "buffer_channel_id": str(raw.get("buffer_channel_id") or "").strip(),
        "postiz_integration_id": str(raw.get("postiz_integration_id") or "").strip(),
    }


def _assign_missing_cdp_ports(pages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    used_ports = {int(p["cdp_port"]) for p in pages if p.get("cdp_port") is not None}
    next_port = DEFAULT_CDP_PORT
    assigned_by_profile: Dict[str, int] = {}
    for p in pages:
        if p.get("cdp_url") or p.get("cdp_port") is not None:
            continue
        prof_key = str(Path(p["profile_dir"]).expanduser().resolve()) if p.get("profile_dir") else p["page_id"]
        if prof_key not in assigned_by_profile:
            while next_port in used_ports:
                next_port += 1
            assigned_by_profile[prof_key] = next_port
            used_ports.add(next_port)
            next_port += 1
        p["cdp_port"] = assigned_by_profile[prof_key]
    return pages


def load_pages(
    workspace: Path,
    *,
    page_ids: Optional[Sequence[str]] = None,
    topics: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    path = _pages_path(workspace)
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    pages = raw.get("pages") if isinstance(raw, dict) else raw
    if not isinstance(pages, list):
        return []

    id_filter = {p.strip().lower() for p in (page_ids or []) if str(p).strip()}
    topic_filter = {t.strip() for t in (topics or []) if str(t).strip()}
    out = []
    for p in pages:
        if not isinstance(p, dict):
            continue
        if id_filter and str(p.get("page_id", "")).lower() not in id_filter:
            continue
        if topic_filter and str(p.get("topic", "")) not in topic_filter:
            continue
        out.append(p)
    return out


def save_pages(workspace: Path, pages: List[Dict[str, Any]]) -> Path:
    _assign_missing_cdp_ports(pages)
    return atomic_write_json(_pages_path(workspace), {"pages": pages})


def _ensure_page_template(
    workspace: Path,
    page: Dict[str, Any],
    cfg: Dict[str, Any],
    template_overrides: Optional[Dict[str, Any]] = None,
) -> Path:
    tpath = _resolve_template_path(workspace, page)
    if tpath.exists() and not template_overrides:
        return tpath
    base = load_page_template(workspace, page["page_id"]) if tpath.exists() else load_base_template(page["base_template"])
    base["name"] = page["page_id"]
    base["base_template"] = page["base_template"]
    base["target_channel"] = f"{page['page_id']} ({page['name']})"
    if cfg.get("default_voice_id") and not base.get("voice", {}).get("voice_id"):
        base.setdefault("voice", {})["voice_id"] = cfg["default_voice_id"]
    if template_overrides:
        base = deep_merge(base, template_overrides)
    errs = validate_template(base)
    if errs:
        raise ValueError(f"Invalid template for {page['page_id']!r}: {'; '.join(errs)}")
    return atomic_write_json(tpath, base)


def upsert_page(
    workspace: Path,
    page_dict: Dict[str, Any],
    *,
    template_overrides: Optional[Dict[str, Any]] = None,
    default_topic: str = "default",
) -> Dict[str, Any]:
    """Create or update a page in pages.json and ensure its brand template.json exists."""
    ws = Path(workspace)
    cfg = load_workspace_config(ws)
    norm = _normalize_page_record(page_dict, ws, cfg, default_topic=default_topic)

    pages = load_pages(ws)
    idx = next((i for i, p in enumerate(pages) if p["page_id"] == norm["page_id"]), None)
    if idx is None:
        pages.append(norm)
    else:
        existing = pages[idx]
        for k, v in norm.items():
            if v not in (None, "", []):
                existing[k] = v
        norm = existing

    save_pages(ws, pages)
    page_research_dir(ws, norm["page_id"]).mkdir(parents=True, exist_ok=True)
    page_videos_dir(ws, norm["page_id"]).mkdir(parents=True, exist_ok=True)
    _ensure_page_template(ws, norm, cfg, template_overrides=template_overrides)
    return norm


def _csv_row_to_entry_and_overrides(row: Dict[str, str]) -> tuple[Dict[str, Any], Dict[str, Any]]:
    overrides: Dict[str, Any] = {}
    if row.get("voice_id"):
        overrides.setdefault("voice", {})["voice_id"] = row["voice_id"].strip()
    if row.get("caption_look"):
        overrides["caption_look"] = row["caption_look"].strip()
    for col, theme_key in (("bg_top", "bgTop"), ("bg_bot", "bgBot"), ("cyan", "cyan"), ("orange", "orange")):
        val = (row.get(col) or "").strip()
        if val:
            overrides.setdefault("theme", {})[theme_key] = val
    if row.get("highlight_bg"):
        overrides.setdefault("caption_box", {})["highlight_bg"] = row["highlight_bg"].strip()
    return dict(row), overrides


def import_pages(workspace: Path, source_path: Path) -> List[Dict[str, Any]]:
    """Bulk-import pages from JSON (pages/channels/topics) or CSV into the factory workspace."""
    ws = Path(workspace)
    src = Path(source_path)
    if not src.exists():
        raise FileNotFoundError(f"Import source not found: {src}")

    cfg = load_workspace_config(ws)
    existing_pages = load_pages(ws)
    by_id: Dict[str, Dict[str, Any]] = {p["page_id"]: p for p in existing_pages}
    imported: List[Dict[str, Any]] = []

    entries: List[tuple[Dict[str, Any], Dict[str, Any], str]] = []
    if src.suffix.lower() == ".csv":
        with src.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                entry, overrides = _csv_row_to_entry_and_overrides(row)
                entries.append((entry, overrides, "default"))
    else:
        data = json.loads(src.read_text(encoding="utf-8"))
        if isinstance(data, list):
            for entry in data:
                if isinstance(entry, dict):
                    entries.append((entry, entry.get("template_overrides") or {}, "default"))
        elif isinstance(data, dict):
            if isinstance(data.get("pages"), list):
                for entry in data["pages"]:
                    if isinstance(entry, dict):
                        entries.append((entry, entry.get("template_overrides") or {}, "default"))
            elif isinstance(data.get("channels"), list):
                for entry in data["channels"]:
                    if isinstance(entry, dict):
                        entries.append((entry, entry.get("template_overrides") or {}, "default"))
            elif isinstance(data.get("topics"), dict):
                for topic_name, items in data["topics"].items():
                    if not isinstance(items, list):
                        continue
                    for entry in items:
                        if isinstance(entry, dict):
                            entries.append((entry, entry.get("template_overrides") or {}, str(topic_name)))
            else:
                raise ValueError("JSON import must be a list or contain 'pages', 'channels', or 'topics'.")
        else:
            raise ValueError("Unsupported import JSON structure.")

    for raw_entry, overrides, default_topic in entries:
        norm = _normalize_page_record(raw_entry, ws, cfg, default_topic=default_topic)
        if norm["page_id"] in by_id:
            cur = by_id[norm["page_id"]]
            for k, v in norm.items():
                if v not in (None, "", []):
                    cur[k] = v
            norm = cur
        else:
            by_id[norm["page_id"]] = norm
        page_research_dir(ws, norm["page_id"]).mkdir(parents=True, exist_ok=True)
        page_videos_dir(ws, norm["page_id"]).mkdir(parents=True, exist_ok=True)
        _ensure_page_template(ws, norm, cfg, template_overrides=overrides or None)
        imported.append(norm)

    save_pages(ws, list(by_id.values()))
    return imported


def pages_to_channel_specs(pages: Iterable[Dict[str, Any]]) -> List[Any]:
    """Convert factory page dicts into inflow_research ChannelSpec objects."""
    ensure_tools_on_path()
    from loop.viral_analyzer.research.inflow.config import ChannelSpec

    specs = []
    for p in pages:
        specs.append(
            ChannelSpec(
                channel_id=p["page_id"],
                topic=p.get("topic") or "default",
                platform=p.get("platform") or "facebook",
                handle=p.get("handle") or p["page_id"],
                profile_dir=p.get("profile_dir"),
                cdp_url=p.get("cdp_url"),
                cdp_port=p.get("cdp_port"),
                proxy_server=p.get("proxy_server"),
                feed_url=p.get("feed_url"),
                follow_pages=tuple(p.get("follow_pages") or ()),
            )
        )
    return specs


def resolve_page_gdrive_folder(workspace: Path, page_id: str, folder_id: str) -> None:
    """Persist an auto-created gdrive_folder_id back onto pages.json."""
    ws = Path(workspace)
    pages = load_pages(ws)
    for p in pages:
        if p["page_id"] == page_id:
            p["gdrive_folder_id"] = folder_id
            break
    save_pages(ws, pages)
