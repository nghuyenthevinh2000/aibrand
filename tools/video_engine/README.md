# Centralized Video Engine (`tools/video_engine`)

Unified CLI: `python -m tools.video_engine <group> ...`

| Group | Directory | Purpose | Example |
|---|---|---|---|
| `brand` | `brand/` | Validate & enforce brand rules on edit/generation configs | `python -m tools.video_engine brand validate brand.json` |
| `motion` | `motion_library/` | JSON templates (`templates/`) + Opus Motion catalog | `python -m tools.video_engine motion list` |
| `edit` | `edit/` | Stackable JSON effects, BT.709 normalize, lighting, lip-sync, surface/watermark | `python -m tools.video_engine edit effects --check` |
| `sound` | `sound/` | ElevenLabs `eleven_v3` TTS, voice clone, music, SFX, local music picker | `python -m tools.video_engine sound pick --query slowed` |
| `analyze` | `analyze/` | `ffprobe`, Gemini reference reel analysis, `rea-video` | `python -m tools.video_engine analyze probe in.mp4` |
| `generate` | `generate/` | Google `gemini-omni-1.2-flash` multi-scene generation | `python -m tools.video_engine generate prompt cfg.json` |
