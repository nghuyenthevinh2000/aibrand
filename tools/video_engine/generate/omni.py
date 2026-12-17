"""Google Omni (gemini-omni-1.2-flash) video generation backend."""

from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Any

from tools.video_engine import load_env

DEFAULT_OMNI_MODEL = "gemini-omni-1.2-flash"
DEFAULT_VIDEO_MODEL = DEFAULT_OMNI_MODEL
_ALLOWED_RESOLUTIONS = {"360p"}


def resolve_omni_resolution(val: str | int | None = None) -> str:
    """Normalize resolution to Omni's 360p format."""
    s = str(val or "360p").strip().lower()
    if s == "360":
        s = "360p"
    if s not in _ALLOWED_RESOLUTIONS:
        raise ValueError(f"Unsupported quality/resolution '{val}'. Allowed: 360p.")
    return s


def _build_omni_client(cfg: dict[str, Any]):
    from google import genai

    load_env()
    has_adc = bool(
        os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
        or (Path.home() / ".config" / "gcloud" / "application_default_credentials.json").exists()
    )
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not has_adc and api_key:
        return genai.Client(enterprise=False, api_key=api_key)
    gcp_project = cfg.get("gcp_project") or os.environ.get("GOOGLE_CLOUD_PROJECT")
    gcp_location = cfg.get("gcp_location", "global")
    return genai.Client(enterprise=True, project=gcp_project, location=gcp_location)


def generate_scene_video(
    *,
    prompt: str,
    out_video: Path,
    model: str,
    aspect_ratio: str,
    duration: str | int,
    resolution: str,
    ref_images: list[Path] | None = None,
    first_frame: Path | None = None,
    fallback_prompt: str | None = None,
    cfg: dict[str, Any] | None = None,
    scene: dict[str, Any] | None = None,
) -> Path:
    """Generate a single scene clip using Google Omni and save to out_video."""
    cfg = cfg or {}
    client = _build_omni_client(cfg)
    resolved_model = DEFAULT_OMNI_MODEL if (model or "").strip().lower() in {"", "omni"} else model.strip()
    resolved_res = resolve_omni_resolution(resolution)

    if first_frame is not None:
        frame_b64 = base64.b64encode(first_frame.read_bytes()).decode("utf-8")
        inputs: list[dict[str, Any]] = [
            {"type": "image", "data": frame_b64, "mime_type": "image/jpeg"},
            {"type": "text", "text": prompt},
        ]
        gen_cfg: dict[str, Any] | None = {"video_config": {"task": "image_to_video"}}
    else:
        inputs = [
            {
                "type": "image",
                "data": base64.b64encode(p.read_bytes()).decode("utf-8"),
                "mime_type": "image/png" if p.suffix.lower() == ".png" else "image/jpeg",
            }
            for p in (ref_images or [])
        ]
        inputs.append({"type": "text", "text": prompt})
        gen_cfg = None

    kwargs: dict[str, Any] = {
        "model": resolved_model,
        "input": inputs,
        "response_format": {
            "type": "video",
            "aspect_ratio": aspect_ratio,
            "duration": duration,
            "resolution": resolved_res,
        },
        "store": True,
    }
    if gen_cfg:
        kwargs["generation_config"] = gen_cfg

    try:
        interaction = client.interactions.create(**kwargs)
    except Exception as e:
        if fallback_prompt and ("safety" in str(e).lower() or "harmful" in str(e).lower()):
            print("  [Omni] Safety filter triggered; retrying with neutral visual dialogue...")
            inputs[-1] = {"type": "text", "text": fallback_prompt}
            interaction = client.interactions.create(**kwargs)
        else:
            raise

    out_vid = getattr(interaction, "output_video", None)
    video_b64 = getattr(out_vid, "data", None) or (out_vid.get("data") if isinstance(out_vid, dict) else None)
    if not video_b64:
        video_b64 = next(
            (
                getattr(item, "data", None)
                for item in (getattr(interaction, "outputs", None) or [])
                if getattr(item, "type", None) == "video"
            ),
            None,
        )
    if not video_b64:
        raise RuntimeError(f"Omni returned no video data: {interaction}")
    out_video.write_bytes(base64.b64decode(video_b64))
    return out_video


__all__ = [
    "DEFAULT_OMNI_MODEL",
    "DEFAULT_VIDEO_MODEL",
    "generate_scene_video",
    "resolve_omni_resolution",
]
