"""Facade re-exporting platform-agnostic video download and retention helpers from collect.media."""

from loop.viral_analyzer.collect.media import (
    MANIFEST_FILENAME,
    _download_reel_video,
    _extract_video_frames,
    _manifest_lock,
    download_video_stream,
    get_manifest_path,
    load_manifest,
    purge_expired_videos,
    register_video,
    save_manifest,
)

__all__ = [
    "MANIFEST_FILENAME",
    "_download_reel_video",
    "_extract_video_frames",
    "_manifest_lock",
    "download_video_stream",
    "get_manifest_path",
    "load_manifest",
    "purge_expired_videos",
    "register_video",
    "save_manifest",
]
