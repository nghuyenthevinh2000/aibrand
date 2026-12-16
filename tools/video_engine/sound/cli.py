"""CLI for `python -m tools.video_engine sound`."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Sequence

from .elevenlabs import (
    clone_voice,
    run_self_check,
    synthesize_eleven_v3,
    synthesize_music,
    synthesize_sfx,
)
from .library import find_loudest_window, list_tracks, pick_track

DOWNLOAD_SCRIPT = Path(__file__).resolve().parent / "download_music.sh"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="video_engine sound", description="Sound, voice cloning, and music tools")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_tts = sub.add_parser("tts", help="Synthesize ElevenLabs eleven_v3 TTS with timestamps")
    p_tts.add_argument("--voice-id", required=True)
    p_tts.add_argument("--text", required=True)
    p_tts.add_argument("--work-dir", type=Path, default=Path("."))

    p_clone = sub.add_parser("clone", help="Instant voice clone via ElevenLabs")
    p_clone.add_argument("--name", required=True)
    p_clone.add_argument("--samples", nargs="+", type=Path, required=True)
    p_clone.add_argument("--description", default="")
    p_clone.add_argument("--meta-out", type=Path, default=None)

    p_music = sub.add_parser("music", help="Generate music via ElevenLabs /v1/music")
    p_music.add_argument("--prompt", required=True)
    p_music.add_argument("--duration-ms", type=int, default=21000)
    p_music.add_argument("--allow-vocals", action="store_true")
    p_music.add_argument("--model", default=None)
    p_music.add_argument("--out-name", default="bgm_music.mp3")
    p_music.add_argument("--work-dir", type=Path, default=Path("."))

    p_sfx = sub.add_parser("sfx", help="Generate sound effect via ElevenLabs /v1/sound-generation")
    p_sfx.add_argument("--prompt", required=True)
    p_sfx.add_argument("--duration", type=float, default=None)
    p_sfx.add_argument("--influence", type=float, default=0.3)
    p_sfx.add_argument("--out-name", default="sfx.mp3")
    p_sfx.add_argument("--work-dir", type=Path, default=Path("."))

    p_list = sub.add_parser("list", help="List tracks in the local music library")
    p_list.add_argument("--dir", type=Path, default=None)
    p_list.add_argument("--query", default="")

    p_pick = sub.add_parser("pick", help="Pick a track from the local music library")
    p_pick.add_argument("--dir", type=Path, default=None)
    p_pick.add_argument("--query", default="")
    p_pick.add_argument("--seed", type=int, default=None)
    p_pick.add_argument("--loudest-window", type=float, default=0.0, help="If >0, scan loudest N-sec drop")

    p_dl = sub.add_parser("download", help="Download music via spotDL")
    p_dl.add_argument("out_dir", type=Path)
    p_dl.add_argument("queries", nargs="+")

    sub.add_parser("check", help="Run fast sound self-check")

    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.cmd == "tts":
        mp3_path, align_path = synthesize_eleven_v3(args.voice_id, [args.text], args.work_dir)
        print(f"Saved: {mp3_path} and {align_path}")
        return 0
    if args.cmd == "clone":
        meta = clone_voice(args.name, args.samples, description=args.description, meta_out=args.meta_out)
        print(json.dumps(meta, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "music":
        out = synthesize_music(
            args.prompt,
            args.work_dir,
            duration_ms=args.duration_ms,
            instrumental=not args.allow_vocals,
            model_id=args.model,
            filename=args.out_name,
        )
        print(f"Saved: {out}")
        return 0
    if args.cmd == "sfx":
        out = synthesize_sfx(
            args.prompt,
            args.work_dir,
            duration_seconds=args.duration,
            prompt_influence=args.influence,
            filename=args.out_name,
        )
        print(f"Saved: {out}")
        return 0
    if args.cmd == "list":
        for track in list_tracks(args.dir, query=args.query):
            print(track)
        return 0
    if args.cmd == "pick":
        track = pick_track(args.dir, query=args.query, seed=args.seed)
        if args.loudest_window > 0:
            start, db = find_loudest_window(track, window_sec=args.loudest_window)
            print(json.dumps({"path": str(track), "start_sec": start, "mean_volume_db": db}))
        else:
            print(track)
        return 0
    if args.cmd == "download":
        subprocess.run(["bash", str(DOWNLOAD_SCRIPT), str(args.out_dir), *args.queries], check=True)
        return 0
    if args.cmd == "check":
        run_self_check()
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
