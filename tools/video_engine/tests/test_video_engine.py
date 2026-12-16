"""Unit tests for the centralized tools.video_engine package."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools.video_engine import REPO_ROOT
from tools.video_engine.analyze.reel import probe_video
from tools.video_engine.brand import (
    DEFAULT_NEGATIVE_CONSTRAINTS,
    enforce_edit_config,
    enforce_generation_config,
    load_brand_config,
    validate_brand_config,
)
from tools.video_engine.edit.effect_editor import build_filtergraph
from tools.video_engine.generate.omni import DEFAULT_VIDEO_MODEL, build_prompt
from tools.video_engine.motion_library import list_templates, load_template
from tools.video_engine.sound.elevenlabs import clone_voice, synthesize_sfx
from tools.video_engine.sound.library import DEFAULT_MUSIC_DIR, list_tracks, pick_track


class TestBrand(unittest.TestCase):
    def test_validate_rejects_bad_hex_and_non_eleven_v3(self) -> None:
        errors = validate_brand_config({
            "width": 1080,
            "height": 1920,
            "theme": {"accent": "#ZZZZZZ"},
            "voice": {"provider": "elevenlabs", "model_id": "eleven_turbo_v2"},
        })
        self.assertEqual(len(errors), 2)

    def test_load_brand_json_normalizes_design_system(self) -> None:
        brand = load_brand_config(REPO_ROOT / "brand.json")
        self.assertIn("theme", brand)
        self.assertEqual(validate_brand_config(brand), [])

    def test_enforce_edit_and_generation_config(self) -> None:
        brand = {
            "width": 1080,
            "height": 1920,
            "fps": 30,
            "theme": {"bg": "#F4F2EE", "accent": "#63F2F7"},
            "voice": {"provider": "elevenlabs", "model_id": "eleven_v3", "voice_id": "voice_123"},
            "style_prompt": "Clean editorial lighting",
        }
        edited = enforce_edit_config({"width": 720, "effects": []}, brand)
        self.assertEqual(edited["width"], 1080)
        self.assertEqual(edited["voice_id"], "voice_123")

        gen = enforce_generation_config({"slug": "demo", "scenes": []}, brand)
        self.assertEqual(gen["video_model"], "gemini-omni-1.2-flash")
        self.assertEqual(gen["aspect_ratio"], "9:16")
        self.assertEqual(gen["voice_id"], "voice_123")
        self.assertIn(DEFAULT_NEGATIVE_CONSTRAINTS, gen["negative_constraints"])


class TestMotionLibrary(unittest.TestCase):
    def test_list_and_load_templates_with_brand(self) -> None:
        builtin = list_templates(include_opus=False)
        names = {t["name"] for t in builtin}
        self.assertIn("nas-daily-review", names)
        self.assertIn("kinetic-explainer", names)
        self.assertGreaterEqual(len(builtin), 8)

        with_opus = list_templates(include_opus=True)
        self.assertGreater(len(with_opus), len(builtin))

        brand = {"width": 1080, "height": 1920, "fps": 60, "voice": {"provider": "elevenlabs", "model_id": "eleven_v3", "voice_id": "v_brand"}}
        loaded = load_template("nas-daily-review", brand=brand)
        self.assertEqual(loaded["fps"], 60)
        self.assertEqual(loaded["voice"]["voice_id"], "v_brand")


class TestSound(unittest.TestCase):
    def test_music_library_temp_dir_and_local_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "Phonk - Slowed.mp3").write_bytes(b"a")
            (d / "Ambient Calm.wav").write_bytes(b"b")
            self.assertEqual(len(list_tracks(d)), 2)
            picked = pick_track(d, query="slowed", seed=42)
            self.assertEqual(picked.name, "Phonk - Slowed.mp3")

        if DEFAULT_MUSIC_DIR.is_dir():
            tracks = list_tracks(DEFAULT_MUSIC_DIR, query="slowed")
            self.assertGreater(len(tracks), 0)
            picked = pick_track(DEFAULT_MUSIC_DIR, query="slowed", seed=7)
            self.assertTrue(picked.is_file())

    def test_synthesize_sfx_and_clone_voice_mocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sample = tmp / "sample.mp3"
            sample.write_bytes(b"ID3test")
            meta_out = tmp / "voice_meta.json"

            class _Resp(io.BytesIO):
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False

            with mock.patch.dict("os.environ", {"ELEVENLABS_API_KEY": "test-key"}):
                with mock.patch("urllib.request.urlopen", return_value=_Resp(b"mp3data")) as m_open:
                    sfx_path = synthesize_sfx("whoosh", tmp, duration_seconds=1.2)
                    self.assertTrue(sfx_path.is_file())
                    req = m_open.call_args[0][0]
                    self.assertIn("/v1/sound-generation", req.full_url)

                with mock.patch(
                    "urllib.request.urlopen",
                    return_value=_Resp(json.dumps({"voice_id": "cloned_1"}).encode("utf-8")),
                ) as m_clone:
                    meta = clone_voice("TestVoice", [sample], meta_out=meta_out)
                    self.assertEqual(meta["voice_id"], "cloned_1")
                    self.assertTrue(meta_out.is_file())
                    req = m_clone.call_args[0][0]
                    self.assertIn("/v1/voices/add", req.full_url)


class TestEditAnalyzeGenerate(unittest.TestCase):
    def test_effect_editor_resolves_library_bgm(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "in.mp4").write_bytes(b"")
            track = tmp / "Phonk - Slowed.mp3"
            track.write_bytes(b"mp3")
            with mock.patch("tools.video_engine.edit.effect_editor.pick_track", return_value=track):
                inputs, fg = build_filtergraph(
                    {
                        "input_video": str(tmp / "in.mp4"),
                        "output_video": str(tmp / "out.mp4"),
                        "effects": [{"type": "bgm", "library_query": "slowed"}],
                    },
                    {"duration": 3.0, "width": 720, "height": 1280, "has_audio": True},
                    tmp,
                    tmp,
                )
            self.assertIn(str(track), inputs)
            self.assertIn("amix=", fg)

    def test_probe_video_missing_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            probe_video("/tmp/definitely_missing_video_12345.mp4")

    def test_generate_prompt_includes_negative_constraints(self) -> None:
        self.assertEqual(DEFAULT_VIDEO_MODEL, "gemini-omni-1.2-flash")
        prompt = build_prompt(
            {
                "camera": "eye-level",
                "environment": "studio",
                "subject_first_scene": "creator",
                "subject_continuation": "creator",
                "negative_constraints": DEFAULT_NEGATIVE_CONSTRAINTS,
            },
            {"actions": ["speak"], "clauses": ["xin chào"]},
            is_first_scene=True,
        )
        self.assertIn("[NEGATIVE CONSTRAINTS]", prompt)
        self.assertIn("no watermarks", prompt)

    def test_unified_cli_help(self) -> None:
        env = {"PYTHONPATH": str(REPO_ROOT), "PATH": "/usr/bin:/bin"}
        for args in (
            ["--help"],
            ["brand", "--help"],
            ["motion", "--help"],
            ["edit", "--help"],
            ["sound", "--help"],
            ["analyze", "--help"],
            ["generate", "--help"],
        ):
            res = subprocess.run(
                [sys.executable, "-m", "tools.video_engine", *args],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, f"CLI failed for {args}: {res.stderr}")


if __name__ == "__main__":
    unittest.main()
