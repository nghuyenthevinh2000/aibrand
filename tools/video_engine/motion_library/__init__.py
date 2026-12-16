"""Motion & template library registry supporting JSON templates, Opus Motion catalog, and custom dirs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Sequence

from tools.video_engine.brand import enforce_edit_config, load_brand_config

MODULE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = MODULE_DIR / "templates"
OPUS_DIR = MODULE_DIR / "opus-motion-library"


def _iter_template_files(extra_dirs: Sequence[str | Path] | None = None) -> list[tuple[str, Path]]:
    dirs: list[tuple[str, Path]] = [("builtin", TEMPLATES_DIR)]
    for d in extra_dirs or ():
        p = Path(d)
        if p.is_dir():
            dirs.append((p.name, p))
    files: list[tuple[str, Path]] = []
    for source, d in dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.json")):
            files.append((source, p))
    return files


def list_templates(
    extra_dirs: Sequence[str | Path] | None = None,
    include_opus: bool = True,
) -> list[dict[str, Any]]:
    """List available JSON templates and (optionally) Opus Motion Library entries."""
    items: list[dict[str, Any]] = []
    for source, p in _iter_template_files(extra_dirs):
        name = p.name.removesuffix(".template.json").removesuffix(".json")
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        items.append({
            "name": data.get("name") or name,
            "source": source,
            "path": str(p),
            "summary": f"{data.get('width', '?')}x{data.get('height', '?')} @{data.get('fps', '?')}fps",
        })

    catalog_path = OPUS_DIR / "catalog.json"
    if include_opus and catalog_path.is_file():
        try:
            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        except Exception:
            catalog = []
        if isinstance(catalog, list):
            for entry in catalog:
                if not isinstance(entry, dict) or not entry.get("id"):
                    continue
                items.append({
                    "name": entry["id"],
                    "source": "opus-motion-library",
                    "path": str(OPUS_DIR / entry.get("file", "")),
                    "summary": f"[{entry.get('category', 'motion')}] {entry.get('title', '')}",
                })
    return items


def resolve_template_path(
    name_or_path: str | Path,
    extra_dirs: Sequence[str | Path] | None = None,
) -> Path:
    """Resolve a template name or JSON file path."""
    p = Path(name_or_path)
    if p.is_file():
        return p.resolve()
    key = str(name_or_path).strip().removesuffix(".template.json").removesuffix(".json")
    for _, cand in _iter_template_files(extra_dirs):
        stem = cand.name.removesuffix(".template.json").removesuffix(".json")
        if stem == key or cand.stem == key:
            return cand.resolve()
    raise FileNotFoundError(f"Template not found: {name_or_path!r}")


def load_template(
    name_or_path: str | Path,
    brand: dict[str, Any] | str | Path | None = None,
    extra_dirs: Sequence[str | Path] | None = None,
) -> dict[str, Any]:
    """Load a template by name or path, optionally applying brand enforcement."""
    try:
        path = resolve_template_path(name_or_path, extra_dirs=extra_dirs)
        tmpl = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        catalog_path = OPUS_DIR / "catalog.json"
        if catalog_path.is_file():
            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
            match = next((e for e in catalog if isinstance(e, dict) and e.get("id") == str(name_or_path)), None)
            if match is not None:
                tmpl = match
            else:
                raise
        else:
            raise

    if brand is not None:
        brand_cfg = load_brand_config(brand) if isinstance(brand, (str, Path)) else brand
        tmpl = enforce_edit_config(tmpl, brand_cfg)
    return tmpl


__all__ = [
    "MODULE_DIR",
    "OPUS_DIR",
    "TEMPLATES_DIR",
    "list_templates",
    "load_template",
    "resolve_template_path",
]
