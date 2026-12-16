"""Template-precise batch video builder (ElevenLabs eleven_v3 + HyperFrames + BT.709 + GDrive)."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from typing import Any, Dict, List, Optional, Sequence
import urllib.request

from factory import REPO_ROOT, atomic_write_json, atomic_write_text
from factory.cloud import (
    ensure_gdrive_folder,
    find_rclone,
    rclone_upload_video_bundle,
    upload_video_bundle,
)
from factory.registry import (
    load_page_template,
    load_pages,
    load_workspace_config,
    page_research_dir,
    page_videos_dir,
    page_work_dir,
    resolve_page_gdrive_folder,
    validate_template,
)

NORMALIZE_SCRIPT = REPO_ROOT / "tools" / "video_engine" / "edit" / "normalize.py"
SFX_DIR = REPO_ROOT / "local" / "rea-video-runs" / "7515868845924437255" / "out" / "sfx"
ENV_CANDIDATES = (
    REPO_ROOT / ".env",
    REPO_ROOT / "tools" / "video_engine" / ".env",
    REPO_ROOT / ".agents" / "skills" / "video-editing" / "scripts" / ".env",
)


def load_eleven_key() -> str:
    """Load ELEVENLABS_API_KEY from environment or gitignored .env files."""
    for env_path in ENV_CANDIDATES:
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip("'\""))
    key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "Missing ELEVENLABS_API_KEY in environment or .agents/skills/video-editing/scripts/.env"
        )
    return key


def synthesize_tts_eleven_v3(
    voice_id: str,
    full_text: str,
    work_dir: Path,
    voice_cfg: Optional[Dict[str, Any]] = None,
) -> tuple[Path, Path]:
    """Synthesize ElevenLabs eleven_v3 TTS + character timestamps via stdlib urllib."""
    vcfg = voice_cfg or {}
    model_id = str(vcfg.get("model_id") or "eleven_v3")
    if model_id != "eleven_v3":
        raise ValueError(f"Mandatory voiceover policy requires eleven_v3, got {model_id!r}.")

    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    cache_hash = hashlib.sha256(f"{voice_id}|{model_id}|{full_text}".encode("utf-8")).hexdigest()[:16]
    mp3_path = work_dir / f"tts_v3_{cache_hash}.mp3"
    align_path = work_dir / f"tts_v3_{cache_hash}_align.json"

    if mp3_path.exists() and align_path.exists():
        return mp3_path, align_path

    api_key = load_eleven_key()
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/with-timestamps?output_format=mp3_44100_128"
    payload = {
        "text": full_text,
        "model_id": "eleven_v3",
        "voice_settings": {
            "stability": float(vcfg.get("stability", 0.5)),
            "similarity_boost": float(vcfg.get("similarity_boost", 0.85)),
            "style": float(vcfg.get("style", 0.0)),
            "use_speaker_boost": bool(vcfg.get("use_speaker_boost", True)),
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
        raise RuntimeError(f"ElevenLabs returned no audio; keys={list(res.keys())}")
    mp3_path.write_bytes(base64.b64decode(audio_b64))
    align = res.get("alignment") or res.get("normalized_alignment")
    if not align:
        raise RuntimeError("ElevenLabs returned no alignment data")
    atomic_write_json(align_path, align)
    return mp3_path, align_path


def apply_tempo(raw_mp3: Path, out_mp3: Path, tempo: float) -> Path:
    """Apply tempo scaling to TTS audio via ffmpeg atempo filter."""
    if abs(tempo - 1.0) < 0.01:
        shutil.copy2(raw_mp3, out_mp3)
        return out_mp3
    subprocess.run(
        [
            "ffmpeg", "-y", "-i", str(raw_mp3),
            "-filter:a", f"atempo={tempo:.4f}",
            "-c:a", "libmp3lame", "-q:a", "2",
            str(out_mp3), "-loglevel", "error",
        ],
        check=True,
    )
    return out_mp3


def probe_duration(media_path: Path) -> float:
    out = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return float(out)


def _proportional_timings(beats: List[Dict[str, Any]], total_dur: float) -> Dict[str, Any]:
    weights = [max(1, len(b.get("text") or "")) for b in beats]
    total_chars = max(1, sum(weights))
    cursor = 0.0
    beat_timings = []
    for i, b in enumerate(beats):
        dur = total_dur * (weights[i] / total_chars)
        b_start = round(cursor, 3)
        b_end = round(total_dur if i == len(beats) - 1 else cursor + dur, 3)
        cursor = b_end
        phrases = b.get("phrases") or [{"match": "", "line1": b.get("title") or "", "line2": b.get("text") or "", "hl": ""}]
        p_step = (b_end - b_start) / max(1, len(phrases))
        p_out = []
        for j, p in enumerate(phrases):
            p_s = round(b_start + j * p_step, 3)
            p_e = round(b_end if j == len(phrases) - 1 else b_start + (j + 1) * p_step, 3)
            p_out.append({**p, "start": p_s, "end": p_e})
        beat_timings.append({
            "id": b.get("id") or f"beat_{i+1}",
            "title": b.get("title") or "",
            "text": b.get("text") or "",
            "media": b.get("media") or "",
            "metric": b.get("metric"),
            "bullets": b.get("bullets") or [],
            "svg": b.get("svg") or "",
            "start": b_start,
            "end": b_end,
            "phrases": p_out,
        })
    return {"duration": round(total_dur, 3), "beats": beat_timings}


def compute_timings(
    beats: List[Dict[str, Any]],
    align_data: Optional[Dict[str, Any]],
    audio_dur: float,
    tempo: float = 1.0,
) -> Dict[str, Any]:
    """Compute beat and phrase start/end timestamps from ElevenLabs character alignment."""
    if not align_data:
        return _proportional_timings(beats, audio_dur)

    chars = align_data.get("characters") or []
    starts = align_data.get("characterStartTimesSeconds") or align_data.get("character_start_times_seconds") or []
    if not chars or not starts:
        return _proportional_timings(beats, audio_dur)

    joined = "".join(chars)
    inv_tempo = 1.0 / max(0.25, float(tempo))
    search_cursor = 0
    beat_timings = []

    for i, b in enumerate(beats):
        text = str(b.get("text") or "").strip()
        pos = joined.find(text[:24], search_cursor) if text else -1
        if pos == -1 and text:
            pos = joined.find(text[:12])
        b_start = starts[pos] * inv_tempo if pos != -1 and pos < len(starts) else (beat_timings[-1]["end"] if beat_timings else 0.0)
        if pos != -1:
            search_cursor = pos + len(text)

        phrases = b.get("phrases") or [{"match": text[:20], "line1": b.get("title") or "", "line2": text, "hl": ""}]
        p_starts: List[Optional[float]] = []
        p_cursor = max(0, pos)
        for p in phrases:
            needle = str(p.get("match") or "").strip()
            p_pos = joined.find(needle, p_cursor) if needle else -1
            if p_pos != -1 and p_pos < len(starts):
                p_starts.append(starts[p_pos] * inv_tempo)
                p_cursor = p_pos + len(needle)
            else:
                p_starts.append(None)

        beat_timings.append({
            "id": b.get("id") or f"beat_{i+1}",
            "title": b.get("title") or "",
            "text": text,
            "media": b.get("media") or "",
            "metric": b.get("metric"),
            "bullets": b.get("bullets") or [],
            "svg": b.get("svg") or "",
            "start": round(b_start, 3),
            "end": 0.0,
            "phrases": [
                {**p, "start": round(p_starts[j], 3) if p_starts[j] is not None else None, "end": 0.0}
                for j, p in enumerate(phrases)
            ],
        })

    for i, bt in enumerate(beat_timings):
        bt["end"] = beat_timings[i + 1]["start"] if i + 1 < len(beat_timings) else round(audio_dur, 3)
        b_span = max(0.2, bt["end"] - bt["start"])
        phs = bt["phrases"]
        for j, p in enumerate(phs):
            if p["start"] is None:
                p["start"] = round(bt["start"] + j * (b_span / max(1, len(phs))), 3)
        for j, p in enumerate(phs):
            p["end"] = phs[j + 1]["start"] if j + 1 < len(phs) else bt["end"]

    return {"duration": round(audio_dur, 3), "beats": beat_timings}


def render_template_html(template: Dict[str, Any], job: Dict[str, Any], timings: Dict[str, Any]) -> str:
    """Render a self-contained HyperFrames HTML composition obeying the page's template.json."""
    w = int(template.get("width", 1080))
    h = int(template.get("height", 1920))
    theme = template.get("theme") or {}
    cbox = template.get("caption_box") or {}
    cap_look = str(template.get("caption_look") or "boxed_highlight")
    show_step_header = bool(template.get("show_step_header", False))

    stage_h = int(cbox.get("top", int(h * 0.6)))
    bottom_h = max(200, h - stage_h)
    font_size = int(cbox.get("font_size", 48))
    hl_bg = cbox.get("highlight_bg") or theme.get("cyan") or "#63F2F7"
    hl_border = cbox.get("highlight_border") or theme.get("cardBorder") or "#111111"

    bg_top = theme.get("bgTop", "#F4F2EE")
    bg_bot = theme.get("bgBot", "#F2EFE9")
    card_bg = theme.get("card", "#FFFFFF")
    card_border = theme.get("cardBorder", "#141414")
    text_col = theme.get("text", "#141414")
    muted_col = theme.get("muted", "#555555")
    cyan_col = theme.get("cyan", "#63F2F7")
    orange_col = theme.get("orange", "#D9541E")
    grain_op = float(theme.get("paperGrainOpacity", 0.2))

    raw_beats = {str(b.get("id") or f"beat_{i+1}"): b for i, b in enumerate(job.get("beats") or [])}
    merged_beats = [{**raw_beats.get(b["id"], {}), **b} for b in timings["beats"]]
    spec_payload = {
        "duration": timings["duration"],
        "title": job.get("title") or job.get("slug") or "",
        "caption_look": cap_look,
        "show_step_header": show_step_header,
        "template": template,
        "job": {k: v for k, v in job.items() if k != "beats"},
        "beats": merged_beats,
    }
    spec_json = json.dumps(spec_payload, ensure_ascii=False).replace("</", "<\\/")

    html_tmpl = job.get("html_template") or template.get("html_template")
    if html_tmpl:
        tmpl_path = Path(str(html_tmpl))
        if not tmpl_path.is_absolute():
            tmpl_path = REPO_ROOT / tmpl_path
        if not tmpl_path.exists():
            raise FileNotFoundError(f"html_template not found: {tmpl_path}")
        raw_html = tmpl_path.read_text(encoding="utf-8")
        return (
            raw_html.replace("{{SPEC_JSON}}", spec_json)
            .replace("{{DURATION}}", f"{timings['duration']:.3f}")
            .replace("{{WIDTH}}", str(w))
            .replace("{{HEIGHT}}", str(h))
        )

    video_tags = []
    for b in timings["beats"]:
        media = str(b.get("media") or "")
        if media.lower().endswith((".mp4", ".mov", ".webm")):
            dur = max(0.3, float(b["end"]) - float(b["start"]))
            video_tags.append(
                f'<video id="vid-{b["id"]}" class="beat-video" src="assets/{Path(media).name}" '
                f'data-start="{b["start"]:.3f}" data-duration="{dur:.3f}" muted playsinline></video>'
            )

    hl_css = (
        f"background:{hl_bg}; color:#111111; border:3px solid {hl_border}; padding:2px 14px; border-radius:10px;"
        if cap_look == "boxed_highlight"
        else f"color:{orange_col}; text-decoration:underline; text-decoration-color:{cyan_col};"
    )

    return f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    width: {w}px; height: {h}px; overflow: hidden; position: relative;
    font-family: 'Inter', 'Be Vietnam Pro', system-ui, -apple-system, sans-serif;
    background: linear-gradient(180deg, {bg_top} 0%, {bg_bot} 100%);
    color: {text_col};
  }}
  .grain {{
    position: absolute; inset: 0; pointer-events: none; opacity: {grain_op};
    background-image: radial-gradient(rgba(0,0,0,0.08) 1px, transparent 0);
    background-size: 4px 4px;
  }}
  .stage {{
    position: absolute; top: 0; left: 0; width: {w}px; height: {stage_h}px;
    padding: 88px 48px 28px 48px; display: flex; flex-direction: column;
    justify-content: center; align-items: center; gap: 22px; overflow: hidden;
  }}
  .step-pill {{
    display: {"inline-flex" if show_step_header else "none"};
    background: {cyan_col}; color: #111111; border: 3px solid {card_border};
    border-radius: 999px; padding: 8px 22px; font-weight: 800; font-size: 26px;
    box-shadow: 4px 4px 0 {card_border};
  }}
  .card {{
    width: 100%; background: {card_bg}; border: 4px solid {card_border};
    border-radius: 22px; padding: 34px; box-shadow: 8px 8px 0 {card_border};
  }}
  .card-title {{ font-size: 40px; font-weight: 900; line-height: 1.2; margin-bottom: 16px; color: {text_col}; }}
  .metric-val {{ font-size: 92px; font-weight: 900; color: {orange_col}; line-height: 1; }}
  .metric-lbl {{ font-size: 32px; font-weight: 700; color: {muted_col}; margin-top: 8px; }}
  .bullets {{ list-style: none; display: flex; flex-direction: column; gap: 14px; margin-top: 10px; }}
  .bullets li {{
    font-size: 30px; font-weight: 700; padding: 14px 18px; border-radius: 14px;
    background: {bg_top}; border: 3px solid {card_border};
  }}
  .beat-img, .beat-video {{
    width: 100%; max-height: {stage_h - 180}px; object-fit: cover;
    border: 4px solid {card_border}; border-radius: 20px; box-shadow: 8px 8px 0 {card_border};
  }}
  .beat-video {{ display: none; }}
  .bottom {{
    position: absolute; top: {stage_h}px; left: 0; width: {w}px; height: {bottom_h}px;
    padding: 36px 52px 140px 52px; display: flex; flex-direction: column;
    justify-content: center; align-items: center; text-align: center; gap: 18px;
    border-top: 4px solid {card_border}; background: {card_bg};
  }}
  .cap-line {{ font-size: {font_size}px; font-weight: 900; line-height: 1.28; color: {text_col}; }}
  .cap-hl {{ display: inline-block; {hl_css} }}
  .sub-meta {{ font-size: 26px; font-weight: 700; color: {muted_col}; }}
