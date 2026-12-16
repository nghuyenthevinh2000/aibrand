"""Consistent video brand configuration loader, validator, and enforcer."""

from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path
from typing import Any

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")
DEFAULT_NEGATIVE_CONSTRAINTS = "no watermarks, no logos, no text overlays, no usernames"

_EDIT_TOP_KEYS = (
    "width",
    "height",
    "fps",
    "loudnorm",
    "theme",
    "caption_box",
    "caption_look",
    "audio_mix",
    "voice",
    "step_anchor_style",
    "hook_card_style",
    "cta_style",
    "punch_zoom_scale",
    "punch_zoom_duration",
    "step_sfx",
    "cta_sfx",
    "base_template",
)


def load_brand_config(path: str | Path) -> dict[str, Any]:
    """Load and normalize a brand config, template.json, or brand.json."""
    p = Path(path)
    raw = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Brand config must be a JSON object: {p}")
    brand = copy.deepcopy(raw)
    if "theme" not in brand and isinstance(brand.get("design_system"), dict):
        colors = brand["design_system"].get("colors")
        if isinstance(colors, dict):
            brand["theme"] = copy.deepcopy(colors)
    brand.setdefault("enforce_strict", True)
    return brand


def _collect_hex_errors(obj: Any, prefix: str, errors: list[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str) and v.startswith("#") and not HEX_COLOR_RE.match(v):
                errors.append(f"Invalid hex color at {prefix}.{k}: {v!r}")
            elif isinstance(v, (dict, list)):
                _collect_hex_errors(v, f"{prefix}.{k}", errors)


def validate_brand_config(brand: dict[str, Any]) -> list[str]:
    """Validate brand configuration and return a list of human-readable errors."""
    errors: list[str] = []
    if not isinstance(brand, dict):
        return ["Brand config must be a JSON object"]

    for dim in ("width", "height", "fps"):
        if dim in brand and brand[dim] is not None:
            val = brand[dim]
            if not isinstance(val, (int, float)) or isinstance(val, bool) or val <= 0:
                errors.append(f"{dim} must be a positive number, got {val!r}")

    if isinstance(brand.get("theme"), dict):
        _collect_hex_errors(brand["theme"], "theme", errors)

    voice = brand.get("voice")
    if isinstance(voice, dict):
        provider = voice.get("provider", "elevenlabs")
        model_id = voice.get("model_id")
        if provider == "elevenlabs" and model_id and model_id != "eleven_v3":
            errors.append(
                f"Mandatory voiceover policy requires eleven_v3 for elevenlabs, got {model_id!r}"
            )
    elif voice is not None:
        errors.append("voice must be an object")

    return errors


def require_valid_brand(brand: dict[str, Any]) -> dict[str, Any]:
    """Validate brand config and raise ValueError on any violation."""
    errors = validate_brand_config(brand)
    if errors:
        raise ValueError("Invalid brand config: " + "; ".join(errors))
    return brand


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def enforce_edit_config(edit_cfg: dict[str, Any], brand: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of edit_cfg with brand styling, dimensions, and voice/audio rules applied."""
    require_valid_brand(brand)
    strict = bool(brand.get("enforce_strict", True))
    merged = copy.deepcopy(edit_cfg)

    for key in _EDIT_TOP_KEYS:
        if key not in brand or brand[key] is None:
            continue
        bval = brand[key]
        if strict or key not in merged or merged[key] is None:
            if isinstance(bval, dict) and isinstance(merged.get(key), dict):
                merged[key] = (
                    _deep_merge(merged[key], bval) if strict else _deep_merge(bval, merged[key])
                )
            else:
                merged[key] = copy.deepcopy(bval)

    # Mirror brand voice/audio_mix into effect_editor convenience keys if absent
    if isinstance(merged.get("voice"), dict) and merged["voice"].get("voice_id"):
        merged.setdefault("voice_id", merged["voice"]["voice_id"])
    if isinstance(merged.get("audio_mix"), dict):
        lufs = merged["audio_mix"].get("loudnorm_lufs")
        if lufs is not None and (strict or "loudnorm_lufs" not in merged):
            merged["loudnorm_lufs"] = lufs

    return merged


def _aspect_ratio_from_dims(width: Any, height: Any) -> str | None:
    if not (isinstance(width, (int, float)) and isinstance(height, (int, float))):
        return None
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        return None
    g = math.gcd(w, h)
    rw, rh = w // g, h // g
    if (rw, rh) in {(9, 16), (16, 9), (1, 1), (4, 5), (3, 4), (4, 3)}:
        return f"{rw}:{rh}"
    return "9:16" if h > w else "16:9"


def enforce_generation_config(gen_cfg: dict[str, Any], brand: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of gen_cfg with brand model, aspect ratio, voice, and prompt rules applied."""
    require_valid_brand(brand)
    strict = bool(brand.get("enforce_strict", True))
    merged = copy.deepcopy(gen_cfg)

    # Video generation model (defaults to gemini-omni-1.2-flash)
    brand_model = brand.get("video_model") or "gemini-omni-1.2-flash"
    if strict or not merged.get("video_model"):
        merged["video_model"] = brand_model

    # Aspect ratio from explicit brand.aspect_ratio or brand width/height
    brand_ar = brand.get("aspect_ratio") or _aspect_ratio_from_dims(
        brand.get("width"), brand.get("height")
    )
    if brand_ar and (strict or not merged.get("aspect_ratio")):
        merged["aspect_ratio"] = brand_ar

    # Voice ID
    voice = brand.get("voice") if isinstance(brand.get("voice"), dict) else {}
    brand_voice_id = brand.get("voice_id") or voice.get("voice_id")
    if brand_voice_id and (strict or not merged.get("voice_id")):
        merged["voice_id"] = brand_voice_id
    if isinstance(voice, dict) and voice:
        merged["voice_settings"] = (
            _deep_merge(merged.get("voice_settings", {}), voice)
            if strict
            else _deep_merge(voice, merged.get("voice_settings", {}))
        )

    # Visual / lighting / style consistency
    for prompt_key in ("style_prompt", "lighting_prompt", "camera", "environment"):
        if brand.get(prompt_key) and (strict or not merged.get(prompt_key)):
            merged[prompt_key] = brand[prompt_key]

    # Mandatory negative constraints to prevent hallucinated handles/watermarks
    neg = str(merged.get("negative_constraints") or "").strip()
    brand_neg = str(brand.get("negative_constraints") or DEFAULT_NEGATIVE_CONSTRAINTS).strip()
    if brand_neg and brand_neg not in neg:
        merged["negative_constraints"] = f"{neg}, {brand_neg}".strip(", ")

    return merged


__all__ = [
    "DEFAULT_NEGATIVE_CONSTRAINTS",
    "HEX_COLOR_RE",
    "enforce_edit_config",
    "enforce_generation_config",
    "load_brand_config",
    "require_valid_brand",
    "validate_brand_config",
]
