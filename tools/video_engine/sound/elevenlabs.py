"""ElevenLabs eleven_v3 TTS, instant voice cloning, music, and SFX generation."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import sys
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Sequence

from tools.video_engine import REPO_ROOT, load_env

try:
    from elevenlabs import VoiceSettings
    from elevenlabs.client import ElevenLabs
except ModuleNotFoundError:
    VoiceSettings = None  # ponytail: allow stdlib endpoints without SDK
    ElevenLabs = None


def _require_api_key() -> str:
    load_env()
    api_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("Missing ELEVENLABS_API_KEY in environment or .env")
    return api_key


def synthesize_eleven_v3(
    voice_id: str,
    clauses: Sequence[str],
    work_dir: str | Path,
    cfg: dict[str, Any] | None = None,
) -> tuple[Path, Path]:
    """Synthesize ElevenLabs eleven_v3 TTS + character timestamps."""
    cfg = cfg or {}
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    raw_mp3 = work_dir / "tts_v3_raw.mp3"
    align_json = work_dir / "tts_v3_alignment.json"
    full_text = " ".join(clauses).strip()

    if raw_mp3.exists() and align_json.exists():
        cached_str = "".join(
            json.loads(align_json.read_text(encoding="utf-8")).get("characters", [])
        )
        if cached_str.strip() == full_text:
            print(f"  [Voice] Reusing cached eleven_v3 track: {raw_mp3.name}")
            return raw_mp3, align_json

    api_key = _require_api_key()
    vs = cfg.get("voice_settings", {})
    tts_model = cfg.get("tts_model", "eleven_v3")
    if tts_model != "eleven_v3":
        raise ValueError(f"Mandatory voiceover policy requires eleven_v3, got {tts_model!r}")
    out_fmt = cfg.get("tts_output_format", "mp3_44100_128")

    print(
        f"  [Voice] Synthesizing single-pass {tts_model} TTS for {len(clauses)} clauses (Voice ID: {voice_id})..."
    )
    if ElevenLabs is not None and VoiceSettings is not None:
        client = ElevenLabs(api_key=api_key)
        res = client.text_to_speech.convert_with_timestamps(
            voice_id=voice_id,
            text=full_text,
            model_id=tts_model,
            output_format=out_fmt,
            voice_settings=VoiceSettings(
                stability=float(vs.get("stability", 0.5)),
                similarity_boost=float(vs.get("similarity_boost", 0.85)),
                style=float(vs.get("style", 0.0)),
                use_speaker_boost=bool(vs.get("use_speaker_boost", True)),
            ),
        )
        raw_mp3.write_bytes(base64.b64decode(res.audio_base_64))
        align = res.alignment or res.normalized_alignment
        assert align is not None, "ElevenLabs returned no character alignment data"
        alignment_payload = {
            "characters": list(align.characters),
            "characterStartTimesSeconds": list(align.character_start_times_seconds),
            "characterEndTimesSeconds": list(align.character_end_times_seconds),
        }
    else:
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/with-timestamps?output_format={out_fmt}"
        payload = {
            "text": full_text,
            "model_id": tts_model,
            "voice_settings": {
                "stability": float(vs.get("stability", 0.5)),
                "similarity_boost": float(vs.get("similarity_boost", 0.85)),
                "style": float(vs.get("style", 0.0)),
                "use_speaker_boost": bool(vs.get("use_speaker_boost", True)),
            },
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"xi-api-key": api_key, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        audio_b64 = res.get("audio_base_64") or res.get("audio_base64")
        if not audio_b64:
            raise RuntimeError("ElevenLabs returned no audio data")
        raw_mp3.write_bytes(base64.b64decode(audio_b64))
        alignment_payload = res.get("alignment") or res.get("normalized_alignment")
        assert alignment_payload is not None, "ElevenLabs returned no character alignment data"

    align_json.write_text(
        json.dumps(alignment_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return raw_mp3, align_json


def _build_multipart_form(
    fields: dict[str, str], files: Sequence[tuple[str, Path]]
) -> tuple[bytes, str]:
    boundary = f"----VideoEngineBoundary{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for key, value in fields.items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode(
                "utf-8"
            )
        )
    for field_name, path in files:
        mime = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        header = (
            f"--{boundary}\r\n"
            f"Content-Disposition: form-data; name=\"{field_name}\"; filename=\"{path.name}\"\r\n"
            f"Content-Type: {mime}\r\n\r\n"
        ).encode("utf-8")
        chunks.append(header + path.read_bytes() + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def clone_voice(
    name: str,
    sample_paths: Sequence[str | Path],
    description: str = "",
    remove_background_noise: bool = True,
    meta_out: str | Path | None = None,
) -> dict[str, Any]:
    """Create an ElevenLabs instant voice clone from audio sample files."""
    paths = [Path(p) for p in sample_paths]
    if not paths:
        raise ValueError("Provide at least one audio sample path")
    for p in paths:
        if not p.is_file():
            raise FileNotFoundError(f"Audio sample not found: {p}")

    api_key = _require_api_key()
    fields = {
        "name": name,
        "description": description or f"Cloned voice for {name}",
        "remove_background_noise": "true" if remove_background_noise else "false",
    }
    body, content_type = _build_multipart_form(fields, [("files", p) for p in paths])
    req = urllib.request.Request(
        "https://api.elevenlabs.io/v1/voices/add",
        data=body,
        headers={"xi-api-key": api_key, "Content-Type": content_type},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        result = json.loads(resp.read().decode("utf-8"))

    meta = {
        "name": name,
        "voice_id": result.get("voice_id"),
        "requires_verification": result.get("requires_verification", False),
        "samples": [str(p) for p in paths],
    }
    if meta_out:
        out_path = Path(meta_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def synthesize_music(
    prompt: str,
    work_dir: str | Path,
    duration_ms: int = 21000,
    instrumental: bool = True,
    model_id: str | None = None,
    filename: str = "bgm_music.mp3",
) -> Path:
    """Generate instrumental or vocal background music via ElevenLabs /v1/music."""
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    out_mp3 = work_dir / filename
    api_key = _require_api_key()

    body: dict[str, Any] = {
        "prompt": prompt,
        "music_length_ms": int(duration_ms),
        "force_instrumental": bool(instrumental),
    }
    if model_id:
        body["model_id"] = model_id

    print(f"  [Music] Generating {duration_ms}ms track (instrumental={instrumental})...")
    req = urllib.request.Request(
        "https://api.elevenlabs.io/v1/music?output_format=mp3_44100_128",
        data=json.dumps(body).encode("utf-8"),
        headers={"xi-api-key": api_key, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        out_mp3.write_bytes(resp.read())
    assert out_mp3.stat().st_size > 0, f"Empty music output: {out_mp3}"
    return out_mp3


def synthesize_sfx(
    prompt: str,
    work_dir: str | Path,
    duration_seconds: float | None = None,
    prompt_influence: float = 0.3,
    filename: str = "sfx.mp3",
) -> Path:
    """Generate a sound effect via ElevenLabs /v1/sound-generation."""
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    out_mp3 = work_dir / filename
    api_key = _require_api_key()

    body: dict[str, Any] = {
        "text": prompt,
        "prompt_influence": float(prompt_influence),
    }
    if duration_seconds is not None:
        body["duration_seconds"] = float(duration_seconds)

    req = urllib.request.Request(
        "https://api.elevenlabs.io/v1/sound-generation?output_format=mp3_44100_128",
        data=json.dumps(body).encode("utf-8"),
        headers={"xi-api-key": api_key, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        out_mp3.write_bytes(resp.read())
    assert out_mp3.stat().st_size > 0, f"Empty SFX output: {out_mp3}"
    return out_mp3


def run_self_check() -> None:
    load_env()
    assert callable(synthesize_music) and callable(synthesize_sfx) and callable(clone_voice)
    if ElevenLabs is not None and VoiceSettings is not None:
        client = ElevenLabs(api_key=os.environ.get("ELEVENLABS_API_KEY", "test_key"))
        assert hasattr(client.text_to_speech, "convert_with_timestamps")
        settings = VoiceSettings(
            stability=0.5, similarity_boost=0.85, style=0.0, use_speaker_boost=True
        )
        assert settings.stability == 0.5 and settings.similarity_boost == 0.85
    print("sound/elevenlabs.py self_check passed.")
