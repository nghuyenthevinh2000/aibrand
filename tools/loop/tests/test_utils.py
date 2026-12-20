"""Unit tests for shared viral_analyzer.utils and backwards-compatible re-exports."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from loop.viral_analyzer import hashtag_research, utils
from loop.viral_analyzer.collect import platforms
from loop.viral_analyzer.video_research import collect as video_collect
from loop.viral_analyzer.video_research.transcriber import transcriber


class TestViralAnalyzerUtils(unittest.TestCase):
    def test_short_redirect_and_resolve_short_url(self) -> None:
        self.assertTrue(utils.is_short_redirect_url("https://www.facebook.com/share/v/1JovfM3WvC/"))
        self.assertFalse(utils.is_short_redirect_url("https://www.facebook.com/reel/12345"))

        class _FakeResp:
            def __init__(self, headers, body=b""):
                self.headers = headers
                self._body = body

            def read(self, _n=-1):
                return self._body

        class _FakeOpener:
            def __init__(self, responses):
                self._responses = list(responses)

            def open(self, req, timeout=8.0):
                return self._responses.pop(0)

        html_body = b'<html><head><meta property="og:url" content="https://www.facebook.com/reel/1531981332114998/"/></head></html>'
        with mock.patch("urllib.request.build_opener", return_value=_FakeOpener([_FakeResp({}, html_body)])):
            self.assertEqual(
                utils.resolve_short_url("https://www.facebook.com/share/v/1JovfM3WvC/"),
                "https://www.facebook.com/reel/1531981332114998/",
            )

        l_php_resp = _FakeResp({"Location": "https://l.facebook.com/l.php?u=https%3A%2F%2Fwww.facebook.com%2Freel%2F999888777"})
        with mock.patch("urllib.request.build_opener", return_value=_FakeOpener([l_php_resp])):
            self.assertEqual(
                utils.resolve_short_url("https://www.facebook.com/share/v/1AbCdEf/"),
                "https://www.facebook.com/reel/999888777",
            )

    def test_strip_accents_and_slugify(self) -> None:
        self.assertEqual(utils.strip_accents("Điểm nhấn Đặc biệt"), "Diem nhan Dac biet")
        self.assertEqual(utils.slugify("Điểm nhấn Đặc biệt!"), "diem-nhan-dac-biet")
        self.assertEqual(utils.slugify("   ", default="topic"), "topic")

    def test_extract_json_candidates_and_parse_json_object(self) -> None:
        raw = 'Here is output:\n```json\n{"a": 1, "b": "ok"}\n```'
        cands = utils.extract_json_candidates(raw)
        self.assertIn('{"a": 1, "b": "ok"}', cands)
        self.assertEqual(utils.parse_json_object(raw), {"a": 1, "b": "ok"})
        self.assertIsNone(utils.parse_json_object("no json here"))

    def test_load_env_file_preserves_existing_env(self) -> None:
        key_new = "_VIRAL_TEST_NEW_VAR"
        key_existing = "_VIRAL_TEST_EXISTING_VAR"
        prev_new = os.environ.pop(key_new, None)
        prev_existing = os.environ.get(key_existing)
        os.environ[key_existing] = "keep_me"
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                env_path = Path(tmpdir) / ".env"
                env_path.write_text(
                    f'# comment\n{key_new}="hello"\n{key_existing}=overwrite_attempt\n',
                    encoding="utf-8",
                )
                utils.load_env_file(env_path)
            self.assertEqual(os.environ.get(key_new), "hello")
            self.assertEqual(os.environ.get(key_existing), "keep_me")
        finally:
            os.environ.pop(key_new, None)
            if prev_new is not None:
                os.environ[key_new] = prev_new
            if prev_existing is None:
                os.environ.pop(key_existing, None)
            else:
                os.environ[key_existing] = prev_existing

    def test_reexports_match_canonical_utils(self) -> None:
        self.assertIs(platforms.resolve_short_url, utils.resolve_short_url)
        self.assertIs(platforms._is_short_redirect_url, utils.is_short_redirect_url)
        self.assertIs(video_collect.download_video_stream, utils.download_video_stream)
        self.assertIs(transcriber.extract_audio_ffmpeg, utils.extract_audio_ffmpeg)
        self.assertIs(hashtag_research.strip_accents, utils.strip_accents)


if __name__ == "__main__":
    unittest.main()