</style>
</head>
<body data-duration="{timings['duration']:.3f}">
<div class="grain"></div>
<div class="stage" id="stage">
  <div class="step-pill" id="step-pill"></div>
  <div id="stage-body" style="width:100%;"></div>
  {"".join(video_tags)}
</div>
<div class="bottom" id="caption-box"></div>
<script>
const SPEC = {spec_json};
function esc(s) {{
  return String(s || "").replace(/[&<>"]/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}}[c]));
}}
function renderAt(t) {{
  let idx = SPEC.beats.length - 1;
  for (let i = 0; i < SPEC.beats.length; i++) {{
    if (t >= SPEC.beats[i].start && t < SPEC.beats[i].end) {{ idx = i; break; }}
  }}
  const beat = SPEC.beats[idx] || SPEC.beats[0];
  document.getElementById("step-pill").textContent = (idx + 1) + " / " + SPEC.beats.length + (beat.title ? " • " + beat.title : "");

  document.querySelectorAll(".beat-video").forEach(v => v.style.display = "none");
  const vidEl = document.getElementById("vid-" + beat.id);
  const bodyEl = document.getElementById("stage-body");
  if (vidEl) {{
    bodyEl.innerHTML = "";
    vidEl.style.display = "block";
  }} else if (beat.media && !/\\.(mp4|mov|webm)$/i.test(beat.media)) {{
    bodyEl.innerHTML = `<img class="beat-img" src="assets/${{esc(beat.media.split('/').pop())}}" />`;
  }} else if (beat.svg) {{
    bodyEl.innerHTML = `<div class="card">${{beat.svg}}</div>`;
  }} else {{
    const m = beat.metric;
    const metricHtml = m ? `<div class="metric-val">${{esc(m.value)}}</div><div class="metric-lbl">${{esc(m.label)}}</div>` : "";
    const bulletsHtml = (beat.bullets && beat.bullets.length)
      ? `<ul class="bullets">${{beat.bullets.map(x => `<li>${{esc(x)}}</li>`).join("")}}</ul>`
      : (!m ? `<div class="sub-meta">${{esc(beat.text)}}</div>` : "");
    bodyEl.innerHTML = `<div class="card"><div class="card-title">${{esc(beat.title || SPEC.title)}}</div>${{metricHtml}}${{bulletsHtml}}</div>`;
  }}

  const phs = beat.phrases || [];
  let ph = phs[phs.length - 1] || {{line1: beat.title || "", line2: beat.text || "", hl: ""}};
  for (const p of phs) {{
    if (t >= p.start && t < p.end) {{ ph = p; break; }}
  }}
  const l2 = ph.hl && ph.line2 && ph.line2.includes(ph.hl)
    ? esc(ph.line2).replace(esc(ph.hl), `<span class="cap-hl">${{esc(ph.hl)}}</span>`)
    : esc(ph.line2);
  document.getElementById("caption-box").innerHTML = `
    <div class="sub-meta">${{esc(ph.line1)}}</div>
    <div class="cap-line">${{l2}}</div>
  `;
}}
window.addEventListener("hf-seek", e => renderAt((e.detail && e.detail.time) || 0));
renderAt(0);
</script>
</body>
</html>
"""


def _prepare_hf_dir(work_dir: Path, html: str, beats: List[Dict[str, Any]]) -> Path:
    hf_dir = work_dir / "hf_work"
    if hf_dir.exists():
        shutil.rmtree(hf_dir)
    assets_out = hf_dir / "assets"
    assets_out.mkdir(parents=True, exist_ok=True)
    for b in beats:
        media = str(b.get("media") or "").strip()
        if media:
            src = Path(media)
            if not src.is_absolute():
                src = REPO_ROOT / media
            if src.exists():
                shutil.copy2(src, assets_out / src.name)
    atomic_write_text(hf_dir / "index.html", html)
    return hf_dir


def mix_and_normalize(
    silent_mp4: Path,
    voice_mp3: Path,
    timings: Dict[str, Any],
    template: Dict[str, Any],
    work_dir: Path,
    final_mp4: Path,
    *,
    bgm_path: Optional[Path] = None,
) -> Path:
    """Mix voice + optional BGM/SFX, apply loudnorm, and normalize to BT.709."""
    dur = float(timings["duration"])
    amix = template.get("audio_mix") or {}
    lufs = float(amix.get("loudnorm_lufs", -15))
    bgm_vol = float(amix.get("bgm_volume", 0.12))
    sfx_vol = float(amix.get("sfx_volume", 0.22))
    raw_muxed = work_dir / "raw_muxed.mp4"

    cmd = ["ffmpeg", "-y", "-i", str(silent_mp4), "-i", str(voice_mp3)]
    filter_parts = [f"[1:a]apad=whole_dur={dur:.3f},volume=1.05[voice]"]
    mix_inputs = "[voice]"
    input_idx = 2

    if bgm_path and Path(bgm_path).exists():
        cmd.extend(["-stream_loop", "-1", "-i", str(bgm_path)])
        fade_out = max(0.1, dur - 0.8)
        filter_parts.append(
            f"[{input_idx}:a]atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d=0.3,afade=t=out:st={fade_out:.3f}:d=0.8,volume={bgm_vol}[bgm]"
        )
        mix_inputs += "[bgm]"
        input_idx += 1

    if amix.get("sfx_per_phrase") and SFX_DIR.exists():
        cycle = amix.get("sfx_cycle") or []
        for idx_b, beat in enumerate(timings["beats"]):
            if not cycle:
                break
            sfx_file = SFX_DIR / cycle[idx_b % len(cycle)]
            if sfx_file.exists():
                cmd.extend(["-i", str(sfx_file)])
                delay_ms = max(0, int(float(beat["start"]) * 1000))
                lbl = f"s{input_idx}"
                filter_parts.append(f"[{input_idx}:a]adelay={delay_ms}|{delay_ms},volume={sfx_vol}[{lbl}]")
                mix_inputs += f"[{lbl}]"
                input_idx += 1

    filter_parts.append(
        f"{mix_inputs}amix=inputs={input_idx - 1}:duration=first:dropout_transition=0,"
        f"loudnorm=I={lufs}:TP=-1.5:LRA=9[aout]"
    )
    cmd.extend([
        "-filter_complex", ";".join(filter_parts),
        "-map", "0:v", "-map", "[aout]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
        "-t", f"{dur:.3f}", str(raw_muxed), "-loglevel", "error",
    ])
    subprocess.run(cmd, check=True)
    subprocess.run([sys.executable, str(NORMALIZE_SCRIPT), str(raw_muxed), str(final_mp4)], check=True)
    return final_mp4


def build_video_for_job(
    workspace: Path,
    job: Dict[str, Any],
    *,
    dry_run: bool = False,
    upload: bool = True,
    upload_backend: Optional[str] = None,
) -> Dict[str, Any]:
    """Build one video strictly following its page's template.json, optionally uploading to GDrive."""
    ws = Path(workspace)
    page_id = str(job["page_id"]).strip().lower()
    slug = str(job["slug"]).strip()
    beats = job.get("beats") or []
    if not slug or not beats:
        raise ValueError(f"Job for {page_id!r} requires non-empty 'slug' and 'beats'.")

    pages = {p["page_id"]: p for p in load_pages(ws)}
    if page_id not in pages:
        raise KeyError(f"Page {page_id!r} not found in {ws / 'pages.json'}.")
    page = pages[page_id]

    template = load_page_template(ws, page_id)
    errs = validate_template(template)
    if errs:
        raise ValueError(f"Invalid template for {page_id!r}: {'; '.join(errs)}")

    work_dir = page_work_dir(ws, page_id, slug)
    final_dir = page_videos_dir(ws, page_id) / slug
    work_dir.mkdir(parents=True, exist_ok=True)
    final_dir.mkdir(parents=True, exist_ok=True)

    full_text = " ".join(str(b.get("text") or "").strip() for b in beats).strip()
    voice_cfg = template.get("voice") or {}
    tempo = float(voice_cfg.get("tempo", 1.0))

    if dry_run:
        est_dur = max(3.0, len(full_text) / 14.0 / max(0.5, tempo))
        timings = compute_timings(beats, None, est_dur, tempo=tempo)
        html = render_template_html(template, job, timings)
        atomic_write_json(work_dir / "timings.json", timings)
        _prepare_hf_dir(work_dir, html, beats)
        atomic_write_json(final_dir / "template.json", template)
        atomic_write_text(final_dir / "caption.md", str(job.get("caption") or full_text) + "\n")
        return {
            "page_id": page_id,
            "slug": slug,
            "status": "dry_run",
            "work_dir": str(work_dir),
            "final_dir": str(final_dir),
            "duration": timings["duration"],
        }

    raw_mp3, align_path = synthesize_tts_eleven_v3(
        str(voice_cfg["voice_id"]),
        full_text,
        work_dir,
        voice_cfg=voice_cfg,
    )
    fast_mp3 = work_dir / "tts_tempo.mp3"
    apply_tempo(raw_mp3, fast_mp3, tempo)
    audio_dur = probe_duration(fast_mp3)
    align_data = json.loads(align_path.read_text(encoding="utf-8"))
    timings = compute_timings(beats, align_data, audio_dur, tempo=tempo)
    atomic_write_json(work_dir / "timings.json", timings)

    html = render_template_html(template, job, timings)
    hf_dir = _prepare_hf_dir(work_dir, html, beats)
    silent_mp4 = work_dir / "video_silent.mp4"
    if silent_mp4.exists():
        silent_mp4.unlink()
    render_engine = str(template.get("render_engine") or "hyperframes@0.8.34")
    fps = str(int(template.get("fps", 30)))
    subprocess.run(
        ["npx", "--yes", render_engine, "render", str(hf_dir), "-o", str(silent_mp4), "--fps", fps, "-q", "high"],
        check=True,
    )

    final_mp4 = final_dir / "final.mp4"
    bgm_raw = job.get("bgm_path")
    bgm_path = Path(bgm_raw) if bgm_raw else None
    mix_and_normalize(silent_mp4, fast_mp3, timings, template, work_dir, final_mp4, bgm_path=bgm_path)
    atomic_write_json(final_dir / "template.json", template)
    atomic_write_text(final_dir / "caption.md", str(job.get("caption") or full_text) + "\n")

    result: Dict[str, Any] = {
        "page_id": page_id,
        "slug": slug,
        "status": "done",
        "final_mp4": str(final_mp4),
        "final_dir": str(final_dir),
        "duration": timings["duration"],
    }

    if upload:
        cfg = load_workspace_config(ws)
        backend = (upload_backend or cfg.get("upload_backend") or "rclone").strip().lower()
        folder_id = str(page.get("gdrive_folder_id") or "").strip()
        root_id = str(cfg.get("gdrive_root_folder_id") or "").strip()

        if backend == "rclone" and find_rclone():
            up = rclone_upload_video_bundle(
                final_dir,
                page_id=page_id,
                slug=slug,
                remote=str(cfg.get("gdrive_remote") or "gdrive:"),
                remote_dir=str(cfg.get("gdrive_remote_dir") or "factory-pages"),
                page_folder_id=folder_id,
                root_folder_id=root_id,
                page_gdrive_path=str(page.get("gdrive_path") or "").strip(),
            )
            result["status"] = "uploaded"
            result["gdrive_upload"] = up
        else:
            if not folder_id:
                folder_id = ensure_gdrive_folder(page_id, parent_id=root_id or None)
                resolve_page_gdrive_folder(ws, page_id, folder_id)
            up = upload_video_bundle(folder_id, slug, final_dir)
            result["status"] = "uploaded"
            result["gdrive_folder_id"] = folder_id
            result["gdrive_upload"] = up

    return result


def run_batch_videos(
    workspace: Path,
    jobs: List[Dict[str, Any]],
    *,
    workers: int = 2,
    upload: bool = True,
    upload_backend: Optional[str] = None,
    dry_run: bool = False,
    resume: bool = True,
) -> Dict[str, Any]:
    """Execute a batch of video jobs with crash-safe resumable state tracking."""
    ws = Path(workspace)
    state_path = ws / "state" / "video_batch.json"
    state_lock = threading.Lock()
    state: Dict[str, Dict[str, Any]] = (
        json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    )

    target_done = {"uploaded"} if (upload and not dry_run) else {"done", "uploaded", "dry_run"}
    pending: List[Dict[str, Any]] = []
    skipped: List[str] = []
    for job in jobs:
        key = f"{job['page_id']}/{job['slug']}"
        if resume and state.get(key, {}).get("status") in target_done:
            skipped.append(key)
            continue
        pending.append(job)

    results: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []

    def _run_one(job: Dict[str, Any]) -> Dict[str, Any]:
        key = f"{job['page_id']}/{job['slug']}"
        try:
            res = build_video_for_job(ws, job, dry_run=dry_run, upload=upload, upload_backend=upload_backend)
            with state_lock:
                state[key] = {**res, "updated_at": datetime.now(timezone.utc).isoformat()}
                atomic_write_json(state_path, state)
            return res
        except Exception as exc:
            err = {"page_id": job.get("page_id"), "slug": job.get("slug"), "status": "failed", "error": str(exc)}
            with state_lock:
                state[key] = {**err, "updated_at": datetime.now(timezone.utc).isoformat()}
                atomic_write_json(state_path, state)
            raise RuntimeError(str(exc)) from exc

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [(job, pool.submit(_run_one, job)) for job in pending]
        for job, fut in futures:
            try:
                results.append(fut.result())
            except Exception as exc:
                errors.append({"page_id": job.get("page_id"), "slug": job.get("slug"), "error": str(exc)})

    return {
        "total_jobs": len(jobs),
        "skipped": len(skipped),
        "completed": len(results),
        "failed": len(errors),
        "results": results,
        "errors": errors,
        "state_path": str(state_path),
    }


def plan_jobs_from_research(
    workspace: Path,
    *,
    page_ids: Optional[Sequence[str]] = None,
    top_n: int = 1,
) -> List[Dict[str, Any]]:
    """Generate starter batch video jobs from each page's research/latest.json."""
    ws = Path(workspace)
    pages = load_pages(ws, page_ids=page_ids)
    jobs: List[Dict[str, Any]] = []
    for p in pages:
        pid = p["page_id"]
        latest = page_research_dir(ws, pid) / "latest.json"
        if not latest.exists():
            continue
        data = json.loads(latest.read_text(encoding="utf-8"))
        reels = (data.get("reels") or [])[: max(1, top_n)]
        for idx, r in enumerate(reels, start=1):
            vid = str(r.get("video_id") or idx)
            slug = f"reel-{vid}".lower().replace("/", "-")[:48]
            cap = str(r.get("caption") or f"Top trend on {p['name']}").strip()
            views = r.get("views") or 0
            jobs.append({
                "page_id": pid,
                "slug": slug,
                "title": cap[:60] or slug,
                "caption": f"{cap}\n\nSource: {r.get('url') or ''}".strip(),
                "beats": [
                    {
                        "id": "hook",
                        "title": "Trending Hook",
                        "text": cap[:120] or f"Video nổi bật trên {p['name']}.",
                        "metric": {"value": f"{views:,}", "label": "Lượt xem"},
                    },
                    {
                        "id": "cta",
                        "title": p["name"],
                        "text": f"Follow {p['name']} để xem các phân tích tiếp theo.",
                        "bullets": [f"Topic: {p['topic']}", f"Format: {r.get('content_format') or 'reel'}"],
                    },
                ],
            })
    return jobs
