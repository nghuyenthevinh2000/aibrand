"""Stdlib unittest suite for the backend/mcp server."""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.mcp import (
    MCPServer,
    OAuthStore,
    authorization_server_metadata,
    build_server,
    protected_resource_metadata,
)
from backend.mcp.oauth import _pkce_s256

EXPECTED_TOOLS = {
    "get_brand_profile",
    "save_brand_profile",
    "analyze_brand_hashtags",
    "search_brand_viral_content",
    "list_saved_channels",
    "analyze_channels",
    "analyze_reel",
    "get_reel_transcript",
    "save_library_channels",
    "save_reel",
}


class TestMCPServerProtocol(unittest.TestCase):
    def test_handshake_ping_and_errors(self) -> None:
        srv = build_server()

        init_resp = srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            }
        )
        self.assertEqual(init_resp["id"], 1)
        self.assertEqual(init_resp["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "AIBrand")
        self.assertTrue(init_resp["result"]["serverInfo"]["icons"][0]["src"].endswith("/favicon.png"))

        self.assertIsNone(srv.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}))

        ping_resp = srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(ping_resp, {"jsonrpc": "2.0", "id": 2, "result": {}})

        unknown_resp = srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "does/not/exist"})
        self.assertEqual(unknown_resp["error"]["code"], -32601)

        invalid_req = srv.handle_message({"id": 4, "method": "ping"})
        self.assertEqual(invalid_req["error"]["code"], -32600)

        stdin = io.StringIO("{not valid json\n")
        stdout = io.StringIO()
        srv.run_stdio(stdin=stdin, stdout=stdout)
        parse_err = json.loads(stdout.getvalue().strip())
        self.assertEqual(parse_err["error"]["code"], -32700)
        self.assertIsNone(parse_err["id"])

    def test_tools_list(self) -> None:
        srv = build_server()
        resp = srv.handle_message({"jsonrpc": "2.0", "id": 10, "method": "tools/list"})
        tools = resp["result"]["tools"]
        names = {t["name"] for t in tools}
        self.assertEqual(names, EXPECTED_TOOLS)
        for tool in tools:
            self.assertIsInstance(tool["description"], str)
            self.assertEqual(tool["inputSchema"].get("type"), "object")

    def test_stdout_isolation_on_tool_call(self) -> None:
        srv = MCPServer()

        def noisy_tool(x: str) -> dict:
            print("NOISE THAT MUST NOT HIT STDOUT")
            return {"echo": x}

        srv.register("noisy", "desc", {"type": "object"}, noisy_tool)
        stdin = io.StringIO(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "noisy", "arguments": {"x": "ok"}},
                }
            )
            + "\n"
        )
        stdout = io.StringIO()
        with patch.object(sys, "stderr", io.StringIO()):
            srv.run_stdio(stdin=stdin, stdout=stdout)
        lines = [line for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        payload = json.loads(lines[0])
        self.assertFalse(payload["result"]["isError"])
        self.assertEqual(json.loads(payload["result"]["content"][0]["text"]), {"echo": "ok"})


class TestAnalysisTools(unittest.TestCase):
    def test_brand_hashtags_tool(self) -> None:
        srv = build_server()
        fake_user_profile = types.ModuleType("backend.user_profile")
        fake_user_profile.normalize_brand_keywords = lambda kws, limit=3: list(kws)[:limit]
        fake_mod = types.ModuleType("tools.loop.viral_analyzer.hashtag_research")
        fake_mod.run_hashtag_research = lambda keywords, run_dir=None, limit=12, glasser_fn=None: {
            "keywords": list(keywords),
            "hashtag_list": ["#skincare"],
            "hashtags": [{"hashtag": "#skincare", "tiktok_views": 1000}],
        }
        with patch.dict(
            sys.modules,
            {
                "backend.user_profile": fake_user_profile,
                "tools.loop.viral_analyzer.hashtag_research": fake_mod,
            },
        ):
            resp = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 20,
                    "method": "tools/call",
                    "params": {
                        "name": "analyze_brand_hashtags",
                        "arguments": {"keywords": ["skincare"], "language": "en"},
                    },
                }
            )
        self.assertFalse(resp["result"]["isError"])
        data = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(data["hashtag_list"], ["#skincare"])
        self.assertIn("#skincare", data["reply"])

    def test_analyze_channels_and_bad_url_error(self) -> None:
        srv = build_server()
        fake_pipeline = types.ModuleType("tools.loop.viral_analyzer.profile_research.pipeline")
        fake_pipeline.run_profile_research = lambda targets, run_dir, options: {
            "reels": [{"url": "https://www.tiktok.com/@brand/video/123", "views": 5000}],
            "pool_distribution": {"1": 1},
            "source_breakdown": {"ok": [targets[0]["handle"]]},
            "notice": None,
            "error": None,
        }
        with patch.dict(sys.modules, {"tools.loop.viral_analyzer.profile_research.pipeline": fake_pipeline}):
            resp = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 21,
                    "method": "tools/call",
                    "params": {
                        "name": "analyze_channels",
                        "arguments": {"urls": ["https://www.tiktok.com/@brand"]},
                    },
                }
            )
        self.assertFalse(resp["result"]["isError"])
        data = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(data["reel_count"], 1)
        self.assertEqual(data["targets"][0]["platform"], "tiktok")

        bad_resp = srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 22,
                "method": "tools/call",
                "params": {
                    "name": "analyze_channels",
                    "arguments": {"urls": ["https://www.tiktok.com/@brand/video/123456"]},
                },
            }
        )
        self.assertTrue(bad_resp["result"]["isError"])
        self.assertIn("ValueError", bad_resp["result"]["content"][0]["text"])

        unknown_resp = srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 23,
                "method": "tools/call",
                "params": {"name": "nonexistent_tool", "arguments": {}},
            }
        )
        self.assertEqual(unknown_resp["error"]["code"], -32602)

    def test_reel_tools(self) -> None:
        srv = build_server()
        fake_transcriber = types.ModuleType("tools.loop.viral_analyzer.video_research.transcriber")
        fake_transcriber.fetch_reel_transcript = lambda url, video_id=None: "Hook line here"

        fake_video_pipeline = types.ModuleType("tools.loop.viral_analyzer.video_research.pipeline")
        fake_video_pipeline.research_single_reel = lambda **kwargs: {
            "ok": True,
            "reel_url": kwargs["reel_url"],
            "transcript": "Hook line here",
            "topics": [{"title": "Demo"}],
        }

        with patch.dict(
            sys.modules,
            {
                "tools.loop.viral_analyzer.video_research.transcriber": fake_transcriber,
                "tools.loop.viral_analyzer.video_research.pipeline": fake_video_pipeline,
            },
        ), patch("backend.mcp.tools._persist_analysis_job", return_value="job_reel_123"):
            tr_resp = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 24,
                    "method": "tools/call",
                    "params": {
                        "name": "get_reel_transcript",
                        "arguments": {"reel_url": "https://www.tiktok.com/@brand/video/987654321"},
                    },
                },
                user_id="alice",
                origin="https://aibrand.zen-labs.link",
            )
            self.assertFalse(tr_resp["result"]["isError"])
            tr_data = json.loads(tr_resp["result"]["content"][0]["text"])
            self.assertEqual(tr_data["platform"], "tiktok")
            self.assertEqual(tr_data["transcript"], "Hook line here")
            self.assertEqual(tr_data["job_id"], "job_reel_123")
            self.assertEqual(
                tr_data["result_url"],
                "https://aibrand.zen-labs.link/?tab=analyzer&job_id=job_reel_123",
            )

            an_resp = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 25,
                    "method": "tools/call",
                    "params": {
                        "name": "analyze_reel",
                        "arguments": {"reel_url": "https://www.tiktok.com/@brand/video/987654321"},
                    },
                }
            )
            self.assertFalse(an_resp["result"]["isError"])
            an_data = json.loads(an_resp["result"]["content"][0]["text"])
            self.assertTrue(an_data["ok"])

    def test_get_reel_transcript_asr_fallback_and_unresolved_short_link_warning(self) -> None:
        srv = build_server()
        fake_transcriber = types.ModuleType("tools.loop.viral_analyzer.video_research.transcriber")
        fake_transcriber.fetch_reel_transcript = lambda url, video_id=None: None

        with tempfile.TemporaryDirectory() as tmpdir:
            vid_file = Path(tmpdir) / "reel.mp4"
            vid_file.write_bytes(b"mp4")
            fake_collect = types.ModuleType("tools.loop.viral_analyzer.video_research.collect")
            fake_collect._download_reel_video = lambda url, vid, log: vid_file
            fake_pipeline = types.ModuleType("tools.loop.viral_analyzer.video_research.pipeline")
            fake_pipeline._transcribe_local_fallback = lambda vp, vid, url, log: "Cloud ASR fallback text"

            with patch.dict(
                sys.modules,
                {
                    "tools.loop.viral_analyzer.video_research.transcriber": fake_transcriber,
                    "tools.loop.viral_analyzer.video_research.collect": fake_collect,
                    "tools.loop.viral_analyzer.video_research.pipeline": fake_pipeline,
                },
            ):
                resp = srv.handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 240,
                        "method": "tools/call",
                        "params": {
                            "name": "get_reel_transcript",
                            "arguments": {"reel_url": "https://www.facebook.com/reel/1531981332114998"},
                        },
                    }
                )
            self.assertFalse(resp["result"]["isError"], resp)
            data = json.loads(resp["result"]["content"][0]["text"])
            self.assertEqual(data["transcript"], "Cloud ASR fallback text")
            self.assertNotIn("warning", data)
            self.assertFalse(vid_file.exists())

        with patch.dict(
            sys.modules,
            {"tools.loop.viral_analyzer.video_research.transcriber": fake_transcriber},
        ), patch(
            "tools.loop.viral_analyzer.platforms.resolve_short_url",
            side_effect=lambda u: u,
        ):
            resp_warn = srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 241,
                    "method": "tools/call",
                    "params": {
                        "name": "get_reel_transcript",
                        "arguments": {"reel_url": "https://www.facebook.com/share/v/1JovfM3WvC/"},
                    },
                }
            )
        self.assertFalse(resp_warn["result"]["isError"], resp_warn)
        warn_data = json.loads(resp_warn["result"]["content"][0]["text"])
        self.assertIn("warning", warn_data)

    def test_save_tools_enforce_authenticated_user_id(self) -> None:
        srv = build_server()
        resolver = lambda token: "alice" if token == "alice-tok" else None

        recorded: dict = {}

        class _FakeProfileStore:
            def upsert_topic(self, name: str, targets=None, user_id: str = "default"):
                recorded["topic_call"] = (name, targets, user_id)
                return {"name": name, "slug": "skincare", "targets": targets or []}

        fake_profiles = types.ModuleType("backend.social_profiles")
        fake_profiles.PROFILE_STORE = _FakeProfileStore()

        class _FakeConn:
            def execute(self, sql, params=None):
                recorded["reel_sql"] = (sql, params)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        fake_db = types.ModuleType("backend.db")
        fake_db.tx = lambda: _FakeConn()

        class _FakeJobStore:
            def put(self, job):
                recorded["job"] = job

            def log(self, job_id, message):
                recorded["job_log"] = (job_id, message)

        fake_store = types.ModuleType("backend.store")
        fake_store.JobStore = _FakeJobStore
        fake_store.now_iso = lambda: "2026-12-02T00:00:00+00:00"

        fake_video_pipeline = types.ModuleType("tools.loop.viral_analyzer.video_research.pipeline")
        fake_video_pipeline.research_single_reel = lambda **kwargs: {
            "ok": True,
            "reel_url": kwargs["reel_url"],
            "transcript": "Hook line here",
            "topics": [{"title": "Demo"}],
        }

        fake_profile_pipeline = types.ModuleType("tools.loop.viral_analyzer.profile_research.pipeline")
        fake_profile_pipeline.run_profile_research = lambda targets, run_dir, options: {
            "reels": [{"url": "https://www.tiktok.com/@brand/video/123", "views": 5000}],
            "pool_distribution": {"1": 1},
            "source_breakdown": {"ok": [targets[0]["handle"]]},
            "notice": None,
            "error": None,
        }

        fake_keyword_pipeline = types.ModuleType("tools.loop.viral_analyzer.keyword_research.pipeline")
        fake_keyword_pipeline.run_viral_video_search = lambda keyword, run_dir, options, queries=None: {
            "queries": [{"kind": "original", "text": keyword}],
            "reels": [{"url": "https://www.tiktok.com/@brand/video/456", "views": 9000}],
            "creators": [{"handle": "brand"}],
            "source_breakdown": {"tiktok": 1},
            "notice": None,
        }

        with patch.dict(
            sys.modules,
            {
                "backend.social_profiles": fake_profiles,
                "backend.db": fake_db,
                "backend.store": fake_store,
                "tools.loop.viral_analyzer.video_research.pipeline": fake_video_pipeline,
                "tools.loop.viral_analyzer.profile_research.pipeline": fake_profile_pipeline,
                "tools.loop.viral_analyzer.keyword_research.pipeline": fake_keyword_pipeline,
            },
        ):
            status, resp = srv.handle_http_body(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 31,
                        "method": "tools/call",
                        "params": {
                            "name": "save_library_channels",
                            "arguments": {
                                "topic_name": "Skincare",
                                "channels": [{"url": "https://www.tiktok.com/@brand", "name": "Brand"}],
                                "user_id": "bob",
                            },
                        },
                    }
                ).encode("utf-8"),
                auth_header="Bearer alice-tok",
                auth_resolver=resolver,
            )
            self.assertEqual(status, 200)
            self.assertFalse(resp["result"]["isError"], resp)
            self.assertEqual(recorded["topic_call"][2], "alice")

            status, resp = srv.handle_http_body(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 32,
                        "method": "tools/call",
                        "params": {
                            "name": "save_reel",
                            "arguments": {
                                "reel_url": "https://www.tiktok.com/@brand/video/987654321",
                                "topic": "skincare",
                                "title": "Viral hook",
                                "user_id": "bob",
                            },
                        },
                    }
                ).encode("utf-8"),
                auth_header="Bearer alice-tok",
                auth_resolver=resolver,
            )
            self.assertEqual(status, 200)
            self.assertFalse(resp["result"]["isError"], resp)
            self.assertEqual(recorded["reel_sql"][1][1], "alice")

            status, resp = srv.handle_http_body(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 33,
                        "method": "tools/call",
                        "params": {
                            "name": "analyze_reel",
                            "arguments": {
                                "reel_url": "https://www.tiktok.com/@brand/video/987654321",
                                "sheet_name": "Q4 Brand Audit",
                            },
                        },
                    }
                ).encode("utf-8"),
                auth_header="Bearer alice-tok",
                auth_resolver=resolver,
                origin="https://aibrand.zen-labs.link",
            )
            self.assertEqual(status, 200)
            self.assertFalse(resp["result"]["isError"], resp)
            an_out = json.loads(resp["result"]["content"][0]["text"])
            self.assertEqual(recorded["job"]["user_id"], "alice")
            self.assertEqual(recorded["job"]["job_kind"], "reel")
            self.assertEqual(recorded["job"]["status"], "completed")
            self.assertEqual(an_out["job_id"], recorded["job"]["id"])
            self.assertEqual(
                an_out["result_url"],
                f"https://aibrand.zen-labs.link/?tab=analyzer&job_id={recorded['job']['id']}",
            )

            status, resp = srv.handle_http_body(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 34,
                        "method": "tools/call",
                        "params": {
                            "name": "analyze_channels",
                            "arguments": {"urls": ["https://www.tiktok.com/@brand"]},
                        },
                    }
                ).encode("utf-8"),
                auth_header="Bearer alice-tok",
                auth_resolver=resolver,
                origin="https://aibrand.zen-labs.link",
            )
            self.assertEqual(status, 200)
            self.assertFalse(resp["result"]["isError"], resp)
            ch_out = json.loads(resp["result"]["content"][0]["text"])
            self.assertEqual(recorded["job"]["user_id"], "alice")
            self.assertEqual(recorded["job"]["job_kind"], "profile")
            self.assertEqual(
                ch_out["result_url"],
                f"https://aibrand.zen-labs.link/?tab=analyzer&job_id={ch_out['job_id']}",
            )

            status, resp = srv.handle_http_body(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 35,
                        "method": "tools/call",
                        "params": {
                            "name": "search_brand_viral_content",
                            "arguments": {"keyword": "skincare"},
                        },
                    }
                ).encode("utf-8"),
                auth_header="Bearer alice-tok",
                auth_resolver=resolver,
                origin="https://aibrand.zen-labs.link",
            )
            self.assertEqual(status, 200)
            self.assertFalse(resp["result"]["isError"], resp)
            kw_out = json.loads(resp["result"]["content"][0]["text"])
            self.assertEqual(recorded["job"]["user_id"], "alice")
            self.assertEqual(recorded["job"]["job_kind"], "keyword")
            self.assertEqual(
                kw_out["result_url"],
                f"https://aibrand.zen-labs.link/?tab=analyzer&job_id={kw_out['job_id']}",
            )

            fake_hashtag_mod = types.ModuleType("tools.loop.viral_analyzer.hashtag_research")
            fake_hashtag_mod.run_hashtag_research = lambda keywords, run_dir=None, limit=12, glasser_fn=None: {
                "keywords": list(keywords),
                "hashtag_list": ["#skincare"],
                "hashtags": [{"hashtag": "#skincare", "tiktok_views": 1000}],
            }
            fake_user_profile = types.ModuleType("backend.user_profile")
            fake_user_profile.normalize_brand_keywords = lambda kws, limit=3: [str(k).strip() for k in kws if str(k).strip()][:limit]
            with patch.dict(
                sys.modules,
                {
                    "tools.loop.viral_analyzer.hashtag_research": fake_hashtag_mod,
                    "backend.user_profile": fake_user_profile,
                },
            ):
                status, resp = srv.handle_http_body(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 36,
                            "method": "tools/call",
                            "params": {
                                "name": "analyze_brand_hashtags",
                                "arguments": {"keywords": ["skincare"], "language": "en"},
                            },
                        }
                    ).encode("utf-8"),
                    auth_header="Bearer alice-tok",
                    auth_resolver=resolver,
                    origin="https://aibrand.zen-labs.link",
                )
            self.assertEqual(status, 200)
            self.assertFalse(resp["result"]["isError"], resp)
            ht_out = json.loads(resp["result"]["content"][0]["text"])
            self.assertEqual(recorded["job"]["user_id"], "alice")
            self.assertEqual(recorded["job"]["job_kind"], "hashtag")
            self.assertEqual(
                ht_out["result_url"],
                f"https://aibrand.zen-labs.link/?tab=analyzer&job_id={ht_out['job_id']}",
            )
            self.assertIn(ht_out["result_url"], ht_out["reply"])


