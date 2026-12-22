#!/usr/bin/env python3
"""Unified CLI for GSheet Reactions brief -> portrait clip build -> GDrive sync."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

try:
    from tools.loop.viral_analyzer.research.outlier.gsheet import DEFAULT_SPREADSHEET_ID
except Exception:
    DEFAULT_SPREADSHEET_ID = "1jgdzeyfW2uNlBPxMQYzfBu_XswDzVWtXwqe2z1Uonw0"

REPO_ROOT = Path(__file__).resolve().parent.parent
EFFECT_EDITOR = REPO_ROOT / "tools" / "video_engine" / "edit" / "effect_editor.py"
DEFAULT_SFX = REPO_ROOT / "local/pham-hy-hieu/.aura_30s_pham_hy_hieu_work/sfx_whoosh.wav"
DEFAULT_OUTRO = REPO_ROOT / "local/pham-hy-hieu/.aura_v3_work/outro.png"
DEFAULT_POSTIZ_URL = "http://localhost:4007/api/public/v1"
DEFAULT_ENV_FILE = REPO_ROOT / "local/deployment-service/.env"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
RCLONE_BIN = Path.home() / ".local/bin/rclone"
AI_BRANDING_VIDEO = REPO_ROOT / "local/AI Branding/video"


def _run(cmd: list[str], capture: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=True, text=True, capture_output=capture)


def _probe_duration(path: Path) -> float:
    res = _run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
        ],
        capture=True,
    )
    return float(res.stdout.strip())


def parse_reactions_rows(rows: list[list[str]]) -> dict:
    """Parse GSheet Reactions 2D rows into videos, rising trends, and top comments."""
    videos: list[dict] = []
    rising_queries: list[dict] = []
    rising_topics: list[dict] = []
    autocomplete: list[str] = []
    top_comments: list[dict] = []

    seen_queries: set[str] = set()
    seen_topics: set[str] = set()
    seen_auto: set[str] = set()
    mode = ""
    cur_video: dict | None = None

    for row in rows:
        if not row or not any(c.strip() for c in row):
            continue
        c0 = row[0].strip()
        if c0.startswith("Video #"):
            cur_video = {"header": c0, "emotions": []}
            videos.append(cur_video)
            mode = "video_meta"
            continue
        if c0 == "Video URL":
            mode = "video_meta_row"
            continue
        if mode == "video_meta_row" and cur_video is not None:
            cur_video.update({
                "url": c0,
                "views": row[1] if len(row) > 1 else "",
                "outlier_ratio": row[2] if len(row) > 2 else "",
                "duration_s": row[3] if len(row) > 3 else "",
                "avg_intensity": row[5] if len(row) > 5 else "",
                "top_emotion": row[6] if len(row) > 6 else "",
                "top_emotion_freq_pct": row[7] if len(row) > 7 else "",
                "top_emotion_intensity": row[8] if len(row) > 8 else "",
                "main_subject": row[9] if len(row) > 9 else "",
            })
            mode = ""
            continue
        if c0 == "Emotion Intensity × Frequency":
            mode = "emotion_matrix"
            continue
        if c0.startswith("Rising Search Demand"):
            mode = "trends"
            continue
        if c0 == "Top High-Intensity Comments":
            mode = "comments"
            continue
        if c0 in ("Emotion", "Signal Type"):
            continue

        if mode == "emotion_matrix" and cur_video is not None and len(row) >= 6:
            cur_video["emotions"].append({
                "emotion": c0,
                "count": row[1],
                "freq_pct": row[2],
                "avg_intensity": row[3],
                "peak_intensity": row[4],
                "power": row[5],
                "likes": row[6] if len(row) > 6 else "",
                "replies": row[7] if len(row) > 7 else "",
            })
        elif mode == "trends" and len(row) >= 3:
            q = row[1].strip()
            detail = row[2].strip()
            if c0 == "Rising Query" and q not in seen_queries:
                seen_queries.add(q)
                rising_queries.append({"query": q, "growth": detail})
            elif c0 == "Rising Topic" and q not in seen_topics:
                seen_topics.add(q)
                rising_topics.append({"topic": q, "growth": detail})
            elif c0 == "Autocomplete" and q not in seen_auto:
                seen_auto.add(q)
                autocomplete.append(q)
        elif mode == "comments" and len(row) >= 7:
            top_comments.append({
                "emotion": c0,
                "intensity": row[1],
                "likes": row[2],
                "replies": row[3],
                "text": row[6][:180],
            })

    return {
        "videos": videos,
        "rising_queries": rising_queries,
        "rising_topics": rising_topics,
        "autocomplete": autocomplete,
        "top_comments": top_comments[:15],
    }


def dedupe_srt(text: str) -> list[tuple[str, str]]:
    """Deduplicate rolling YouTube SRT blocks into (HH:MM:SS, line) tuples."""
    blocks = re.split(r"\n\s*\n", text.strip())
    out: list[tuple[str, str]] = []
    for blk in blocks:
        lines = blk.splitlines()
        if len(lines) >= 3 and "-->" in lines[1]:
            ts = lines[1].split("-->")[0].strip()[:8]
            line = re.sub(r"<[^>]+>", "", lines[-1]).strip()
            if line and (not out or out[-1][1] != line):
                out.append((ts, line))
    return out


def mine_srt_hits(entries: list[tuple[str, str]], keywords: list[str], top_k: int) -> list[dict]:
    """Find up to top_k non-overlapping keyword hits with surrounding context."""
    kws = [k.lower().strip() for k in keywords if len(k.strip()) >= 2]
    hits: list[dict] = []
    last_idx = -10
    for i, (ts, line) in enumerate(entries):
        low = line.lower()
        matched = [k for k in kws if k in low]
        if matched and i - last_idx > 6:
            ctx = " ".join(t for _, t in entries[max(0, i - 1) : min(len(entries), i + 4)])
            hits.append({"time": ts, "matched": matched[:3], "snippet": ctx[:240]})
            last_idx = i
            if len(hits) >= top_k:
                break
    return hits


def cmd_brief(args: argparse.Namespace) -> int:
    res = _run(
        ["gsheets", "readonly", "read", args.spreadsheet_id, f"{args.sheet}!A1:M300", "--json"],
        capture=True,
    )
    rows = json.loads(res.stdout)
    parsed = parse_reactions_rows(rows)

    # Build search tokens from rising queries/topics + autocomplete
    raw_terms = [r["query"] for r in parsed["rising_queries"]] + [r["topic"] for r in parsed["rising_topics"]]
    tokens: list[str] = []
    for term in raw_terms:
        low = term.lower()
        if low not in tokens:
            tokens.append(low)
        for tok in re.findall(r"[\w]+", low):
            if len(tok) >= 3 and tok not in ("phạm", "hiếu", "tiến", "quê", "đâu", "của"):
                if tok not in tokens:
                    tokens.append(tok)

    srt_matches: dict[str, list[dict]] = {}
    src_dir = Path(args.source_dir)
    for srt_path in sorted(src_dir.glob("*.vi.srt")):
        entries = dedupe_srt(srt_path.read_text(encoding="utf-8", errors="ignore"))
        hits = mine_srt_hits(entries, tokens, args.top_k)
        if hits:
            srt_matches[srt_path.name] = hits

    out = {**parsed, "srt_matches": srt_matches}
    payload = json.dumps(out, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(payload, encoding="utf-8")
    else:
        print(payload)
    return 0


def build_effects_config(spec: dict, base_cut: Path, edited_main: Path, bgm_path: Path, cut_times: list[float], total_dur: float) -> dict:
    """Build effect_editor.py JSON config with escalating punch_zoom, standalone flashes, and subtitles."""
    zooms = [1.14, 1.06, 1.12, 1.18, 1.24]
    starts = [0.0] + cut_times[:-1]
    punch_segments = []
    for idx, (s, e) in enumerate(zip(starts, cut_times)):
        z = zooms[min(idx, len(zooms) - 1)]
        punch_segments.append({"start": round(s, 3), "end": round(e, 3), "zoom": z, "y_focus": 0.45})

    effects: list[dict] = [{"type": "punch_zoom", "segments": punch_segments}]

    sfx_file = str(Path(spec.get("sfx_whoosh", DEFAULT_SFX)))
    sfx_events: list[dict] = []
    for idx, t in enumerate(cut_times[:-1]):
        effects.append({"type": "transition", "kind": "flash", "time": round(t, 3), "duration": 0.09, "color": "white"})
        sfx_events.append({"file": sfx_file, "time": round(t, 3), "volume": 0.40 if idx == 0 else 0.35})

    effects.append({"type": "transition", "kind": "fade_out", "start": round(max(0.0, total_dur - 1.2), 3), "duration": 1.20, "color": "black"})
    effects.append({"type": "color_grade", "contrast": 1.20, "saturation": 0.82, "brightness": -0.03})

    sub_items = [
        {"start": 0.0, "end": round(max(0.5, total_dur - 0.4), 3), "text": spec.get("header_title", "TS. PHẠM HY HIẾU"), "alignment": 8, "margin_v": 170, "font_size": 50, "color": "#FFD700", "pop_in": False},
        {"start": 0.0, "end": round(max(0.5, total_dur - 0.4), 3), "text": spec.get("header_subtitle", "EX-OPENAI • XAI • GOOGLE BRAIN"), "alignment": 8, "margin_v": 235, "font_size": 34, "color": "#FFFFFF", "pop_in": False},
    ] + spec.get("subtitles", [])

    effects.append({
        "type": "subtitles",
        "font_name": "DejaVu Sans",
        "font_size": 64,
        "bold": True,
        "outline": 4,
        "shadow": 1,
        "items": sub_items,
    })
    effects.append({"type": "bgm", "file": str(bgm_path), "volume": float(spec.get("bgm_volume", 0.28)), "fade_in": 0.2, "fade_out": 1.5})
    if sfx_events:
        effects.append({"type": "sfx", "events": sfx_events})

    return {"input_video": str(base_cut), "output_video": str(edited_main), "effects": effects}


def _find_loudest_bgm_offset(bgm_src: Path, clip_len: float) -> int:
    dur = _probe_duration(bgm_src)
    max_start = max(0, int(dur - clip_len))
    best_t, best_v = 0, -999.0
    for t in range(0, max_start + 1, 10):
        res = subprocess.run(
            ["ffmpeg", "-ss", str(t), "-t", "10", "-i", str(bgm_src), "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True, text=True,
        )
        m = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", res.stderr)
        if m and float(m.group(1)) > best_v:
            best_v, best_t = float(m.group(1)), t
    return best_t


def cmd_build(args: argparse.Namespace) -> int:
    # ponytail: burned-in source subtitle box cleanup is omitted from fast-path; run cv2 inpaint ad-hoc only if source has overlays.
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    src = Path(spec["source_video"])
    work = Path(spec["work_dir"])
    work.mkdir(parents=True, exist_ok=True)
    out_dir = AI_BRANDING_VIDEO / spec["output_slug"] / "render"
    out_dir.mkdir(parents=True, exist_ok=True)
    final_mp4 = out_dir / spec["output_name"]

    crop_x = int(spec.get("crop_x", 300))
    vf = (
        f"[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
        f"gblur=sigma=35,eq=brightness=-0.25:saturation=0.7,setsar=1[bg];"
        f"[0:v]crop=918:1080:{crop_x}:0,scale=1080:1270,setsar=1[fg];"
        f"[bg][fg]overlay=0:340,fps=24,setsar=1,format=yuv420p[v]"
    )

    cut_files: list[Path] = []
    cut_times: list[float] = []
    cum = 0.0
    for i, cut in enumerate(spec["cuts"]):
        part = work / f"p_{i}.mp4"
        _run([
            "ffmpeg", "-y", "-ss", str(cut["start"]), "-to", str(cut["end"]), "-i", str(src),
            "-filter_complex", vf, "-map", "[v]", "-map", "0:a",
            "-af", "loudnorm=I=-14:TP=-1.5:LRA=11",
            "-c:v", "libx264", "-crf", "17", "-preset", "fast",
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
            "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k", str(part),
        ])
        cum += _probe_duration(part)
        cut_times.append(cum)
        cut_files.append(part)

    base_cut = work / "base_cut.mp4"
    concat_inputs = []
    concat_filter = ""
    for i, p in enumerate(cut_files):
        concat_inputs.extend(["-i", str(p)])
        concat_filter += f"[{i}:v][{i}:a]"
    concat_filter += f"concat=n={len(cut_files)}:v=1:a=1[v][a]"
    _run([
        "ffmpeg", "-y", *concat_inputs, "-filter_complex", concat_filter,
        "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-crf", "17", "-preset", "fast",
        "-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
        "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k", str(base_cut),
    ])

    total_dur = _probe_duration(base_cut)
    bgm_src = Path(spec["bgm_file"])
    bgm_out = work / "bgm.mp3"
    bgm_start = _find_loudest_bgm_offset(bgm_src, total_dur + 3.0)
    _run([
        "ffmpeg", "-y", "-ss", str(bgm_start), "-t", str(round(total_dur + 3.0, 2)),
        "-i", str(bgm_src), "-af", "bass=g=3:f=95", "-c:a", "libmp3lame", "-q:a", "2", str(bgm_out),
    ])

    edited_main = work / "edited_main.mp4"
    cfg = build_effects_config(spec, base_cut, edited_main, bgm_out, cut_times, total_dur)
    cfg_path = work / "effects_config.json"
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    _run([sys.executable, str(EFFECT_EDITOR), str(cfg_path)])

    # Render 3.2s CTA outro using pure ffmpeg (no PIL/cv2 needed)
    hero_jpg = work / "hero_frame.jpg"
    _run(["ffmpeg", "-y", "-ss", str(spec.get("hero_time", 2.0)), "-i", str(base_cut), "-vframes", "1", "-q:v", "2", str(hero_jpg)])
    outro_tpl = Path(spec.get("outro_template", DEFAULT_OUTRO))
    outro_title = spec.get("outro_title", "TS. Phạm Hy Hiếu • Review Ứng Dụng AI").replace("'", "\\'")
    outro_png = work / "outro.png"
    outro_fc = (
        "[0:v]drawbox=x=525:y=185:w=520:h=735:color=#F5F1E8:t=fill,"
        "drawbox=x=40:y=1280:w=1000:h=100:color=#F5F1E8:t=fill,"
        "drawbox=x=560:y=240:w=460:h=590:color=#141414:t=fill,"
        "drawbox=x=548:y=228:w=460:h=590:color=#FFFFFF:t=fill[bg];"
        "[1:v]crop=1080:1270:0:340,scale=430:560[card];"
        f"[bg][card]overlay=563:243,drawbox=x=548:y=228:w=460:h=590:color=#141414:t=5,"
        f"drawtext=fontfile={FONT_BOLD}:text='{outro_title}':fontcolor=#E0632A:fontsize=40:x=(w-text_w)/2:y=1315"
    )
    _run(["ffmpeg", "-y", "-i", str(outro_tpl), "-i", str(hero_jpg), "-filter_complex", outro_fc, "-frames:v", "1", str(outro_png)])

    outro_mp4 = work / "outro.mp4"
    _run([
        "ffmpeg", "-y", "-loop", "1", "-i", str(outro_png),
        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100", "-t", "3.2",
        "-vf", "fps=24,setsar=1,format=yuv420p", "-c:v", "libx264", "-crf", "18", "-preset", "fast",
        "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
        "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k", str(outro_mp4),
    ])

    _run([
        "ffmpeg", "-y", "-i", str(edited_main), "-i", str(outro_mp4),
        "-filter_complex", "[0:v]setsar=1[v0];[1:v]setsar=1[v1];[v0][0:a][v1][1:a]concat=n=2:v=1:a=1[v][a]",
        "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-crf", "18", "-preset", "fast",
        "-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
        "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k", "-movflags", "+faststart", str(final_mp4),
    ])

    final_dur = _probe_duration(final_mp4)
    for idx, t in enumerate([1.2, max(1.5, total_dur * 0.35), max(2.0, total_dur * 0.75), max(2.5, final_dur - 1.5)], start=1):
        _run(["ffmpeg", "-y", "-ss", f"{t:.2f}", "-i", str(final_mp4), "-vframes", "1", "-q:v", "2", str(work / f"verify_{idx}.jpg")])

    print(json.dumps({"output": str(final_mp4), "duration_s": round(final_dur, 2), "verify_dir": str(work)}))
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    if args.bisync:
        _run(["bash", str(REPO_ROOT / "scripts/gdrive_sync.sh")])
        return 0
    local_slug = AI_BRANDING_VIDEO / args.slug
    if not local_slug.exists():
        raise FileNotFoundError(f"Local slug directory not found: {local_slug}")
    remote_slug = f"gdrive:video/{args.slug}"
    _run([str(RCLONE_BIN), "copy", str(local_slug), remote_slug, "--transfers", "16"])
    _run([str(RCLONE_BIN), "lsl", remote_slug])
    return 0


def load_env_key(env_path: Path, key: str) -> str:
    """Load key from os.environ or a dotenv file without printing secret values."""
    if os.environ.get(key):
        return os.environ[key].strip()
    if env_path.exists():
        for raw in env_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if k.strip() == key:
                    return v.strip().strip('"').strip("'")
    raise RuntimeError(f"Missing {key} in environment or {env_path}")


def extract_caption_text(raw: str) -> str:
    """Extract body after '**Caption:**' up to '---' if markdown-formatted, else return stripped text."""
    if "**Caption:**" in raw:
        body = raw.split("**Caption:**", 1)[1]
        if "\n---" in body:
            body = body.split("\n---", 1)[0]
        return body.strip()
    return raw.strip()


def build_postiz_payload(
    integration_id: str,
    platform: str,
    caption: str,
    media_id: str,
    media_path: str,
    schedule: str | None = None,
) -> dict:
    """Build Postiz /posts JSON payload for immediate or scheduled publishing."""
    post_date = schedule or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {
        "type": "schedule" if schedule else "now",
        "date": post_date,
        "shortLink": False,
        "tags": [],
        "posts": [{
            "integration": {"id": integration_id},
            "value": [{"content": caption, "image": [{"id": media_id, "path": media_path}]}],
            "settings": {"__type": platform},
        }],
    }


def cmd_publish(args: argparse.Namespace) -> int:
    key = load_env_key(Path(args.env_file), "POSTIZ_API_KEY")
    base_url = args.postiz_url.rstrip("/")

    req = urllib.request.Request(
        f"{base_url}/integrations",
        headers={"Authorization": key, "User-Agent": "curl/8.5"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            integrations = json.loads(r.read().decode())
    except (urllib.error.HTTPError, urllib.error.URLError) as exc:
        print(
            f"Postiz API unreachable ({exc}). Recover production stack with:\n"
            "  cd /home/vinh/computer-science/social-content/tools/postiz-app && "
            "docker compose -f docker-compose.yaml -f ../../local/postiz-app/docker-compose.override.yaml up -d",
            file=sys.stderr,
        )
        return 1

    match = None
    for item in integrations:
        if args.integration_id and item.get("id") == args.integration_id:
            match = item
            break
        if not args.integration_id and item.get("identifier") == args.platform:
            match = item
            break
    if not match:
        raise RuntimeError(f"No Postiz integration found for platform={args.platform!r} id={args.integration_id!r}")

    if args.caption_file:
        caption = extract_caption_text(Path(args.caption_file).read_text(encoding="utf-8"))
    elif args.caption:
        caption = args.caption.strip()
    else:
        raise RuntimeError("Provide either --caption-file or --caption")

    if not args.media_url and not args.video:
        raise RuntimeError("Provide either a local video path or --media-url (public Google Drive link)")

    video_path = Path(args.video) if args.video else None
    if video_path and not args.media_url and not video_path.exists():
        raise FileNotFoundError(f"Video not found: {video_path}")

    is_local_postiz = "localhost" in base_url or "127.0.0.1" in base_url
    if not args.media_url and not is_local_postiz:
        raise RuntimeError(
            f"Refusing binary upload to remote Postiz ({base_url}). "
            "Use --postiz-url http://localhost:4007/api/public/v1 or pass --media-url <public gdrive link>."
        )

    if args.dry_run:
        sample = build_postiz_payload(match["id"], args.platform, caption, "<media_id>", args.media_url or "<media_path>", args.schedule)
        print(json.dumps({
            "dry_run": True,
            "integration_id": match["id"],
            "integration_name": match.get("name"),
            "postiz_url": base_url,
            "video": str(video_path) if video_path else None,
            "media_url": args.media_url,
            "caption_preview": caption[:140],
            "payload_sample": sample,
        }, ensure_ascii=False, indent=2))
        return 0

    if args.media_url:
        up_req = urllib.request.Request(
            f"{base_url}/upload-from-url",
            data=json.dumps({"url": args.media_url}).encode(),
            headers={"Authorization": key, "Content-Type": "application/json", "User-Agent": "curl/8.5"},
            method="POST",
        )
        with urllib.request.urlopen(up_req, timeout=60) as r:
            up_data = json.loads(r.read().decode())
    else:
        up = _run(
            [
                "curl", "-sS", "-X", "POST", f"{base_url}/upload",
                "-H", f"Authorization: {key}", "-H", "User-Agent: curl/8.5",
                "-F", f"file=@{video_path}",
            ],
            capture=True,
        )
        up_data = json.loads(up.stdout)
    media_url = up_data["path"]
    if "localhost" in media_url or not media_url.startswith("https://"):
        print(f"WARNING: non-HTTPS media URL returned: {media_url}", file=sys.stderr)

    payload = build_postiz_payload(match["id"], args.platform, caption, up_data["id"], media_url, args.schedule)
    post_req = urllib.request.Request(
        f"{base_url}/posts",
        data=json.dumps(payload).encode(),
        headers={"Authorization": key, "Content-Type": "application/json", "User-Agent": "curl/8.5"},
        method="POST",
    )
    with urllib.request.urlopen(post_req, timeout=30) as r:
        res = json.loads(r.read().decode())
    post_id = res[0]["postId"] if isinstance(res, list) and res else res.get("postId", "")
    preview_root = base_url.split("/api/")[0]
    print(json.dumps({
        "post_id": post_id,
        "integration_id": match["id"],
        "integration_name": match.get("name"),
        "preview_url": f"{preview_root}/p/{post_id}?share=true",
        "media_url": media_url,
    }, ensure_ascii=False, indent=2))
    return 0


def run_check() -> int:
    sample_rows = [
        ["Video #1 — 2026-12-12 | Test | 1,100,000 views"],
        ["Video URL", "Views", "Outlier Ratio", "Duration (s)", "Comments Scored", "Avg Intensity (0-3)", "Top Emotion", "Top Emotion Freq (%)", "Top Emotion Intensity", "Main Subject"],
        ["https://fb.com/1", "1100000", "1381.9", "24.6", "100", "1.5", "Anger / Mockery", "40", "1.71", "Phạm Hy Hiếu"],
        ["Emotion Intensity × Frequency"],
        ["Emotion", "Frequency (Count)", "Frequency (%)", "Avg Intensity (0-3)", "Peak Intensity", "Power (Freq×Int)"],
        ["Anger / Mockery", "40", "40", "1.71", "2.73", "6.84"],
        ["Rising Search Demand (Next-Video Signals for: Phạm Hy Hiếu)"],
        ["Signal Type", "Query / Topic", "Growth / Detail"],
        ["Rising Query", "elon musk", "254,600% growth"],
        ["Rising Topic", "Elon Musk", "303,350% growth"],
        ["Autocomplete", "phạm hy hiếu elon musk", "Live Google suggestion"],
        ["Top High-Intensity Comments"],
        ["Emotion", "Intensity (0-3)", "Likes", "Replies", "Heat", "Author", "Comment Text"],
        ["Anger / Mockery", "2.73", "4", "5", "1.25", "User", "Xưng danh với Elon"],
    ]
    parsed = parse_reactions_rows(sample_rows)
    assert len(parsed["videos"]) == 1 and parsed["videos"][0]["top_emotion"] == "Anger / Mockery"
    assert len(parsed["rising_queries"]) == 1 and parsed["rising_topics"][0]["topic"] == "Elon Musk"
    assert parsed["autocomplete"] == ["phạm hy hiếu elon musk"]

    srt = "1\n00:00:01,000 --> 00:00:02,000\nline a\n\n2\n00:00:02,000 --> 00:00:03,000\nline a\n\n3\n00:00:03,000 --> 00:00:04,000\nLàm với Elon Musk rất áp lực\n"
    entries = dedupe_srt(srt)
    assert len(entries) == 2
    hits = mine_srt_hits(entries, ["elon musk"], 5)
    assert len(hits) == 1 and hits[0]["time"] == "00:00:03"

    cfg = build_effects_config(
        {"header_title": "H", "header_subtitle": "S", "subtitles": [{"start": 0, "end": 1, "text": "HI"}]},
        Path("base.mp4"), Path("out.mp4"), Path("bgm.mp3"), [5.0, 10.0], 10.0,
    )
    types = [e["type"] for e in cfg["effects"]]
    assert "punch_zoom" in types and "transition" in types and "subtitles" in types
    flashes = [e for e in cfg["effects"] if e["type"] == "transition" and e["kind"] == "flash"]
    assert len(flashes) == 1 and flashes[0]["time"] == 5.0

    md_cap = "# Title\n\n**Caption:**\nLine 1\nLine 2\n\n---\n- **Postiz Post ID:** `abc`\n"
    assert extract_caption_text(md_cap) == "Line 1\nLine 2"
    assert extract_caption_text("  Plain caption  ") == "Plain caption"

    p_now = build_postiz_payload("int1", "facebook", "Hello", "m1", "https://ex/v.mp4")
    assert p_now["type"] == "now" and p_now["posts"][0]["settings"]["__type"] == "facebook"
    p_sched = build_postiz_payload("int1", "facebook", "Hello", "m1", "https://ex/v.mp4", "2026-12-20T10:00:00.000Z")
    assert p_sched["type"] == "schedule" and p_sched["date"] == "2026-12-20T10:00:00.000Z"

    os.environ["_CLIP_TEST_KEY"] = "secret123"
    assert load_env_key(Path("nonexistent.env"), "_CLIP_TEST_KEY") == "secret123"
    del os.environ["_CLIP_TEST_KEY"]

    print("clip_pipeline --check: ALL PASSED")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="GSheet Reactions -> SRT brief -> Video build -> GDrive sync")
    parser.add_argument("--check", action="store_true", help="Run fast self-test assertions")
    sub = parser.add_subparsers(dest="cmd")

    p_brief = sub.add_parser("brief", help="Fetch GSheet Reactions + mine local .vi.srt files")
    p_brief.add_argument("--source-dir", required=True, help="Directory containing *.vi.srt files")
    p_brief.add_argument("--spreadsheet-id", default=DEFAULT_SPREADSHEET_ID)
    p_brief.add_argument("--sheet", default="Reactions")
    p_brief.add_argument("--top-k", type=int, default=10)
    p_brief.add_argument("--out", help="Optional output JSON path")

    p_build = sub.add_parser("build", help="Render portrait video + outro from spec JSON")
    p_build.add_argument("spec", help="Path to build spec JSON")

    p_sync = sub.add_parser("sync", help="Upload rendered slug to gdrive:video/<slug>")
    p_sync.add_argument("slug", help="Video slug under local/AI Branding/video/")
    p_sync.add_argument("--bisync", action="store_true", help="Run full gdrive_sync.sh bisync instead of fast copy")

    p_pub = sub.add_parser("publish", help="Publish post via local Postiz API or public --media-url")
    p_pub.add_argument("video", nargs="?", help="Local .mp4 path (local Postiz only)")
    p_pub.add_argument("--media-url", help="Public video URL (e.g. Google Drive direct download link) ingested via /upload-from-url")
    p_pub.add_argument("--caption-file", help="Path to markdown or plain caption file")
    p_pub.add_argument("--caption", help="Inline caption text")
    p_pub.add_argument("--platform", default="facebook", help="Integration identifier (default: facebook)")
    p_pub.add_argument("--integration-id", help="Explicit Postiz integration ID")
    p_pub.add_argument("--schedule", help="Optional UTC ISO8601 schedule timestamp")
    p_pub.add_argument("--postiz-url", default=DEFAULT_POSTIZ_URL)
    p_pub.add_argument("--env-file", default=str(DEFAULT_ENV_FILE))
    p_pub.add_argument("--dry-run", action="store_true", help="Preflight integrations and print payload without posting")

    args = parser.parse_args()
    if args.check:
        return run_check()
    if args.cmd == "brief":
        return cmd_brief(args)
    if args.cmd == "build":
        return cmd_build(args)
    if args.cmd == "sync":
        return cmd_sync(args)
    if args.cmd == "publish":
        return cmd_publish(args)
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
