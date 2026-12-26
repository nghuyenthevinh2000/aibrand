---
name: video-editing
description: "Create, analyze, and edit videos using the centralized tools/video_engine CLI (`uv run python -m tools.video_engine <group>`): brand validation, motion/template library, ElevenLabs eleven_v3 sound & music, Gemini reel analysis, multi-scene generation, stackable JSON effects, BT.709 normalization, lighting/lip-sync, and surface/watermark processing. Use yt-dlp for downloading online source media and ffmpeg/HyperFrames for rendering."
---

# Video editing

## Tool selection

| Requirement | Instruction |
|---|---|
| Primary tool | Use `tools/video_engine` (`uv run python -m tools.video_engine <group>`) for all supported operations; do not recreate its TTS, normalization, lighting, lip-sync, effect, or surface/watermark pipelines in ad-hoc scripts. |
| Source of truth | Read `tools/video_engine/README.md` and `uv run python -m tools.video_engine <group> --help` before choosing parameters. |
| Environment | Run from repository root via `uv run python` (OpenCV, Pillow, ElevenLabs, Google GenAI, ffmpeg, ffprobe). Store keys in `.env` or `local/deployment-service/.env`. |
| Video download | Use `uv run yt-dlp` to download source videos from URLs (Facebook, TikTok, YouTube, Instagram, X). |
| Music & sound (`sound`) | Use `uv run python -m tools.video_engine sound` (`tts`, `clone`, `music`, `sfx`, `list`, `pick`, `download` via `tools/video_engine/sound/download_music.sh`). |
| Long-form video clipping | For turning long-form interviews/podcasts into 20–30s vertical aura-maxxing clips, follow `workflows/long-form-clipping.md`. |
| Video translation & subtitle overlay | For translating foreign on-screen subtitles into Vietnamese, follow `workflows/vietnamese-video-translation.md`. |
| Reel talking head & voice cloning | For downloading social reels, extracting clean talking head assets, and provisioning ElevenLabs instant voice cloning, follow `workflows/reel-talking-head-voice-extraction.md`. |
| Avatar UGC video synthesis | Use `uv run python -m tools.video_engine generate` (`run`, `prompt`, `check`) alongside `sound tts`, `edit lip-sync`, `edit lighting`, and `edit normalize`, following `workflows/avatar-ugc-synthesis.md`. |
| Long-form multi-clip UGC & reference edit replication | Use `uv run python -m tools.video_engine edit effects <config.json>` per `workflows/ugc-effect-editing-workflow.md` and `workflows/reference-edit-replication.md`. |
| App feature & information reels | Follow `workflows/app-feature-showcase-reel.md` and `workflows/information-reel.md`. |
| Code-generated animation reels | For 2D/3D code-generated vertical animation reels (using shared `kit/`), follow `workflows/<name>/SKILL.md` (`breakdown`, `dan-koe`, `graph`, `kurzgesagt`, `low-poly`, `map-route`, `minecraft`, `minimalistic-graphics`, `stick-figure`, `zach-3d-films`, `zach-d-films`). |
| Reference video reverse-engineering | Use `uv run python -m tools.video_engine analyze rea ...` (wraps `tools/video_engine/analyze/rea-video`), following `workflows/rea-video-reverse-engineering.md`. |
| Thumbnail creation | Follow `workflows/thumbnail-creation.md`. |
| Fallback | For unsupported operations, read `references/ffmpeg-compositing.md` relative to this skill. Use a repository-local workspace under `local/` instead of `/tmp`. |

## Commands

| Task | Command from repository root |
|---|---|
| Inspect engine groups | `uv run python -m tools.video_engine --help` |
| Validate / apply brand | `uv run python -m tools.video_engine brand validate brand.json` / `brand apply <BRAND> <CFG>` |
| List / show / resolve templates | `uv run python -m tools.video_engine motion list` / `motion show <NAME>` / `motion resolve <NAME> --brand brand.json` |
| Probe or analyze reference reel | `uv run python -m tools.video_engine analyze probe <MP4>` / `analyze reel "<URL_OR_MP4>"` |
| Reverse-engineer via `rea-video` | `uv run python -m tools.video_engine analyze rea decompose <MP4> -o <OUT_DIR> --lang en` |
| Synthesize ElevenLabs `eleven_v3` TTS | `uv run python -m tools.video_engine sound tts --voice-id <ID> --text "<TEXT>" --work-dir <DIR>` |
| Pick or download BGM | `uv run python -m tools.video_engine sound pick --query <QUERY>` / `sound download <OUT_DIR> <QUERY_OR_URL>` |
| Render multi-scene AI video | `uv run python -m tools.video_engine generate run <CONFIG.json>` (`generate check` for self-test) |
| Apply stackable JSON effects & captions | `uv run python -m tools.video_engine edit effects <EFFECTS_CONFIG.json>` (`--check` for self-test) |
| Harmonize lighting across scenes | `uv run python -m tools.video_engine edit lighting --config <CONFIG.json>` (`--check` for self-test) |
| Track lip movement & clause bounds | `uv run python -m tools.video_engine edit lip-sync --config <CONFIG.json>` |
| Surface texture & watermark tools | `uv run python -m tools.video_engine edit surface doctor` (or `proxy`, `corners`, `run`, `video`, `watermark`) |
| Normalize video for social (BT.709) | `uv run python -m tools.video_engine edit normalize <INPUT.mp4> <OUTPUT.mp4>` |
| Convert video for VS Code preview (H.264 Baseline + MP3) | `uv run python tools/video_engine/conversion/vs_code_mp4.py <INPUT.mp4> [-o <OUTPUT.mp4>]` |
| Download video from URL | `uv run yt-dlp -o "<OUT_PATH>" -f "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best" "<URL>"` |