class TestMCPHttpTransport(unittest.TestCase):
    def test_http_initialize_tools_list_batch_and_notifications(self) -> None:
        srv = build_server()

        status, resp = srv.handle_http_body(
            json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
            ).encode("utf-8")
        )
        self.assertEqual(status, 200)
        self.assertEqual(resp["result"]["serverInfo"]["name"], "AIBrand")
        self.assertTrue(resp["result"]["serverInfo"]["icons"][0]["src"].endswith("/favicon.png"))

        status, resp = srv.handle_http_body(
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).encode("utf-8")
        )
        self.assertEqual(status, 200)
        self.assertEqual({t["name"] for t in resp["result"]["tools"]}, EXPECTED_TOOLS)

        status, resp = srv.handle_http_body(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode("utf-8")
        )
        self.assertEqual((status, resp), (202, None))

        batch = [
            {"jsonrpc": "2.0", "id": 3, "method": "ping"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ]
        status, resp = srv.handle_http_body(json.dumps(batch).encode("utf-8"))
        self.assertEqual(status, 200)
        self.assertEqual(resp, [{"jsonrpc": "2.0", "id": 3, "result": {}}])

        status, resp = srv.handle_http_body(b"{bad json")
        self.assertEqual(status, 400)
        self.assertEqual(resp["error"]["code"], -32700)

    def test_http_bearer_auth_and_user_scoping(self) -> None:
        srv = MCPServer()
        srv.register(
            "whoami",
            "Return user_id",
            {"type": "object", "properties": {"user_id": {"type": "string"}}},
            lambda user_id="default": {"user_id": user_id},
        )
        resolver = lambda token: "alice" if token == "alice-secret" else None
        call_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "whoami", "arguments": {"user_id": "bob"}},
            }
        ).encode("utf-8")

        status, resp = srv.handle_http_body(call_body, auth_header="", auth_resolver=resolver)
        self.assertEqual(status, 401)
        self.assertEqual(resp["error"]["code"], -32001)

        status, resp = srv.handle_http_body(call_body, auth_header="Bearer wrong-token", auth_resolver=resolver)
        self.assertEqual(status, 401)

        status, resp = srv.handle_http_body(call_body, auth_header="Bearer alice-secret", auth_resolver=resolver)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(resp["result"]["content"][0]["text"]), {"user_id": "alice"})


