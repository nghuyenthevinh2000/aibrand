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
from tools.video_engine.generate import generation, omni, wan
from tools.video_engine.generate.generation import DEFAULT_VIDEO_MODEL, build_prompt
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

    def test_wan_base_url_resolution(self) -> None:
        with mock.patch("tools.video_engine.generate.wan.load_env"):
            with mock.patch.dict(
                "os.environ",
                {"QWEN_OPENAI_COMPATIBLE_ENDPOINT": "https://token-plan.maas.qwencloudapi.com/compatible-mode/v1"},
                clear=True,
            ):
                self.assertEqual(wan.resolve_wan_base_url(), "https://token-plan.maas.qwencloudapi.com/api/v1")

            with mock.patch.dict(
                "os.environ",
                {
                    "QWEN_VIDEO_ENDPOINT": "https://custom.example.com/api/v1/",
                    "QWEN_OPENAI_COMPATIBLE_ENDPOINT": "https://token-plan.maas.qwencloudapi.com/compatible-mode/v1",
                },
                clear=True,
            ):
                self.assertEqual(wan.resolve_wan_base_url(), "https://custom.example.com/api/v1")

    def test_wan_generate_scene_video_reference_and_first_frame(self) -> None:
        class _Resp(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ref_img = tmp / "face.png"
            ref_img.write_bytes(b"\x89PNG\r\n\x1a\n")
            first_img = tmp / "first.jpg"
            first_img.write_bytes(b"\xff\xd8\xff\xe0")
            out_ref = tmp / "out_ref.mp4"
            out_i2v = tmp / "out_i2v.mp4"

            seen_requests = []

            def _fake_urlopen(req, timeout=60.0):
                url = req.full_url if hasattr(req, "full_url") else str(req)
                seen_requests.append((url, dict(getattr(req, "headers", {})), getattr(req, "data", None)))
                if url.endswith("/video-synthesis"):
                    return _Resp(json.dumps({"output": {"task_id": "t_123", "task_status": "PENDING"}}).encode())
                if url.endswith("/tasks/t_123"):
                    # First poll RUNNING, second poll SUCCEEDED
                    polls = [u for u, _, _ in seen_requests if u.endswith("/tasks/t_123")]
                    if len(polls) % 2 == 1:
                        return _Resp(json.dumps({"output": {"task_id": "t_123", "task_status": "RUNNING"}}).encode())
                    return _Resp(json.dumps({"output": {"task_id": "t_123", "task_status": "SUCCEEDED", "video_url": "https://cdn.example.com/vid.mp4"}}).encode())
                if url == "https://cdn.example.com/vid.mp4":
                    return _Resp(b"mp4-bytes")
                raise AssertionError(f"Unexpected URL: {url}")

            with mock.patch("tools.video_engine.generate.wan.load_env"), \
                 mock.patch.dict(
                     "os.environ",
                     {
                         "QWEN_API_KEY": "sk-sp-test",
                         "QWEN_OPENAI_COMPATIBLE_ENDPOINT": "https://token-plan.maas.qwencloudapi.com/compatible-mode/v1",
                     },
                     clear=True,
                 ), \
                 mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen), \
                 mock.patch("time.sleep"):
                res_ref = wan.generate_scene_video(
                    prompt="A creator speaks in studio",
                    out_video=out_ref,
                    model="happywan",
                    aspect_ratio="9:16",
                    duration="10s",
                    resolution="480p",
                    ref_images=[ref_img],
                    poll_interval=0.01,
                )
                self.assertEqual(res_ref.read_bytes(), b"mp4-bytes")
                create_url, create_hdrs, create_data = seen_requests[0]
                self.assertEqual(create_url, "https://token-plan.maas.qwencloudapi.com/api/v1/services/aigc/video-generation/video-synthesis")
                self.assertEqual(create_hdrs.get("X-dashscope-async"), "enable")
                body = json.loads(create_data.decode("utf-8"))
                self.assertEqual(body["model"], "happywan")
                self.assertEqual(body["parameters"]["reference_task_type"], "reference")
                self.assertEqual(body["parameters"]["resolution"], "480P")
                self.assertEqual(body["parameters"]["duration"], 10)
                self.assertEqual(body["input"]["media"][0]["type"], "reference_image")
                self.assertTrue(body["input"]["media"][0]["url"].startswith("data:image/png;base64,"))

                seen_requests.clear()
                res_i2v = wan.generate_scene_video(
                    prompt="Continuation",
                    out_video=out_i2v,
                    model="happywan-prime",
                    aspect_ratio="9:16",
                    duration=5,
                    resolution="480p",
                    first_frame=first_img,
                    poll_interval=0.01,
                )
                self.assertEqual(res_i2v.read_bytes(), b"mp4-bytes")
                _, _, i2v_data = seen_requests[0]
                i2v_body = json.loads(i2v_data.decode("utf-8"))
                self.assertEqual(i2v_body["parameters"]["reference_task_type"], "auto")
                self.assertEqual(i2v_body["parameters"]["resolution"], "480P")
                self.assertEqual(i2v_body["input"]["media"][0]["type"], "first_frame")
                self.assertTrue(i2v_body["input"]["media"][0]["url"].startswith("data:image/jpeg;base64,"))

    def test_generation_dispatches_wan_and_omni(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work_dir = Path(td)
            cfg = {
                "_base_dir": str(work_dir),
                "camera": "eye-level",
                "environment": "studio",
                "subject_first_scene": "creator",
                "subject_continuation": "creator",
                "negative_constraints": DEFAULT_NEGATIVE_CONSTRAINTS,
            }
            scene = {"actions": ["speak"], "clauses": ["hello"]}

            with mock.patch("tools.video_engine.generate.wan.generate_scene_video", return_value=work_dir / "scene1_raw.mp4") as m_wan, \
                 mock.patch("tools.video_engine.generate.omni.generate_scene_video", return_value=work_dir / "scene1_raw.mp4") as m_omni:
                generation.render_scene(cfg, scene, 1, None, work_dir, model="happywan")
                self.assertEqual(m_wan.call_count, 1)
                self.assertEqual(m_omni.call_count, 0)

                generation.render_scene(cfg, scene, 1, None, work_dir, model="gemini-omni-1.2-flash")
                self.assertEqual(m_omni.call_count, 1)

    def test_resolution_restrictions(self) -> None:
        self.assertEqual(omni.resolve_omni_resolution("360p"), "360p")
        self.assertEqual(wan.resolve_wan_resolution("480p"), "480P")
        with self.assertRaises(ValueError):
            omni.resolve_omni_resolution("720p")
        with self.assertRaises(ValueError):
            wan.resolve_wan_resolution("720p")

    def test_hook_card_suppresses_overlapping_captions(self) -> None:
        from tools.video_engine.edit.effects.subtitles import build_ass_subtitles

        with tempfile.TemporaryDirectory() as td:
            ass_path = Path(td) / "sub.ass"
            chunks = [
                [{"word": "OVERLAP", "start": 3.1, "end": 4.2}],
                [{"word": "AFTER", "start": 4.5, "end": 5.0}],
            ]
            build_ass_subtitles(
                chunks=chunks,
                badges=[],
                hook_banner=None,
                out_ass_path=ass_path,
                hook_card={"enabled": True, "start": 0.0, "end": 4.1, "suppress_captions": True},
            )
            text = ass_path.read_text(encoding="utf-8")
            self.assertNotIn("OVERLAP", text)
            self.assertIn("AFTER", text)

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