## Workflow

| Stage | Required action |
|---|---|
| Inspect | Confirm input paths, duration, frame rate, dimensions, and audio presence via `analyze probe`. |
| Verify captured resources | Visually inspect every captured web screenshot or downloaded image with `read_file` before rendering. |
| Plan | Resolve template/brand via `motion resolve` and `brand validate`. Keep each trial in a separate directory under `local/`. |
| Verify structure (wireframe) | Before editing or rendering a new video, verify the `1080x1920` band split, beat sequence, and safe zones in `references/wireframe_preview.html` + `wireframe_preview.json` (`node references/preview.js`, see `references/WIREFRAME_README.md`). |
| Render & Post | Render via HyperFrames (`npx --yes hyperframes render`) or `generate run`, apply `edit effects`, and finalize with `edit normalize`. |
| Verify | Probe the encoded MP4 (`analyze probe`) and inspect representative frames with `read_file` across all canvas zones. |
| Template file (mandatory) | Every final video folder **must** live under `local/AI Branding/video/<page_or_slug>/` with `final.mp4`, `template.json`, and `caption.md` (never `work/` or temp files), and sync via `bash scripts/gdrive_sync.sh`. |
| Social caption hygiene (mandatory) | Write `caption.md` and every published social caption as **plain text only** — NEVER include Markdown (`**bold**`, `*italic*`, `__underline__`, `` `code` ``, `# Heading`, `[label](url)`) or em/en dashes (`—`, `–`, which read as AI-generated). Facebook/Instagram/TikTok render literal asterisks. Use `•` bullets, commas/periods, emojis, and line breaks instead, and assert none of those tokens remain before posting. |

## Parameters and limits

| Area | Guidance |
|---|---|
| Avatar UGC prompt hygiene | Never include platform brand names ('TikTok', 'Instagram', 'Reels') in visual style prompts. Always specify clean raw footage with explicit negative constraints: 'no watermarks, no logos, no text overlays, no usernames'. Follow `workflows/avatar-ugc-synthesis.md`. |
| Voice synthesis & lip-sync | **MANDATORY VOICEOVER POLICY:** Always use ElevenLabs (`eleven_v3`) via `tools/video_engine/sound/elevenlabs.py` (`model_id="eleven_v3"`, `output_format="mp3_44100_128"`). Never use Gemini TTS, Kokoro, or any non-ElevenLabs TTS provider. |
| Effect editing YAGNI & UI hygiene | Never inject unrequested decorative overlays (progress bars, footer lines, colored accent strips, border boxes). Every decorative feature must be strictly opt-in (`enabled: False` by default). Follow `workflows/ugc-effect-editing-workflow.md`. |
| Edge-to-edge frame verification | Post-render frame inspection must audit frame `0` (thumbnail — never black/empty; render hero title/subject at `opacity: 1` from `t=0.0`, no fade-in from black) plus all four canvas zones: top safe zone (`y=0..150`), bottom player zone (`y=1100..1280`), and lateral margins (`x=0..100` and `x=620..720`) for zero clipping and zero dark-on-dark contrast failures. |
| HyperFrames media timing | Every `<video>` in a HyperFrames composition must declare `data-start` and `data-duration` and must not be sought via `video.currentTime` in JS; root wrapper must declare `data-composition-id` and `data-duration`. |
| Playwright screenshot capture | When `npx playwright screenshot` lacks its bundled browser binary, pass `--channel=chrome` to use the installed Google Chrome. |
| Jargon-free copy & brand prominence | Avoid technical/creator jargon (e.g., Three.js, Canvas, Vox, Kurzgesagt, API, CLI) in spoken scripts and overlays; use plain everyday language for the target audience. Whenever a technical or niche term must appear, pair it directly with a clear visual (image or animation) illustrating what it means. Make the channel/brand name large and prominent at the top to capture viewer attention immediately. |