class TestMCPOAuth(unittest.TestCase):
    def test_metadata_documents(self) -> None:
        prm = protected_resource_metadata("https://aibrand.zen-labs.link")
        self.assertEqual(prm["resource"], "https://aibrand.zen-labs.link/mcp")
        self.assertEqual(prm["authorization_servers"], ["https://aibrand.zen-labs.link"])

        asm = authorization_server_metadata("https://aibrand.zen-labs.link")
        self.assertEqual(asm["authorization_endpoint"], "https://aibrand.zen-labs.link/oauth/authorize")
        self.assertEqual(asm["token_endpoint"], "https://aibrand.zen-labs.link/oauth/token")
        self.assertEqual(asm["registration_endpoint"], "https://aibrand.zen-labs.link/oauth/register")
        self.assertEqual(asm["code_challenge_methods_supported"], ["S256"])
        self.assertTrue(asm["client_id_metadata_document_supported"])

    def test_pkce_auth_code_and_refresh_rotation(self) -> None:
        store = OAuthStore()
        client = store.register_client(
            {
                "client_name": "Cursor",
                "redirect_uris": ["http://127.0.0.1:4321/callback"],
                "token_endpoint_auth_method": "none",
            }
        )
        cid = client["client_id"]
        verifier = "test-pkce-verifier-0123456789abcdef"
        challenge = _pkce_s256(verifier)

        store.validate_authorize_request(
            client_id=cid,
            redirect_uri="http://127.0.0.1:4321/callback",
            response_type="code",
            code_challenge=challenge,
            code_challenge_method="S256",
        )
        code = store.create_authorization_code(
            client_id=cid,
            user_id="alice",
            redirect_uri="http://127.0.0.1:4321/callback",
            code_challenge=challenge,
        )

        # Wrong verifier fails
        status, err = store.exchange_token(
            {
                "grant_type": "authorization_code",
                "client_id": cid,
                "code": code,
                "redirect_uri": "http://127.0.0.1:4321/callback",
                "code_verifier": "wrong-verifier",
            }
        )
        self.assertEqual(status, 400)
        self.assertEqual(err["error"], "invalid_grant")

        # Code was consumed on first attempt; issue a fresh code for happy path
        code2 = store.create_authorization_code(
            client_id=cid,
            user_id="alice",
            redirect_uri="http://127.0.0.1:4321/callback",
            code_challenge=challenge,
        )
        status, tok = store.exchange_token(
            {
                "grant_type": "authorization_code",
                "client_id": cid,
                "code": code2,
                "redirect_uri": "http://127.0.0.1:4321/callback",
                "code_verifier": verifier,
            }
        )
        self.assertEqual(status, 200)
        self.assertEqual(store.resolve_access_token(tok["access_token"]), "alice")

        # Code reuse fails
        status, _ = store.exchange_token(
            {
                "grant_type": "authorization_code",
                "client_id": cid,
                "code": code2,
                "redirect_uri": "http://127.0.0.1:4321/callback",
                "code_verifier": verifier,
            }
        )
        self.assertEqual(status, 400)

        # Refresh token rotation
        status, tok2 = store.exchange_token(
            {
                "grant_type": "refresh_token",
                "client_id": cid,
                "refresh_token": tok["refresh_token"],
            }
        )
        self.assertEqual(status, 200)
        self.assertEqual(store.resolve_access_token(tok2["access_token"]), "alice")

        # Old refresh token rejected
        status, _ = store.exchange_token(
            {
                "grant_type": "refresh_token",
                "client_id": cid,
                "refresh_token": tok["refresh_token"],
            }
        )
        self.assertEqual(status, 400)

        # Confidential client requires secret
        conf = store.register_client(
            {
                "client_name": "WebConnector",
                "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
                "token_endpoint_auth_method": "client_secret_post",
            }
        )
        code3 = store.create_authorization_code(
            client_id=conf["client_id"],
            user_id="alice",
            redirect_uri="https://claude.ai/api/mcp/auth_callback",
            code_challenge=challenge,
        )
        status, _ = store.exchange_token(
            {
                "grant_type": "authorization_code",
                "client_id": conf["client_id"],
                "code": code3,
                "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                "code_verifier": verifier,
            }
        )
        self.assertEqual(status, 400)

        # Works via MCPServer.handle_http_body
        srv = MCPServer()
        srv.register("whoami", "d", {"type": "object", "properties": {"user_id": {"type": "string"}}}, lambda user_id="default": {"user_id": user_id})
        http_status, http_resp = srv.handle_http_body(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "whoami", "arguments": {"user_id": "bob"}}}).encode("utf-8"),
            auth_header=f"Bearer {tok2['access_token']}",
            auth_resolver=store.resolve_access_token,
        )
        self.assertEqual(http_status, 200)
        self.assertEqual(json.loads(http_resp["result"]["content"][0]["text"]), {"user_id": "alice"})

    def test_cimd_client_discovery_and_pkce_flow(self) -> None:
        store = OAuthStore()
        cimd_url = "https://chatgpt.com/connector_platform_oauth_metadata.json"
        cimd_doc = json.dumps(
            {
                "client_id": cimd_url,
                "client_name": "ChatGPT",
                "redirect_uris": ["https://chatgpt.com/connector_platform_oauth_redirect"],
                "token_endpoint_auth_method": "none",
            }
        ).encode("utf-8")

        class _FakeResp:
            def read(self, _n: int = -1) -> bytes:
                return cimd_doc

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        verifier = "cimd-pkce-verifier-0123456789abcdef"
        challenge = _pkce_s256(verifier)
        with patch("urllib.request.urlopen", return_value=_FakeResp()):
            client = store.validate_authorize_request(
                client_id=cimd_url,
                redirect_uri="https://chatgpt.com/connector_platform_oauth_redirect",
                response_type="code",
                code_challenge=challenge,
                code_challenge_method="S256",
            )
        self.assertEqual(client["client_name"], "ChatGPT")

        code = store.create_authorization_code(
            client_id=cimd_url,
            user_id="alice",
            redirect_uri="https://chatgpt.com/connector_platform_oauth_redirect",
            code_challenge=challenge,
        )
        status, tok = store.exchange_token(
            {
                "grant_type": "authorization_code",
                "client_id": cimd_url,
                "code": code,
                "redirect_uri": "https://chatgpt.com/connector_platform_oauth_redirect",
                "code_verifier": verifier,
            }
        )
        self.assertEqual(status, 200)
        self.assertEqual(store.resolve_access_token(tok["access_token"]), "alice")

        # SSRF guard: localhost/private URLs are rejected without fetching
        self.assertIsNone(store.get_client("https://127.0.0.1/client.json"))

        # 1:1 enforcement: another AIBrand user cannot bind the same ChatGPT CIMD client_id
        with self.assertRaises(ValueError):
            store.create_authorization_code(
                client_id=cimd_url,
                user_id="bob",
                redirect_uri="https://chatgpt.com/connector_platform_oauth_redirect",
                code_challenge=challenge,
            )

        # 1:1 enforcement: same AIBrand user cannot bind a second ChatGPT CIMD client_id
        cimd_url_2 = "https://chatgpt.com/oauth/other_conn/client.json"
        store._clients[cimd_url_2] = {
            "client_id": cimd_url_2,
            "client_secret_hash": None,
            "client_name": "ChatGPT",
            "redirect_uris": ["https://chatgpt.com/connector/oauth/other_conn"],
            "token_endpoint_auth_method": "none",
            "owner_user_id": None,
            "created_at": "2026-12-02T00:00:00+00:00",
        }
        with self.assertRaises(ValueError):
            store.create_authorization_code(
                client_id=cimd_url_2,
                user_id="alice",
                redirect_uri="https://chatgpt.com/connector/oauth/other_conn",
                code_challenge=challenge,
            )

        # Re-authorizing the same (client_id, user_id) succeeds and rotates the token
        code_reauth = store.create_authorization_code(
            client_id=cimd_url,
            user_id="alice",
            redirect_uri="https://chatgpt.com/connector_platform_oauth_redirect",
            code_challenge=challenge,
        )
        status, tok_reauth = store.exchange_token(
            {
                "grant_type": "authorization_code",
                "client_id": cimd_url,
                "code": code_reauth,
                "redirect_uri": "https://chatgpt.com/connector_platform_oauth_redirect",
                "code_verifier": verifier,
            }
        )
        self.assertEqual(status, 200)
        self.assertIsNone(store.resolve_access_token(tok["access_token"]))
        self.assertEqual(store.resolve_access_token(tok_reauth["access_token"]), "alice")


class TestStdioSubprocess(unittest.TestCase):
    def test_python_m_backend_mcp_stdio(self) -> None:
        requests = (
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
            + "\n"
            + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
            + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            + "\n"
        )
        proc = subprocess.run(
            [sys.executable, "-m", "backend.mcp"],
            input=requests,
            text=True,
            capture_output=True,
            cwd=str(REPO_ROOT),
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 2)
        init_msg = json.loads(lines[0])
        list_msg = json.loads(lines[1])
        self.assertEqual(init_msg["id"], 1)
        self.assertEqual(init_msg["result"]["serverInfo"]["name"], "AIBrand")
        self.assertTrue(init_msg["result"]["serverInfo"]["icons"][0]["src"].endswith("/favicon.png"))
        self.assertEqual(list_msg["id"], 2)
        self.assertEqual({t["name"] for t in list_msg["result"]["tools"]}, EXPECTED_TOOLS)


if __name__ == "__main__":
    unittest.main()
