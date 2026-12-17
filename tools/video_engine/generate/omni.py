"""Google Omni (gemini-omni-1.2-flash) multi-scene AI video generation with brand enforcement."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from tools.video_engine import REPO_ROOT, load_env
from tools.video_engine.brand import (
    DEFAULT_NEGATIVE_CONSTRAINTS,
    enforce_generation_config,
    load_brand_config,
)
from tools.video_engine.edit.match_lighting import DEFAULT_MODEL, compute_ml_scene_luts
from tools.video_engine.edit.normalize import normalize_video
from tools.video_engine.edit.track_lip_movement import compute_ml_lip_synced_bounds
from tools.video_engine.sound.elevenlabs import synthesize_eleven_v3

DEFAULT_VIDEO_MODEL = "gemini-omni-1.2-flash"
PROJECT_DIR = REPO_ROOT
SEAM_OVERLAP_SEC = 1.0 / 24.0

FIRST_SCENE_REF_SPECS = (
    ("face_image", "character face (identity only)"),
    ("clothes_image", "character clothing/outfit"),
    ("background_image", "empty location/background (keep scene layout and anchors)"),
    ("product_image", "product prop"),
    ("storyboard_frame", "approved storyboard frame (copy composition and subject scale in frame)"),
)


def resolve_config_path(path_or_persona: str | Path) -> Path:
    p = Path(path_or_persona)
    for cand in (p, p / "config.json", PROJECT_DIR / p, PROJECT_DIR / p / "config.json"):
        if cand.is_file():
            return cand.resolve()
    return p.resolve()


def resolve_path(rel_or_abs: str | Path, base_dir: Path | None = None) -> Path:
    p = Path(rel_or_abs)
    if p.is_absolute() and p.exists():
        return p
    bases = ([base_dir] if base_dir else []) + [PROJECT_DIR]
    for base in bases:
        cand = (base / p).resolve()
        if cand.exists():
            return cand
    return ((base_dir or PROJECT_DIR) / p).resolve()


def load_generation_config(
    config_path: str | Path,
    brand_path: str | Path | None = None,
) -> tuple[dict[str, Any], Path]:
    resolved = resolve_config_path(config_path)
    cfg = json.loads(resolved.read_text(encoding="utf-8"))
    base_dir = resolved.parent
    cfg.setdefault("_base_dir", str(base_dir))
    b_ref = brand_path or cfg.get("brand_config")
    if b_ref:
        brand = load_brand_config(resolve_path(b_ref, base_dir))
        cfg = enforce_generation_config(cfg, brand)
    cfg.setdefault("video_model", DEFAULT_VIDEO_MODEL)
    cfg.setdefault("negative_constraints", DEFAULT_NEGATIVE_CONSTRAINTS)
    return cfg, resolved


def build_prompt(
    cfg: dict[str, Any],
    scene: dict[str, Any],
    is_first_scene: bool,
    safe_fallback: bool = False,
    ref_roles: list[str] | None = None,
) -> str:
    cam = scene.get("camera") or cfg.get("camera", "")
    env = scene.get("environment") or cfg.get("environment", "")
    subj = (
        cfg.get("subject_first_scene", "")
        if is_first_scene
        else "Exact continuation from the starting frame. " + cfg.get("subject_continuation", "")
    )
    if safe_fallback:
        fb = cfg["safe_fallback"]
        actions = "\n".join(fb["actions"])
        dialogue = fb["dialogue"]
    else:
        actions = "\n".join(scene.get("visual_actions") or scene["actions"])
        dialogue = scene.get("visual_dialogue") or " ".join(
            c["text"] if isinstance(c, dict) else c for c in scene["clauses"]
        )
    tmpl = cfg.get("audio_description_template", "{dialogue}")
    audio_desc = (
        scene.get("audio_description")
        or cfg.get("audio_description")
        or tmpl.format(dialogue=dialogue)
    )

    realism_keys = (
        "style_prompt",
        "skin_texture",
        "lighting_prompt",
        "scale",
        "physics",
        "imperfection",
        "camera_look",
    )
    realism_lines = [val for k in realism_keys if (val := scene.get(k) or cfg.get(k))]

    sections: list[str] = []
    if ref_roles:
        sections.append("[REFERENCE MAPPING]\n" + "\n".join(ref_roles))
    sections.extend([
        f"[CAMERA & COMPOSITION]\n{cam}",
        f"[ENVIRONMENT & ATMOSPHERE]\n{env}",
        f"[SUBJECT & CONTINUITY]\n{subj}",
    ])
    if realism_lines:
        sections.append("[REALISM & PHYSICS]\n" + "\n".join(realism_lines))
    sections.extend([
        f"[ACTION & TIMECODE]\n{actions}",
        f"[AUDIO & DIALOGUE]\n{audio_desc}",
    ])
    neg = scene.get("negative_constraints") or cfg.get("negative_constraints")
    if neg:
        sections.append(f"[NEGATIVE CONSTRAINTS]\n{neg}")
    return "\n\n".join(sections)


def resolve_resolution(val: str | int | None = None) -> str:
    s = str(val or "360p").strip().lower().removesuffix("p")
    if s not in ("360", "720"):
        raise ValueError(f"Unsupported quality/resolution '{val}'. Allowed: 360p, 720p.")
    return f"{s}p"


def resolve_scene_refs(
    cfg: dict[str, Any],
    scene: dict[str, Any],
    is_first_scene: bool,
    base_dir: Path,
) -> tuple[list[Path], list[str]]:
    if not is_first_scene:
        return [], ["<IMAGE_REF_0> = exact ending frame of previous scene"]
    ref_paths, ref_roles = [], []
    for key, desc in FIRST_SCENE_REF_SPECS:
        val = scene.get(key) or cfg.get(key)
        if not val:
            continue
        ref_path = resolve_path(val, base_dir)
        ref_roles.append(f"<IMAGE_REF_{len(ref_paths)}> = {desc} ({ref_path.name})")
        ref_paths.append(ref_path)
    return ref_paths, ref_roles


def render_scene(
    cfg: dict[str, Any],
    scene: dict[str, Any],
    idx: int,
    prev_video: Path | None,
    work_dir: Path,
    quality: str | None = None,
) -> Path:
    for candidate in (work_dir / f"scene{idx}_raw.mp4", work_dir / f"scene{idx}_omni11_raw.mp4"):
        if candidate.exists() and candidate.stat().st_size > 0:
            print(f"  [Scene {idx}] Reusing cached raw video: {candidate.name}")
            return candidate
    out_video = work_dir / f"scene{idx}_raw.mp4"
    from google import genai

    load_env()
    has_adc = bool(
        os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
        or (Path.home() / ".config" / "gcloud" / "application_default_credentials.json").exists()
    )
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not has_adc and api_key:
        client = genai.Client(enterprise=False, api_key=api_key)
    else:
        gcp_project = cfg.get("gcp_project") or os.environ.get("GOOGLE_CLOUD_PROJECT")
        gcp_location = cfg.get("gcp_location", "global")
        client = genai.Client(enterprise=True, project=gcp_project, location=gcp_location)
    model = scene.get("video_model") or cfg.get("video_model") or DEFAULT_VIDEO_MODEL
    aspect_ratio = scene.get("aspect_ratio") or cfg.get("aspect_ratio", "9:16")
    scene_duration = scene.get("duration") or cfg.get("scene_duration", "10s")
    resolution = resolve_resolution(
        quality or scene.get("quality") or scene.get("resolution") or cfg.get("quality") or cfg.get("resolution") or "360p"
    )
    base_dir = Path(cfg.get("_base_dir", PROJECT_DIR))
    ref_paths, ref_roles = resolve_scene_refs(cfg, scene, is_first_scene=(idx == 1), base_dir=base_dir)

    if idx == 1:
        inputs: list[dict[str, Any]] = [
            {
                "type": "image",
                "data": base64.b64encode(p.read_bytes()).decode("utf-8"),
                "mime_type": "image/png" if p.suffix.lower() == ".png" else "image/jpeg",
            }
            for p in ref_paths
        ]
        inputs.append({"type": "text", "text": build_prompt(cfg, scene, is_first_scene=True, ref_roles=ref_roles)})
        gen_cfg = None
    else:
        assert prev_video is not None and prev_video.exists(), f"Missing previous scene video for Scene {idx}"
        last_frame_jpg = work_dir / f"scene{idx - 1}_end.jpg"
        subprocess.run(
            ["ffmpeg", "-y", "-sseof", "-0.1", "-i", str(prev_video), "-update", "1", "-q:v", "2", str(last_frame_jpg), "-loglevel", "error"],
            check=True,
        )
        frame_b64 = base64.b64encode(last_frame_jpg.read_bytes()).decode("utf-8")
        inputs = [
            {"type": "image", "data": frame_b64, "mime_type": "image/jpeg"},
            {"type": "text", "text": build_prompt(cfg, scene, is_first_scene=False, ref_roles=ref_roles)},
        ]
        gen_cfg = {"video_config": {"task": "image_to_video"}}

    print(
        f"  [Scene {idx}] Generating {scene_duration} clip on {model} ({resolution}, task={'reference_to_video' if idx == 1 else 'image_to_video'})..."
    )
    kwargs: dict[str, Any] = {
        "model": model,
        "input": inputs,
        "response_format": {
            "type": "video",
            "aspect_ratio": aspect_ratio,
            "duration": scene_duration,
            "resolution": resolution,
        },
        "store": True,
    }
    if gen_cfg:
        kwargs["generation_config"] = gen_cfg

    try:
        interaction = client.interactions.create(**kwargs)
    except Exception as e:
        if "safety" in str(e).lower() or "harmful" in str(e).lower():
            print(f"  [Scene {idx}] Safety filter triggered; retrying with neutral visual dialogue...")
            inputs[-1] = {
                "type": "text",
                "text": build_prompt(cfg, scene, is_first_scene=(idx == 1), safe_fallback=True, ref_roles=ref_roles),
            }
            interaction = client.interactions.create(**kwargs)
        else:
            raise

    out_vid = getattr(interaction, "output_video", None)
    video_b64 = getattr(out_vid, "data", None) or (out_vid.get("data") if isinstance(out_vid, dict) else None)
    if not video_b64:
        video_b64 = next(
            (getattr(item, "data", None) for item in (getattr(interaction, "outputs", None) or []) if getattr(item, "type", None) == "video"),
            None,
        )
    if not video_b64:
        raise RuntimeError(f"Scene {idx} returned no video data: {interaction}")
    out_video.write_bytes(base64.b64decode(video_b64))
    return out_video


def get_video_duration(video_path: Path) -> float:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=duration", "-of", "default=noprint_wrappers=1:nokey=1",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(res.stdout.strip() or 10.0)


def parse_tts_clause_bounds(align_path: Path, clauses: list[str]) -> list[tuple[float, float]]:
    align = json.loads(align_path.read_text(encoding="utf-8"))
    full_str = "".join(align["characters"])
    starts = align["characterStartTimesSeconds"]
    ends = align["characterEndTimesSeconds"]
    bounds: list[tuple[float, float]] = []
    search_from = 0
    for text in clauses:
        idx = full_str.find(text, search_from)
        assert idx != -1, f"Clause not found in alignment JSON: {text}"
        end_idx = idx + len(text) - 1
        bounds.append((starts[idx], ends[end_idx]))
        search_from = end_idx + 1
    return bounds


def resolve_clause_windows(
    scenes: list[dict[str, Any]],
    scene_videos: list[Path],
    align_path: Path,
) -> list[tuple[float, float, float, float]]:
    resolved: list[tuple[float, float, float, float]] = []
    scene_offset = 0.0
    for scene, video_path in zip(scenes, scene_videos):
        raw_clauses = scene["clauses"]
        clause_texts = [c["text"] if isinstance(c, dict) else c for c in raw_clauses]
        assert all(isinstance(c, dict) and "window" in c for c in raw_clauses), (
            "resolve_clause_windows requires explicit 'window' on all clauses."
        )
        src_bounds = parse_tts_clause_bounds(align_path, clause_texts)
        local_windows = [(float(c["window"][0]), float(c["window"][1])) for c in raw_clauses]
        for (s_s, s_e), (loc_s, loc_e) in zip(src_bounds, local_windows):
            resolved.append((round(s_s, 3), round(s_e, 3), round(scene_offset + loc_s, 2), round(scene_offset + loc_e, 2)))
        scene_offset += get_video_duration(video_path) - SEAM_OVERLAP_SEC
    return resolved


def build_seamless_video_filter(scene_videos: list[Path], lighting_cfg: dict | None = None) -> str:
    luts = compute_ml_scene_luts(scene_videos, lighting_cfg=lighting_cfg)
    chains = [f"[{i}:v]fps=24,settb=AVTB,setpts=PTS-STARTPTS{lut}[v{i}]" for i, lut in enumerate(luts)]
    labels = "".join(f"[v{i}]" for i in range(len(scene_videos)))
    return f"{';'.join(chains)};{labels}concat=n={len(scene_videos)}:v=1:a=0[vout]"


def run_pipeline(
    config_path: str | Path,
    quality: str | None = None,
    brand_path: str | Path | None = None,
) -> Path:
    cfg, _ = load_generation_config(config_path, brand_path=brand_path)
    base_dir = Path(cfg["_base_dir"])
    slug = cfg["slug"]
    work_dir = resolve_path(cfg.get("work_dir", f"renders/{slug}"), base_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    scenes = cfg["scenes"]

    scene_videos: list[Path] = []
    prev_video: Path | None = None
    for idx, scene in enumerate(scenes, start=1):
        prev_video = render_scene(cfg, scene, idx, prev_video, work_dir, quality=quality)
        scene_videos.append(prev_video)

    total_dur = sum(get_video_duration(v) for v in scene_videos) - max(0, len(scenes) - 1) * SEAM_OVERLAP_SEC
    all_clause_texts = [(c["text"] if isinstance(c, dict) else c) for s in scenes for c in s["clauses"]]
    raw_mp3, align_json = synthesize_eleven_v3(cfg["voice_id"], all_clause_texts, work_dir, cfg=cfg)

    if any(isinstance(c, dict) and "window" in c for s in scenes for c in s["clauses"]):
        mapped_bounds = resolve_clause_windows(scenes, scene_videos, align_json)
    else:
        assert DEFAULT_MODEL.exists(), f"Missing MediaPipe face landmarker model: {DEFAULT_MODEL}"
        mapped_bounds, _ = compute_ml_lip_synced_bounds(cfg, scene_videos, raw_mp3, align_json, DEFAULT_MODEL)
    (work_dir / "clause_bounds.json").write_text(json.dumps([list(b) for b in mapped_bounds], indent=2), encoding="utf-8")

    am = cfg.get("audio_mix", {})
    rt_s = float(am.get("room_tone_start", 0.02))
    rt_e = float(am.get("room_tone_end", 0.18))
    rt_vol = float(am.get("room_tone_volume", 0.05))
    lufs = float(am.get("target_lufs", -16.0))
    tp = float(am.get("true_peak", -1.5))
    lra = float(am.get("lra", 11.0))

    aligned_wav = work_dir / f"tts_v3_{len(scenes)*10}s_aligned.wav"
    filter_parts, mix_inputs = [], []
    for i, (s_start, s_end, t_start, t_end) in enumerate(mapped_bounds):
        src_dur = s_end - s_start
        tgt_dur = t_end - t_start
        tempo = max(0.5, min(2.0, src_dur / tgt_dur))
        delay_ms = int(round(t_start * 1000))
        fade_out_st = max(0.0, tgt_dur - 0.025)
        filter_parts.append(
            f"[0:a]atrim=start={s_start:.3f}:end={s_end:.3f},asetpts=PTS-STARTPTS,"
            f"atempo={tempo:.4f},afade=t=in:st=0:d=0.020,afade=t=out:st={fade_out_st:.3f}:d=0.025,"
            f"adelay={delay_ms}|{delay_ms}[c{i}]"
        )
        mix_inputs.append(f"[c{i}]")

    filter_parts.append(
        f"[1:a]atrim={rt_s:.2f}:{rt_e:.2f},asetpts=PTS-STARTPTS,aloop=loop=-1:size=8000,atrim=0:{total_dur:.2f},volume={rt_vol:.3f}[amb]"
    )
    mix_inputs.append("[amb]")
    filter_parts.append(
        f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:normalize=0,"
        f"loudnorm=I={lufs}:TP={tp}:LRA={lra},apad=whole_dur={total_dur:.2f},atrim=0:{total_dur:.2f}[aout]"
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-i", str(raw_mp3), "-i", str(scene_videos[0]),
            "-filter_complex", ";".join(filter_parts),
            "-map", "[aout]", "-ar", "44100", "-ac", "2", str(aligned_wav), "-loglevel", "error",
        ],
        check=True,
    )

    raw_muxed = work_dir / f"{slug}_raw_muxed.mp4"
    v_inputs = [arg for v in scene_videos for arg in ("-i", str(v))]
    v_filter = build_seamless_video_filter(scene_videos, cfg.get("lighting"))
    subprocess.run(
        [
            "ffmpeg", "-y", *v_inputs, "-i", str(aligned_wav),
            "-filter_complex", v_filter, "-map", "[vout]", "-map", f"{len(scene_videos)}:a:0",
            "-c:v", "libx264", "-crf", "18", "-preset", "fast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2", "-shortest", str(raw_muxed), "-loglevel", "error",
        ],
        check=True,
    )

    final_out = resolve_path(cfg.get("output_path", f"renders/{slug}/{slug}_web_optimized.mp4"), base_dir)
    normalize_video(raw_muxed, final_out)
    raw_muxed.unlink(missing_ok=True)
    for copy_target in cfg.get("mirror_outputs", []):
        dst = resolve_path(copy_target, base_dir)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(final_out, dst)
    print(f"=== Completed: {final_out} ===")
    return final_out


def print_prompts(
    config_path: str | Path,
    quality: str | None = None,
    brand_path: str | Path | None = None,
) -> None:
    cfg, _ = load_generation_config(config_path, brand_path=brand_path)
    base_dir = Path(cfg["_base_dir"])
    for idx, scene in enumerate(cfg["scenes"], start=1):
        model = scene.get("video_model") or cfg.get("video_model") or DEFAULT_VIDEO_MODEL
        dur = scene.get("duration") or cfg.get("scene_duration", "10s")
        res = resolve_resolution(quality or scene.get("quality") or cfg.get("quality") or "360p")
        _, ref_roles = resolve_scene_refs(cfg, scene, is_first_scene=(idx == 1), base_dir=base_dir)
        print(f"=== Scene {idx} ({model}, {dur}, {res}) ===")
        print(build_prompt(cfg, scene, is_first_scene=(idx == 1), ref_roles=ref_roles))
        print()


def run_self_check() -> None:
    assert DEFAULT_VIDEO_MODEL == "gemini-omni-1.2-flash"
    assert resolve_resolution() == "360p"
    assert resolve_resolution("720") == "720p"
    cfg = {
        "video_model": DEFAULT_VIDEO_MODEL,
        "camera": "cam",
        "environment": "env",
        "subject_first_scene": "s1",
        "subject_continuation": "s2",
        "negative_constraints": DEFAULT_NEGATIVE_CONSTRAINTS,
    }
    p = build_prompt(cfg, {"actions": ["act"], "clauses": ["hello"]}, is_first_scene=True)
    assert "[NEGATIVE CONSTRAINTS]" in p and "no watermarks" in p
    print("generate/omni.py self_check passed.")
