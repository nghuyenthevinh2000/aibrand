"""Sound module: ElevenLabs voice/music/SFX synthesis, voice cloning, and music library."""

from .elevenlabs import (
    clone_voice,
    run_self_check,
    synthesize_eleven_v3,
    synthesize_music,
    synthesize_sfx,
)
from .library import (
    AUDIO_EXTS,
    DEFAULT_MUSIC_DIR,
    find_loudest_window,
    list_tracks,
    pick_track,
    resolve_music_dir,
)

__all__ = [
    "AUDIO_EXTS",
    "DEFAULT_MUSIC_DIR",
    "clone_voice",
    "find_loudest_window",
    "list_tracks",
    "pick_track",
    "resolve_music_dir",
    "run_self_check",
    "synthesize_eleven_v3",
    "synthesize_music",
    "synthesize_sfx",
]
