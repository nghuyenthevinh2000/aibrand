"""Qwen HappyWan (DashScope) asynchronous video generation backend."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from tools.video_engine import load_env

DEFAULT_WAN_MODEL = "happywan"
DEFAULT_WAN_BASE_URL = "https://ap-southeast-1.maas.qwencloudapi.com/api/v1"
DEFAULT_POLL_INTERVAL = 15.0
DEFAULT_POLL_TIMEOUT = 900.0
_ALLOWED_RESOLUTIONS = {"480P"}
_SAFETY_MARKERS = ("data_inspection_failed", "inappropriate", "safety", "harmful")


def resolve_wan_model(model: str | None = None) -> str:
    """Resolve the Qwen/HappyWan model name, honoring QWEN_VIDEO_MODEL."""
    load_env()
    m = (model or "").strip()
    if not m or m.lower() in {"wan", "qwen"}:
        return (os.environ.get("QWEN_VIDEO_MODEL") or DEFAULT_WAN_MODEL).strip()
    return m


def resolve_wan_base_url() -> str:
    """Resolve the Qwen video API base URL, deriving Token Plan host when configured."""
    load_env()
    explicit = (os.environ.get("QWEN_VIDEO_ENDPOINT") or "").strip().rstrip("/")
    if explicit:
        return explicit
    compat = (os.environ.get("QWEN_OPENAI_COMPATIBLE_ENDPOINT") or "").strip()
    if compat:
        parts = urllib.parse.urlsplit(compat)
        if parts.scheme and parts.netloc:
            return f"{parts.scheme}://{parts.netloc}/api/v1"
    return DEFAULT_WAN_BASE_URL


def resolve_wan_resolution(val: str | int | None = None) -> str:
    """Normalize resolution to HappyWan's 480P format."""
    s = str(val or "480P").strip().upper()
    if s == "480":
        s = "480P"
    if s not in _ALLOWED_RESOLUTIONS:
        raise ValueError(
            f"Unsupported HappyWan resolution '{val}'. Allowed: 480P."
        )
    return s


def _parse_duration(val: str | int | None) -> int:
    if val is None or str(val).strip() == "":
        return -1
    s = str(val).strip().lower().removesuffix("s")
    dur = int(s)
    if dur != -1 and not (2 <= dur <= 45):
        raise ValueError(f"Unsupported HappyWan duration '{val}'. Allowed: -1 or 2..45 seconds.")
    return dur


def _encode_media_url(path_or_url: Path | str) -> str:
    raw = str(path_or_url)
    if raw.startswith(("http://", "https://", "oss://", "data:")):
        return raw
    p = Path(path_or_url)
    mime = mimetypes.guess_type(str(p))[0] or "image/jpeg"
    b64 = base64.b64encode(p.read_bytes()).decode("utf-8")
    return f"data:{mime};base64,{b64}"


def _http_json(
    url: str,
    *,
    api_key: str,
    payload: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {api_key}"}
    data: bytes | None = None
    method = "GET"
    if payload is not None:
        method = "POST"
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HappyWan API HTTP {exc.code} at {url}: {body}") from exc


def _submit_and_poll(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    poll_interval: float,
    poll_timeout: float,
) -> str:
    create_url = f"{base_url}/services/aigc/video-generation/video-synthesis"
    created = _http_json(
        create_url,
        api_key=api_key,
        payload=payload,
        extra_headers={"X-DashScope-Async": "enable"},
    )
    output = created.get("output") or {}
    task_id = output.get("task_id")
    if not task_id:
        raise RuntimeError(f"HappyWan create task returned no task_id: {created}")

    task_url = f"{base_url}/tasks/{task_id}"
    deadline = time.monotonic() + poll_timeout
    while True:
        res = _http_json(task_url, api_key=api_key)
        task_out = res.get("output") or {}
        status = task_out.get("task_status")
        if status == "SUCCEEDED":
            video_url = task_out.get("video_url")
            if not video_url:
                raise RuntimeError(f"HappyWan task {task_id} succeeded without video_url: {res}")
            return video_url
        if status in {"PENDING", "RUNNING"}:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"HappyWan task {task_id} timed out after {poll_timeout}s")
            time.sleep(poll_interval)
            continue
        code = task_out.get("code") or res.get("code") or ""
        msg = task_out.get("message") or res.get("message") or res
        raise RuntimeError(f"HappyWan task {task_id} failed ({status}, {code}): {msg}")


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
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    poll_timeout: float = DEFAULT_POLL_TIMEOUT,
) -> Path:
    """Generate a single scene clip using Qwen HappyWan and save to out_video."""
    load_env()
    api_key = (os.environ.get("QWEN_API_KEY") or os.environ.get("DASHSCOPE_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("Missing QWEN_API_KEY or DASHSCOPE_API_KEY for HappyWan video generation.")

    base_url = resolve_wan_base_url()
    resolved_model = resolve_wan_model(model)
    resolved_res = resolve_wan_resolution(resolution)
    dur_sec = _parse_duration(duration)
    cfg = cfg or {}
    scene = scene or {}

    if first_frame is not None:
        media = [{"type": "first_frame", "url": _encode_media_url(first_frame)}]
        default_task_type = "auto"
    elif ref_images:
        media = [{"type": "reference_image", "url": _encode_media_url(p)} for p in ref_images]
        default_task_type = "reference"
    else:
        media = []
        default_task_type = "auto"

    task_type = scene.get("reference_task_type") or cfg.get("reference_task_type") or default_task_type
    audio_flag = scene.get("audio") if "audio" in scene else cfg.get("audio", True)
    watermark_flag = scene.get("watermark") if "watermark" in scene else cfg.get("watermark", False)

    def _build_payload(active_prompt: str) -> dict[str, Any]:
        inp: dict[str, Any] = {"prompt": active_prompt[:25000]}
        if media:
            inp["media"] = media
        return {
            "model": resolved_model,
            "input": inp,
            "parameters": {
                "reference_task_type": task_type,
                "resolution": resolved_res,
                "ratio": aspect_ratio or "adaptive",
                "duration": dur_sec,
                "audio": bool(audio_flag),
                "watermark": bool(watermark_flag),
            },
        }

    try:
        video_url = _submit_and_poll(
            base_url=base_url,
            api_key=api_key,
            payload=_build_payload(prompt),
            poll_interval=poll_interval,
            poll_timeout=poll_timeout,
        )
    except Exception as exc:
        err_text = str(exc).lower()
        if fallback_prompt and any(m in err_text for m in _SAFETY_MARKERS):
            print("  [HappyWan] Moderation/safety filter triggered; retrying with fallback prompt...")
            video_url = _submit_and_poll(
                base_url=base_url,
                api_key=api_key,
                payload=_build_payload(fallback_prompt),
                poll_interval=poll_interval,
                poll_timeout=poll_timeout,
            )
        else:
            raise

    with urllib.request.urlopen(video_url, timeout=120.0) as resp:
        out_video.write_bytes(resp.read())
    return out_video


__all__ = [
    "DEFAULT_POLL_INTERVAL",
    "DEFAULT_POLL_TIMEOUT",
    "DEFAULT_WAN_BASE_URL",
    "DEFAULT_WAN_MODEL",
    "generate_scene_video",
    "resolve_wan_base_url",
    "resolve_wan_model",
    "resolve_wan_resolution",
]
