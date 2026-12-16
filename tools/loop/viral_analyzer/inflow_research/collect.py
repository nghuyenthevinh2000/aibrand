"""Pure-stdlib Chrome CDP collector, GraphQL extractor, and offline snapshot loader."""

from __future__ import annotations

import base64
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import random
import re
import select
import socket
import struct
import subprocess
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple
from urllib.parse import urlparse
import urllib.request

from loop.viral_analyzer import normalize, runtime
from loop.viral_analyzer.inflow_research.config import ChannelSpec, InflowConfig
from loop.viral_analyzer.platforms import canonicalize_reel_url, default_profile_url, fallback_video_url, social_handle
from loop.viral_analyzer.utils import slugify

_HASHTAG_RE = re.compile(r"#([\w\u00C0-\u1EF9]+)")
_REEL_ID_RE = re.compile(r"(?:/reel/|/videos/|/shorts/|/video/)(\d+|[A-Za-z0-9_-]{6,})")

_LOGIN_URL_MARKERS = ("/login", "login.php", "/accounts/login", "accounts.google.com")
_LOGIN_TEXT_MARKERS = (
    "log in to facebook",
    "you must log in to continue",
    "đăng nhập để tiếp tục",
    "đăng nhập vào facebook",
)
_CHALLENGE_URL_MARKERS = ("/checkpoint", "two_step_verification", "/challenge/")
_CHALLENGE_TEXT_MARKERS = (
    "security check",
    "verify you are human",
    "confirm your identity",
    "xác minh danh tính",
    "kiểm tra bảo mật",
    "captcha",
    "arkose",
    "recaptcha",
    "turnstile",
)

_PROFILE_LAST_RUN_AT: Dict[str, float] = {}
_PROFILE_LAST_RUN_LOCK = threading.Lock()


class _CDPWebSocket:
    """Minimal pure-stdlib RFC 6455 WebSocket client for local Chrome DevTools Protocol."""

    def __init__(self, ws_url: str, timeout: float = 15.0) -> None:
        parsed = urlparse(ws_url)
        if parsed.scheme not in {"ws", "wss"}:
            raise ValueError(f"Unsupported WebSocket scheme: {ws_url!r}")
        if parsed.scheme == "wss":
            raise ValueError("wss:// is not supported by minimal local CDP client; use local ws://.")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        self._buf = bytearray()

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(req.encode("ascii"))

        while b"\r\n\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket handshake closed before response headers.")
            self._buf.extend(chunk)
        header_end = self._buf.index(b"\r\n\r\n") + 4
        headers = bytes(self._buf[:header_end]).decode("latin1")
        del self._buf[:header_end]
        if "101" not in headers.splitlines()[0]:
            raise ConnectionError(f"WebSocket upgrade failed: {headers.splitlines()[0]}")

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise ConnectionError("WebSocket connection closed unexpectedly.")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self, timeout: Optional[float] = None) -> str:
        fragments: List[bytes] = []
        while True:
            if not self._buf and timeout is not None:
                readable, _, _ = select.select([self._sock], [], [], timeout)
                if not readable:
                    raise TimeoutError("timed out")
            self._sock.settimeout(max(10.0, timeout or 10.0))
            b1, b2 = self._recv_exact(2)
            fin = (b1 & 0x80) != 0
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask_key = self._recv_exact(4) if masked else b""
            payload = self._recv_exact(length)
            if masked:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))

            if opcode == 0x8:  # close
                raise ConnectionError("WebSocket closed by remote.")
            if opcode == 0x9:  # ping -> pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode in {0x1, 0x2, 0x0}:
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8", errors="replace")

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self._sock.close()
        except Exception:
            pass


class CDPClient:
    """Thin JSON-RPC client over _CDPWebSocket with interleaved event buffering."""

    def __init__(self, ws_url: str, timeout: float = 15.0) -> None:
        self._ws = _CDPWebSocket(ws_url, timeout=timeout)
        self._next_id = 1
        self._events: Deque[Dict[str, Any]] = deque()

    @staticmethod
    def discover_ws_url(http_base: str, timeout: float = 15.0) -> str:
        deadline = time.monotonic() + timeout
        base = http_base.rstrip("/")
        last_err: Optional[Exception] = None
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"{base}/json/list", timeout=2.0) as resp:
                    targets = json.loads(resp.read().decode("utf-8"))
                for tgt in targets:
                    if isinstance(tgt, dict) and tgt.get("type") == "page" and tgt.get("webSocketDebuggerUrl"):
                        return str(tgt["webSocketDebuggerUrl"])
                for tgt in targets:
                    if isinstance(tgt, dict) and tgt.get("webSocketDebuggerUrl"):
                        return str(tgt["webSocketDebuggerUrl"])
            except Exception as exc:
                last_err = exc
            time.sleep(0.35)
        raise RuntimeError(f"Could not discover CDP page target at {base}: {last_err}")

    def call(self, method: str, params: Optional[Dict[str, Any]] = None, timeout: float = 10.0) -> Dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        msg = json.dumps({"id": req_id, "method": method, "params": params or {}})
        self._ws.send_text(msg)
        deadline = time.monotonic() + timeout
        while True:
            rem = max(0.1, deadline - time.monotonic())
            raw = self._ws.recv_text(timeout=rem)
            data = json.loads(raw)
            if data.get("id") == req_id:
                if "error" in data:
                    raise RuntimeError(f"CDP {method} error: {data['error']}")
                return data.get("result") or {}
            if "method" in data:
                self._events.append(data)

    def poll_events(self, wait_sec: float = 0.25) -> List[Dict[str, Any]]:
        """Read any pending CDP events without blocking long."""
        deadline = time.monotonic() + wait_sec
        while time.monotonic() < deadline:
            try:
                raw = self._ws.recv_text(timeout=0.05)
                data = json.loads(raw)
                if "method" in data:
                    self._events.append(data)
            except (socket.timeout, TimeoutError):
                break
        return self.drain_events()

    def drain_events(self) -> List[Dict[str, Any]]:
        out = list(self._events)
        self._events.clear()
        return out

    def close(self) -> None:
        self._ws.close()


def detect_auth_or_challenge(url: str, body_text: str = "") -> Optional[str]:
    """Return 'auth_required', 'challenge_detected', or None for normal pages."""
    low_url = (url or "").lower()
    low_body = (body_text or "").lower()
    if any(marker in low_url for marker in _CHALLENGE_URL_MARKERS) or any(
        marker in low_body for marker in _CHALLENGE_TEXT_MARKERS
    ):
        return "challenge_detected"
    if any(marker in low_url for marker in _LOGIN_URL_MARKERS) or any(
        marker in low_body for marker in _LOGIN_TEXT_MARKERS
    ):
        return "auth_required"
    return None


def _extract_hashtags(text: str) -> List[str]:
    seen = set()
    tags: List[str] = []
    for match in _HASHTAG_RE.finditer(text or ""):
        tag = match.group(1).lower()
        if tag and tag not in seen:
            seen.add(tag)
            tags.append(tag)
    return tags


def _pick_text(node: Dict[str, Any]) -> str:
    for key in ("caption", "message", "title", "description", "text"):
        val = node.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict) and isinstance(val.get("text"), str) and val["text"].strip():
            return val["text"].strip()
    return ""


def _extract_count_field(obj: Any) -> Optional[int]:
    """Parse int or compact count from scalar or {'count': N} dict."""
    if obj is None or isinstance(obj, bool):
        return None
    if isinstance(obj, dict):
        for k in ("count", "total_count", "value"):
            if k in obj:
                return _extract_count_field(obj[k])
        return None
    if isinstance(obj, (int, float)):
        return int(obj)
    if isinstance(obj, str):
        s = obj.strip()
        if not s:
            return None
        if any(ch in s.upper() for ch in ("K", "M", "B", "TR")):
            val = normalize.parse_compact_count(s)
            return val if val > 0 else None
        return normalize.parse_int(s) or None
    return None


def _pick_author(node: Dict[str, Any], platform: str = "facebook") -> Tuple[str, str, str, Optional[int]]:
    node_followers = None
    for fk in ("followers_count", "follower_count", "followers", "subscribers_count"):
        node_followers = _extract_count_field(node.get(fk))
        if node_followers is not None:
            break

    candidates: List[Any] = []
    if isinstance(node.get("actors"), list) and node["actors"]:
        candidates.append(node["actors"][0])
    for key in ("owner", "actor", "author", "user", "creator", "page"):
        if key in node:
            candidates.append(node[key])

    for val in candidates:
        if isinstance(val, dict):
            name = str(val.get("name") or val.get("nickname") or "").strip()
            author_url = str(val.get("url") or val.get("profile_url") or "").strip()
            handle = str(val.get("username") or val.get("unique_id") or "").strip()
            if not handle and author_url:
                sh = social_handle(author_url)[0]
                if sh and sh not in {"unknown", "profile.php"}:
                    handle = sh
            if not handle:
                handle = str(val.get("id") or name).strip()
            if not author_url and handle:
                author_url = default_profile_url(platform, handle)
            followers = node_followers
            for fk in ("followers_count", "follower_count", "followers", "subscribers_count", "fan_count"):
                c = _extract_count_field(val.get(fk))
                if c is not None:
                    followers = c
                    break
            if name or handle:
                return name or handle, handle or name, author_url, followers
        elif isinstance(val, str) and val.strip():
            s = val.strip()
            return s, s, default_profile_url(platform, s), node_followers
    aname = str(node.get("author_name") or "").strip()
    ahandle = str(node.get("author_handle") or "").strip()
    aurl = str(node.get("author_url") or "").strip()
    if not aurl and ahandle:
        aurl = default_profile_url(platform, ahandle)
    return aname, ahandle, aurl, node_followers


def _pick_audio(node: Dict[str, Any]) -> str:
    for key in ("audio", "music", "original_audio", "sound"):
        val = node.get(key)
        if isinstance(val, dict):
            title = str(val.get("title") or val.get("music_name") or val.get("name") or "").strip()
            if title:
                return title
        elif isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _looks_like_video_node(node: Dict[str, Any]) -> bool:
    if any(
        k in node
        for k in (
            "play_count",
            "view_count",
            "video_view_count",
            "playable_url",
            "playable_url_quality_hd",
            "is_reel",
            "reel_id",
            "video_id",
        )
    ):
        return True
    url = str(node.get("url") or node.get("permalink_url") or node.get("reel_url") or "")
    return bool(_REEL_ID_RE.search(url))


def _merge_reel_record(existing: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    """Merge richer metadata/metrics from a second capture of the same reel."""
    merged = dict(existing)
    for key in ("caption", "author_name", "author_handle", "author_url", "audio_title", "creation_time"):
        if not merged.get(key) and incoming.get(key):
            merged[key] = incoming[key]
    if merged.get("author_followers") is None and incoming.get("author_followers") is not None:
        merged["author_followers"] = incoming["author_followers"]
    if merged.get("duration_sec") is None and incoming.get("duration_sec") is not None:
        merged["duration_sec"] = incoming["duration_sec"]
    for metric in ("views", "likes", "comments", "shares"):
        merged[metric] = max(int(merged.get(metric) or 0), int(incoming.get(metric) or 0))
    if incoming.get("hashtags"):
        seen = set(merged.get("hashtags") or [])
        merged["hashtags"] = list(merged.get("hashtags") or []) + [
            t for t in incoming["hashtags"] if t not in seen
        ]
    if existing.get("source") == "dom" and incoming.get("source") == "graphql":
        merged["source"] = "graphql"
    return merged


def _extract_fb_story_video_id(node: Dict[str, Any]) -> Optional[str]:
    """Extract numeric reel/video ID from a Facebook story/media node."""
    for url_key in ("url", "permalink_url", "reel_url"):
        raw_url = str(node.get(url_key) or "").strip()
        if raw_url:
            m = _REEL_ID_RE.search(raw_url)
            if m and m.group(1).isdigit():
                return m.group(1)
    for id_key in ("video_id", "reel_id", "id"):
        val = str(node.get(id_key) or "").strip()
        if val.isdigit():
            return val
    # Also check attachment media/target inside a story node
    for att in (node.get("attachments") or []):
        if not isinstance(att, dict):
            continue
        for sub_key in ("media", "target"):
            sub = att.get(sub_key)
            if isinstance(sub, dict):
                sid = str(sub.get("id") or sub.get("video_id") or "").strip()
                if sid.isdigit():
                    return sid
    return None


def extract_reels_from_graphql(raw_text: str, platform: str = "facebook") -> List[Dict[str, Any]]:
    """Parse Facebook GraphQL (including `for (;;);` & NDJSON) or JSON payloads into reel dicts."""
    if not raw_text or not raw_text.strip():
        return []

    parsed_roots: List[Any] = []
    cleaned = raw_text.lstrip()
    if cleaned.startswith("for (;;);"):
        cleaned = cleaned[len("for (;;);"):].lstrip()

    try:
        parsed_roots.append(json.loads(cleaned))
    except json.JSONDecodeError:
        for line in cleaned.splitlines():
            line_s = line.strip()
            if not line_s:
                continue
            if line_s.startswith("for (;;);"):
                line_s = line_s[len("for (;;);"):].lstrip()
            try:
                parsed_roots.append(json.loads(line_s))
            except json.JSONDecodeError:
                continue

    by_id: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []

    def _record(item: Dict[str, Any]) -> None:
        vid = item["video_id"]
        if vid in by_id:
            by_id[vid] = _merge_reel_record(by_id[vid], item)
        else:
            by_id[vid] = item
            order.append(vid)

    def _walk(obj: Any) -> None:
        if isinstance(obj, list):
            for item in obj:
                _walk(item)
            return
        if not isinstance(obj, dict):
            return

        is_fb_story = platform == "facebook" and (
            isinstance(obj.get("actors"), list)
            or isinstance(obj.get("feedback"), dict)
            or isinstance(obj.get("attachments"), list)
        )
        if _looks_like_video_node(obj) or is_fb_story:
            raw_url = str(obj.get("url") or obj.get("permalink_url") or obj.get("reel_url") or "").strip()
            canon = canonicalize_reel_url(raw_url, resolve_redirects=False) if raw_url else None
            url = canon[0] if canon else ""
            if platform == "facebook":
                raw_id = _extract_fb_story_video_id(obj) or ""
                if not url and raw_id:
                    url = fallback_video_url("facebook", raw_id)
            else:
                raw_id = str(obj.get("video_id") or obj.get("reel_id") or obj.get("id") or "").strip()
                if not raw_id and url:
                    m = _REEL_ID_RE.search(url)
                    if m:
                        raw_id = m.group(1)
                if not url and raw_id:
                    url = fallback_video_url(platform, raw_id)

            if raw_id and url:
                caption = _pick_text(obj)
                author_name, author_handle, author_url, author_followers = _pick_author(obj, platform=platform)
                feedback = obj.get("feedback") if isinstance(obj.get("feedback"), dict) else {}
                video_obj = obj.get("video") if isinstance(obj.get("video"), dict) else {}

                views = None
                for raw_v in (
                    obj.get("play_count"),
                    obj.get("view_count"),
                    obj.get("video_view_count"),
                    obj.get("views"),
                    obj.get("play_count_reduced"),
                    normalize.dig(obj, "video_view_count_renderer.view_count"),
                    feedback.get("video_view_count"),
                    video_obj.get("play_count"),
                ):
                    parsed_v = _extract_count_field(raw_v)
                    if parsed_v is not None:
                        views = parsed_v
                        break

                likes = None
                for raw_l in (
                    normalize.dig(obj, "unified_reactors.count"),
                    normalize.dig(feedback, "unified_reactors.count"),
                    normalize.dig(obj, "likers.count"),
                    normalize.dig(feedback, "likers.count"),
                    obj.get("reaction_count"),
                    feedback.get("reaction_count"),
                    obj.get("like_count"),
                    obj.get("digg_count"),
                    obj.get("likes"),
                ):
                    parsed_l = _extract_count_field(raw_l)
                    if parsed_l is not None:
                        likes = parsed_l
                        break

                comments = None
                for raw_c in (
                    obj.get("total_comment_count"),
                    feedback.get("total_comment_count"),
                    obj.get("comment_count"),
                    feedback.get("comment_count"),
                    obj.get("comments"),
                ):
                    parsed_c = _extract_count_field(raw_c)
                    if parsed_c is not None:
                        comments = parsed_c
                        break

                shares = None
                for raw_s in (
                    obj.get("share_count"),
                    feedback.get("share_count"),
                    obj.get("share_count_reduced"),
                    feedback.get("share_count_reduced"),
                    obj.get("shares"),
                ):
                    parsed_s = _extract_count_field(raw_s)
                    if parsed_s is not None:
                        shares = parsed_s
                        break

                duration = obj.get("playable_duration_in_ms")
                duration_sec = round(float(duration) / 1000.0, 2) if isinstance(duration, (int, float)) else obj.get("duration_sec")

                _record({
                    "video_id": raw_id,
                    "url": url,
                    "platform": canon[1] if canon else platform,
                    "caption": caption,
                    "author_name": author_name,
                    "author_handle": author_handle,
                    "author_url": author_url,
                    "author_followers": author_followers,
                    "audio_title": _pick_audio(obj),
                    "hashtags": _extract_hashtags(caption),
                    "views": views or 0,
                    "likes": likes or 0,
                    "comments": comments or 0,
                    "shares": shares or 0,
                    "creation_time": obj.get("creation_time") or obj.get("publish_time") or obj.get("created_at"),
                    "duration_sec": duration_sec,
                    "source": "graphql",
                })

        for val in obj.values():
            if isinstance(val, (dict, list)):
                _walk(val)

    for root in parsed_roots:
        _walk(root)
    return [by_id[vid] for vid in order]


def _ensure_browser(
    channel: ChannelSpec,
    config: InflowConfig,
) -> Tuple[str, Optional[subprocess.Popen[bytes]]]:
    """Return (ws_url, optional_spawned_process) for a ChannelSpec."""
    if channel.cdp_url and channel.cdp_url.startswith(("ws://", "wss://")):
        return channel.cdp_url, None

    if channel.cdp_url and channel.cdp_url.startswith("http"):
        http_base = channel.cdp_url.rstrip("/")
        return CDPClient.discover_ws_url(http_base, timeout=15.0), None

    port = channel.cdp_port or 9222
    http_base = f"http://127.0.0.1:{port}"
    try:
        ws_url = CDPClient.discover_ws_url(http_base, timeout=1.0)
        return ws_url, None
    except Exception:
        pass

    chrome_bin = config.resolved_chrome_binary()
    if not chrome_bin:
        raise RuntimeError("No Chrome/Chromium binary found in PATH and no reachable CDP endpoint.")

    profile_dir = (
        Path(channel.profile_dir).expanduser().resolve()
        if channel.profile_dir
        else (config.runs_dir / "profiles" / slugify(channel.channel_id)).resolve()
    )
    profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        chrome_bin,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    use_headless = (
        config.headless
        if config.headless is not None
        else (not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"))
    )
    if use_headless:
        cmd.extend([
            "--headless=new",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--password-store=basic",
            "--window-size=1280,900",
        ])
    if channel.proxy_server:
        cmd.append(f"--proxy-server={channel.proxy_server}")
    cmd.append("about:blank")

    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ws_url = CDPClient.discover_ws_url(http_base, timeout=20.0)
    return ws_url, proc


def _dom_snapshot(client: CDPClient) -> Dict[str, Any]:
    expr = (
        "(() => ({"
        "url: location.href,"
        "title: document.title || '',"
        "bodyText: (document.body && document.body.innerText ? document.body.innerText.slice(0, 1500) : '')"
        "}))()"
    )
    res = client.call("Runtime.evaluate", {"expression": expr, "returnByValue": True})
    val = (res.get("result") or {}).get("value")
    return val if isinstance(val, dict) else {}


_COMPACT_COUNT_LINE_RE = re.compile(r"^\d+(?:[.,]\d+)?[KMB]?$", re.I)


def _extract_dom_reel_counts(body_text: str) -> Tuple[int, int, int]:
    """Extract (likes, comments, shares) from Facebook Reels DOM text near 'Follow'."""
    lines = [ln.strip() for ln in (body_text or "").splitlines() if ln.strip()]
    for idx, ln in enumerate(lines):
        if ln in {"Follow", "Theo dõi"} and idx >= 5:
            # Typical layout: <likes>, <comments>, <shares>, <author>, '·', 'Follow'
            window = [x for x in lines[max(0, idx - 6):idx] if _COMPACT_COUNT_LINE_RE.match(x)]
            if len(window) >= 3:
                vals = [_extract_count_field(x) or 0 for x in window[-3:]]
                return vals[0], vals[1], vals[2]
    return 0, 0, 0


def collect_channel_inflow(
    channel: ChannelSpec,
    config: InflowConfig,
    *,
    run_dir: Optional[Path] = None,
    cdp_factory: Optional[Callable[[str], Any]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """Scan up to `config.target_reels` suggested reels for one channel with per-profile lock."""
    profile_key = channel.profile_key
    scanned_at = datetime.now(timezone.utc).isoformat()
    reels_by_id: Dict[str, Dict[str, Any]] = {}
    status = "ok"
    error_msg: Optional[str] = None
    spawned_proc: Optional[subprocess.Popen[bytes]] = None
    client: Optional[Any] = None

    with runtime.SINGLE_FLIGHT.acquire(f"inflow_profile:{profile_key}"):
        with _PROFILE_LAST_RUN_LOCK:
            prev_ts = _PROFILE_LAST_RUN_AT.get(profile_key)
        if prev_ts is not None and config.channel_cooldown_sec > 0:
            elapsed = time.monotonic() - prev_ts
            remaining = config.channel_cooldown_sec - elapsed
            if remaining > 0:
                sleep_fn(remaining)

        try:
            if cdp_factory is not None:
                ws_url = channel.cdp_url or f"ws://127.0.0.1:{channel.cdp_port or 9222}/devtools/page/mock"
                client = cdp_factory(ws_url)
            else:
                ws_url, spawned_proc = _ensure_browser(channel, config)
                client = CDPClient(ws_url, timeout=15.0)

            client.call("Page.enable")
            client.call("Network.enable")
            client.call("Runtime.enable")
            client.call("Page.navigate", {"url": channel.resolved_feed_url}, timeout=25.0)
            sleep_fn(max(3.0, config.min_dwell_sec))

            if config.pause_before_scan:
                input(
                    f"[{channel.channel_id}] Verify login / Page identity in browser, then press Enter to scan..."
                )

            # Capture initial SSR feed payload embedded in <script type="application/json">
            try:
                ssr_res = client.call(
                    "Runtime.evaluate",
                    {
                        "expression": (
                            "Array.from(document.querySelectorAll('script[type=\"application/json\"]'))"
                            ".map(s => s.textContent || '')"
                            ".filter(t => t.includes('video_feed_unit_feed') || t.includes('short_form_video_context'))"
                        ),
                        "returnByValue": True,
                    },
                )
                for ssr_json in (ssr_res.get("result") or {}).get("value") or []:
                    for item in extract_reels_from_graphql(str(ssr_json), platform=channel.platform):
                        vid = item["video_id"]
                        if vid in reels_by_id:
                            reels_by_id[vid] = _merge_reel_record(reels_by_id[vid], item)
                        else:
                            item["position"] = len(reels_by_id) + 1
                            reels_by_id[vid] = item
            except Exception:
                pass

            request_urls: Dict[str, str] = {}
            stagnant = 0

            while len(reels_by_id) < config.target_reels and stagnant < config.max_stagnant_steps:
                events = client.poll_events(wait_sec=0.3) if hasattr(client, "poll_events") else client.drain_events()
                before_count = len(reels_by_id)

                for ev in events:
                    method = ev.get("method")
                    params = ev.get("params") or {}
                    if method == "Network.responseReceived":
                        resp = params.get("response") or {}
                        req_id = params.get("requestId")
                        url = str(resp.get("url") or "")
                        if req_id and ("graphql" in url or "feed" in url or "aweme" in url or "reels" in url):
                            request_urls[str(req_id)] = url
                    elif method == "Network.loadingFinished":
                        req_id = str(params.get("requestId") or "")
                        if req_id in request_urls:
                            try:
                                body_res = client.call("Network.getResponseBody", {"requestId": req_id})
                                body_text = body_res.get("body") or ""
                                if body_res.get("base64Encoded"):
                                    body_text = base64.b64decode(body_text).decode("utf-8", errors="replace")
                                for item in extract_reels_from_graphql(body_text, platform=channel.platform):
                                    vid = item["video_id"]
                                    if vid in reels_by_id:
                                        reels_by_id[vid] = _merge_reel_record(reels_by_id[vid], item)
                                    else:
                                        item["position"] = len(reels_by_id) + 1
                                        reels_by_id[vid] = item
                            except Exception:
                                pass

                snap = _dom_snapshot(client)
                cur_url = str(snap.get("url") or "")
                challenge = detect_auth_or_challenge(cur_url, str(snap.get("bodyText") or ""))
                if challenge:
                    status = challenge
                    error_msg = f"Stopped safely on {challenge} at {cur_url}"
                    break

                canon = canonicalize_reel_url(cur_url, resolve_redirects=False)
                if canon:
                    dom_url, dom_plat = canon
                    m = _REEL_ID_RE.search(dom_url)
                    dom_vid = m.group(1) if m else hashlib.sha256(dom_url.encode("utf-8")).hexdigest()[:12]
                    dom_likes, dom_comments, dom_shares = _extract_dom_reel_counts(str(snap.get("bodyText") or ""))
                    if dom_vid not in reels_by_id:
                        reels_by_id[dom_vid] = {
                            "video_id": dom_vid,
                            "url": dom_url,
                            "platform": dom_plat,
                            "caption": str(snap.get("title") or "").strip(),
                            "author_name": "",
                            "author_handle": "",
                            "author_url": "",
                            "author_followers": None,
                            "audio_title": "",
                            "hashtags": _extract_hashtags(str(snap.get("title") or "")),
                            "views": 0,
                            "likes": dom_likes,
                            "comments": dom_comments,
                            "shares": dom_shares,
                            "creation_time": None,
                            "duration_sec": None,
                            "source": "dom",
                            "position": len(reels_by_id) + 1,
                        }
                    else:
                        rec = reels_by_id[dom_vid]
                        if dom_likes > int(rec.get("likes") or 0):
                            rec["likes"] = dom_likes
                        if dom_comments > int(rec.get("comments") or 0):
                            rec["comments"] = dom_comments
                        if dom_shares > int(rec.get("shares") or 0):
                            rec["shares"] = dom_shares

                if len(reels_by_id) >= config.target_reels:
                    break

                stagnant = 0 if len(reels_by_id) > before_count else (stagnant + 1)

                for key_type in ("keyDown", "keyUp"):
                    client.call(
                        "Input.dispatchKeyEvent",
                        {"type": key_type, "key": "ArrowDown", "code": "ArrowDown", "windowsVirtualKeyCode": 40},
                    )
                dwell = random.uniform(config.min_dwell_sec, max(config.min_dwell_sec, config.max_dwell_sec))
                sleep_fn(dwell)

        except Exception as exc:
            status = "error"
            error_msg = str(exc)
        finally:
            with _PROFILE_LAST_RUN_LOCK:
                _PROFILE_LAST_RUN_AT[profile_key] = time.monotonic()
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
            if spawned_proc is not None:
                try:
                    spawned_proc.terminate()
                except Exception:
                    pass

    reels = list(reels_by_id.values())[: config.target_reels]
    capture = {
        "channel_id": channel.channel_id,
        "topic": channel.topic,
        "platform": channel.platform,
        "handle": channel.handle or channel.channel_id,
        "profile_key": profile_key,
        "status": status,
        "error": error_msg,
        "scanned_at": scanned_at,
        "reel_count": len(reels),
        "reels": reels,
    }
    if run_dir is not None:
        snap_path = Path(run_dir) / "snapshots" / f"{slugify(channel.channel_id)}.json"
        runtime.atomic_write_json(snap_path, capture)
    return capture


def load_snapshots_from_path(path: Path) -> List[Dict[str, Any]]:
    """Load channel captures from a JSON file or a directory of snapshot JSON files."""
    target = Path(path)
    if target.is_dir():
        captures: List[Dict[str, Any]] = []
        for file_path in sorted(target.glob("*.json")):
            data = json.loads(file_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "reels" in data:
                captures.append(data)
        return captures

    data = json.loads(target.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return [d for d in data if isinstance(d, dict)]
    if isinstance(data, dict):
        if isinstance(data.get("channels"), list):
            return [d for d in data["channels"] if isinstance(d, dict)]
        if "reels" in data:
            return [data]
    raise ValueError(f"Unrecognized snapshot JSON structure in {target}")


_NUMERIC_FB_PROFILE_RE = re.compile(r"^https?://(?:www\.)?facebook\.com/(\d+)/?$", re.I)


def _reel_author_url(reel: Dict[str, Any], platform: str) -> str:
    author_url = str(reel.get("author_url") or "").strip()
    if not author_url and reel.get("author_handle"):
        author_url = default_profile_url(platform, str(reel["author_handle"]))
    if platform == "facebook" and author_url:
        m = _NUMERIC_FB_PROFILE_RE.match(author_url)
        if m:
            return f"https://www.facebook.com/profile.php?id={m.group(1)}"
    return author_url


def enrich_candidates_via_glasser(
    captures: List[Dict[str, Any]],
    *,
    min_views: int = 0,
    max_followers: Optional[int] = None,
    min_likes_enrich: int = 500,
    cache_dir: Optional[Path] = None,
) -> Dict[str, int]:
    """2-stage selective Glasser enrichment: followers first, then views for < max_followers creators."""
    candidate_reels: List[Tuple[str, Dict[str, Any], str]] = []
    follower_targets: set[str] = set()

    for cap in captures:
        plat = str(cap.get("platform") or "facebook").lower()
        if plat != "facebook":
            continue
        for reel in cap.get("reels") or []:
            if not isinstance(reel, dict):
                continue
            views = normalize.parse_int(reel.get("views") or reel.get("play_count") or reel.get("view_count"))
            likes = normalize.parse_int(reel.get("likes") or reel.get("like_count") or reel.get("reaction_count"))
            if views > 0:
                is_candidate = views >= min_views
            else:
                is_candidate = min_likes_enrich <= 0 or likes > min_likes_enrich
            if not is_candidate:
                continue
            aurl = _reel_author_url(reel, plat)
            if not aurl:
                continue
            candidate_reels.append((plat, reel, aurl))
            if reel.get("author_followers") is None:
                follower_targets.add(aurl)

    if not candidate_reels:
        return {}

    try:
        from loop.viral_analyzer.outlier_research.collect import (
            fetch_facebook_profile,
            fetch_facebook_reels,
        )
    except Exception:
        return {}

    resolved_followers: Dict[str, int] = {}
    if follower_targets:
        def _lookup_profile(url: str) -> Tuple[str, Optional[int]]:
            try:
                prof = fetch_facebook_profile(url, cache_dir=cache_dir)
                followers = prof.get("followers")
                if isinstance(followers, int) and followers > 0:
                    return url, followers
            except Exception:
                pass
            return url, None

        with ThreadPoolExecutor(max_workers=min(8, len(follower_targets))) as ex:
            for url, count in ex.map(_lookup_profile, follower_targets):
                if count is not None:
                    resolved_followers[url] = count

        for _plat, reel, aurl in candidate_reels:
            if reel.get("author_followers") is None and aurl in resolved_followers:
                reel["author_followers"] = resolved_followers[aurl]

    # Stage 2: fetch views via fetch_facebook_reels only for creators passing < max_followers
    view_targets: set[str] = set()
    for _plat, reel, aurl in candidate_reels:
        views = normalize.parse_int(reel.get("views") or reel.get("play_count") or reel.get("view_count"))
        if views > 0:
            continue
        followers = reel.get("author_followers")
        if max_followers is None or (isinstance(followers, int) and 0 < followers < max_followers):
            view_targets.add(aurl)

    if view_targets:
        views_by_vid: Dict[str, int] = {}
        views_by_url: Dict[str, int] = {}
        meta_by_vid: Dict[str, Dict[str, Any]] = {}

        def _lookup_reels(url: str) -> List[Dict[str, Any]]:
            try:
                return fetch_facebook_reels(url, cache_dir=cache_dir, max_pages=2)
            except Exception:
                return []

        with ThreadPoolExecutor(max_workers=min(8, len(view_targets))) as ex:
            for items in ex.map(_lookup_reels, view_targets):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    v = 0
                    for rk in ("view_count", "play_count", "views", "video_view_count"):
                        parsed_v = _extract_count_field(item.get(rk))
                        if parsed_v is not None and parsed_v > 0:
                            v = parsed_v
                            break
                    vid = str(item.get("id") or item.get("video_id") or "").strip()
                    if vid:
                        music = item.get("music") if isinstance(item.get("music"), dict) else {}
                        meta_by_vid[vid] = {
                            "creation_time": item.get("creation_time"),
                            "audio_title": str(music.get("title") or "").strip(),
                        }
                    if v <= 0:
                        continue
                    if vid:
                        views_by_vid[vid] = max(views_by_vid.get(vid, 0), v)
                    rurl = str(item.get("url") or "").strip()
                    if rurl:
                        canon = canonicalize_reel_url(rurl, resolve_redirects=False)
                        if canon:
                            views_by_url[canon[0]] = max(views_by_url.get(canon[0], 0), v)

        for _plat, reel, _aurl in candidate_reels:
            vid = str(reel.get("video_id") or "").strip()
            rurl = str(reel.get("url") or "").strip()
            if vid in meta_by_vid:
                if not reel.get("creation_time") and meta_by_vid[vid].get("creation_time"):
                    reel["creation_time"] = meta_by_vid[vid]["creation_time"]
                if not reel.get("audio_title") and meta_by_vid[vid].get("audio_title"):
                    reel["audio_title"] = meta_by_vid[vid]["audio_title"]
            if normalize.parse_int(reel.get("views")) > 0:
                continue
            if vid in views_by_vid:
                reel["views"] = views_by_vid[vid]
            elif rurl in views_by_url:
                reel["views"] = views_by_url[rurl]

    return resolved_followers


_ENGAGEMENT_PATTERNS = {
    "likes": (
        re.compile(r'"unified_reactors"\s*:\s*\{\s*"count"\s*:\s*(\d+)'),
        re.compile(r'"likers"\s*:\s*\{\s*"count"\s*:\s*(\d+)'),
    ),
    "comments": (
        re.compile(r'"total_comment_count"\s*:\s*(\d+)'),
        re.compile(r'"comment_count"\s*:\s*\{\s*"total_count"\s*:\s*(\d+)'),
    ),
    "shares": (
        re.compile(r'"share_count_reduced"\s*:\s*"([^"]+)"'),
    ),
}


def backfill_engagement_via_cdp(
    reels: List[Dict[str, Any]],
    channels: List[ChannelSpec],
    config: InflowConfig,
) -> int:
    """Open reels missing `likes` in logged-in Chrome CDP ($0) to extract likes/comments/shares."""
    targets = [r for r in reels if isinstance(r, dict) and r.get("url") and int(r.get("likes") or 0) == 0]
    if not targets or not channels:
        return 0

    by_channel = {c.channel_id: c for c in channels}
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    default_ch = channels[0]
    for r in targets:
        ch_id = (r.get("channels") or [default_ch.channel_id])[0]
        ch = by_channel.get(ch_id, default_ch)
        buckets.setdefault(ch.channel_id, []).append(r)

    updated = 0
    lock = threading.Lock()

    def _run_bucket(ch_id: str, items: List[Dict[str, Any]]) -> None:
        nonlocal updated
        ch = by_channel.get(ch_id, default_ch)
        ws_url, spawned_proc = _ensure_browser(ch, config)
        client = CDPClient(ws_url, timeout=15.0)
        try:
            client.call("Page.enable")
            client.call("Runtime.enable")
            for r in items:
                try:
                    client.call("Page.navigate", {"url": str(r["url"])}, timeout=20.0)
                    time.sleep(1.8)
                    res = client.call(
                        "Runtime.evaluate",
                        {
                            "expression": (
                                "Array.from(document.querySelectorAll('script[type=\"application/json\"]'))"
                                ".map(s => s.textContent || '')"
                                ".filter(t => t.includes('unified_reactors') || t.includes('total_comment_count'))"
                                ".join('\\n')"
                            ),
                            "returnByValue": True,
                        },
                        timeout=10.0,
                    )
                    blob = str((res.get("result") or {}).get("value") or "")
                    if not blob:
                        continue
                    got = False
                    for pat in _ENGAGEMENT_PATTERNS["likes"]:
                        m = pat.search(blob)
                        if m:
                            r["likes"] = max(int(r.get("likes") or 0), int(m.group(1)))
                            got = True
                            break
                    for pat in _ENGAGEMENT_PATTERNS["comments"]:
                        m = pat.search(blob)
                        if m:
                            r["comments"] = max(int(r.get("comments") or 0), int(m.group(1)))
                            got = True
                            break
                    for pat in _ENGAGEMENT_PATTERNS["shares"]:
                        m = pat.search(blob)
                        if m:
                            sv = _extract_count_field(m.group(1))
                            if sv is not None:
                                r["shares"] = max(int(r.get("shares") or 0), sv)
                                got = True
                            break
                    if got:
                        with lock:
                            updated += 1
                except Exception:
                    continue
        finally:
            try:
                client.close()
            except Exception:
                pass
            if spawned_proc is not None:
                try:
                    spawned_proc.terminate()
                except Exception:
                    pass

    workers = max(1, min(config.max_workers, len(buckets)))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_run_bucket, ch_id, items) for ch_id, items in buckets.items()]
        for fut in futs:
            fut.result()

    return updated


_FB_PROFILE_ID_RE = re.compile(r"profile\.php\?id=(\d+)", re.I)
_FB_FOLLOWERS_TEXT_RE = re.compile(
    r"(\d+(?:[.,]\d+)?\s*(?:K|M|B|N|TR)?)\s*(?:followers|người theo dõi)",
    re.I,
)
_FB_REEL_HREF_RE = re.compile(r"/reel/(\d+)")


def build_fb_reels_tab_url(author_url: str) -> str:
    """Return the Facebook profile Reels tab URL for a creator profile URL."""
    cleaned = (author_url or "").strip()
    if not cleaned:
        return ""
    m = _FB_PROFILE_ID_RE.search(cleaned)
    if m:
        return f"https://www.facebook.com/profile.php?id={m.group(1)}&sk=reels_tab"
    return cleaned.rstrip("/") + "/reels/"


def parse_fb_reels_tab_dom(
    header_text: str,
    links: Sequence[Dict[str, Any]],
) -> Tuple[Optional[int], Dict[str, int]]:
    """Parse (followers, {video_id: views}) from a Facebook Reels tab DOM snapshot."""
    followers: Optional[int] = None
    fm = _FB_FOLLOWERS_TEXT_RE.search(header_text or "")
    if fm:
        parsed_f = _extract_count_field(fm.group(1))
        if parsed_f is not None and parsed_f > 0:
            followers = parsed_f

    views_by_vid: Dict[str, int] = {}
    for item in links or ():
        if not isinstance(item, dict):
            continue
        href = str(item.get("href") or "")
        rm = _FB_REEL_HREF_RE.search(href)
        if not rm:
            continue
        vid = rm.group(1)
        v = _extract_count_field(str(item.get("text") or "").strip())
        if v is not None and v > 0:
            views_by_vid[vid] = max(views_by_vid.get(vid, 0), v)

    return followers, views_by_vid


def enrich_candidates_via_cdp(
    captures: List[Dict[str, Any]],
    channels: List[ChannelSpec],
    config: InflowConfig,
    *,
    min_views: int = 0,
    max_followers: Optional[int] = None,
    min_likes_enrich: int = 500,
    cache_dir: Optional[Path] = None,
    cdp_factory: Optional[Callable[[str], Any]] = None,
) -> Dict[str, int]:
    """Primary ($0) enrichment via logged-in Chrome CDP on each creator's Reels tab."""
    del max_followers  # Used by downstream filter; CDP fetches both followers + views together.
    if not channels:
        return {}

    by_channel = {c.channel_id: c for c in channels}
    default_ch = channels[0]

    # Map author_url -> (preferred ChannelSpec, list of candidate reels, target video_ids)
    author_jobs: Dict[str, Tuple[ChannelSpec, List[Dict[str, Any]], set[str]]] = {}
    for cap in captures:
        plat = str(cap.get("platform") or "facebook").lower()
        if plat != "facebook":
            continue
        ch = by_channel.get(str(cap.get("channel_id") or ""), default_ch)
        for reel in cap.get("reels") or []:
            if not isinstance(reel, dict):
                continue
            views = normalize.parse_int(reel.get("views") or reel.get("play_count") or reel.get("view_count"))
            likes = normalize.parse_int(reel.get("likes") or reel.get("like_count") or reel.get("reaction_count"))
            if views > 0:
                is_candidate = views >= min_views
            else:
                is_candidate = min_likes_enrich <= 0 or likes > min_likes_enrich
            if not is_candidate:
                continue
            if reel.get("author_followers") is not None and views > 0:
                continue
            aurl = _reel_author_url(reel, plat)
            if not aurl:
                continue
            if aurl not in author_jobs:
                author_jobs[aurl] = (ch, [], set())
            author_jobs[aurl][1].append(reel)
            vid = str(reel.get("video_id") or "").strip()
            if vid:
                author_jobs[aurl][2].add(vid)

    if not author_jobs:
        return {}

    resolved_followers: Dict[str, int] = {}
    buckets: Dict[str, List[Tuple[str, List[Dict[str, Any]], set[str]]]] = {}

    for aurl, (ch, reels_list, vids) in author_jobs.items():
        cache_file: Optional[Path] = None
        if cache_dir is not None:
            digest = hashlib.sha256(aurl.encode("utf-8")).hexdigest()[:20]
            cache_file = Path(cache_dir) / f"cdp_{digest}.json"
            if cache_file.exists():
                try:
                    cached = json.loads(cache_file.read_text(encoding="utf-8"))
                    foll = cached.get("followers")
                    vmap = cached.get("views_by_vid") or {}
                    if isinstance(foll, int) and foll > 0:
                        resolved_followers[aurl] = foll
                    for r in reels_list:
                        if r.get("author_followers") is None and isinstance(foll, int) and foll > 0:
                            r["author_followers"] = foll
                        vid = str(r.get("video_id") or "")
                        if normalize.parse_int(r.get("views")) == 0 and vid in vmap:
                            r["views"] = int(vmap[vid])
                    continue
                except Exception:
                    pass
        buckets.setdefault(ch.channel_id, []).append((aurl, reels_list, vids))

    if not buckets:
        return resolved_followers

    lock = threading.Lock()
    js_extract = """(() => {
      const body = (document.body && document.body.innerText) || '';
      const links = Array.from(document.querySelectorAll('a[href*="/reel/"]')).map(a => ({
        href: a.getAttribute('href') || '',
        text: (a.innerText || '').trim()
      }));
      return {url: location.href, header: body.slice(0, 600), bodyText: body.slice(0, 1500), links};
    })()"""

    def _run_bucket(ch_id: str, jobs: List[Tuple[str, List[Dict[str, Any]], set[str]]]) -> None:
        ch = by_channel.get(ch_id, default_ch)
        with runtime.SINGLE_FLIGHT.acquire(f"inflow_profile:{ch.profile_key}"):
            spawned_proc: Optional[subprocess.Popen[bytes]] = None
            client: Optional[Any] = None
            try:
                if cdp_factory is not None:
                    client = cdp_factory(ch.cdp_url or f"ws://127.0.0.1:{ch.cdp_port or 9222}/devtools/page/mock")
                else:
                    ws_url, spawned_proc = _ensure_browser(ch, config)
                    client = CDPClient(ws_url, timeout=15.0)
                client.call("Page.enable")
                client.call("Runtime.enable")

                for aurl, reels_list, vids in jobs:
                    try:
                        tab_url = build_fb_reels_tab_url(aurl)
                        client.call("Page.navigate", {"url": tab_url}, timeout=20.0)
                        time.sleep(2.5)
                        res = client.call("Runtime.evaluate", {"expression": js_extract, "returnByValue": True}, timeout=10.0)
                        val = (res.get("result") or {}).get("value") or {}
                        if detect_auth_or_challenge(str(val.get("url") or ""), str(val.get("bodyText") or "")):
                            break
                        foll, vmap = parse_fb_reels_tab_dom(str(val.get("header") or ""), val.get("links") or [])
                        if vids and not any(v in vmap for v in vids):
                            client.call("Runtime.evaluate", {"expression": "window.scrollBy(0, 1200)"})
                            time.sleep(1.2)
                            res2 = client.call("Runtime.evaluate", {"expression": js_extract, "returnByValue": True}, timeout=10.0)
                            val2 = (res2.get("result") or {}).get("value") or {}
                            foll2, vmap2 = parse_fb_reels_tab_dom(str(val2.get("header") or ""), val2.get("links") or [])
                            foll = foll or foll2
                            vmap.update(vmap2)

                        if foll is not None and foll > 0:
                            with lock:
                                resolved_followers[aurl] = foll
                        for r in reels_list:
                            if r.get("author_followers") is None and foll is not None and foll > 0:
                                r["author_followers"] = foll
                            vid = str(r.get("video_id") or "")
                            if normalize.parse_int(r.get("views")) == 0 and vid in vmap:
                                r["views"] = vmap[vid]

                        if cache_dir is not None and (foll is not None or vmap):
                            digest = hashlib.sha256(aurl.encode("utf-8")).hexdigest()[:20]
                            runtime.atomic_write_json(
                                Path(cache_dir) / f"cdp_{digest}.json",
                                {"author_url": aurl, "followers": foll, "views_by_vid": vmap},
                            )
                    except Exception:
                        continue
            finally:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
                if spawned_proc is not None:
                    try:
                        spawned_proc.terminate()
                    except Exception:
                        pass

    workers = max(1, min(config.max_workers, len(buckets)))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_run_bucket, ch_id, jobs) for ch_id, jobs in buckets.items()]
        for fut in futs:
            fut.result()

    return resolved_followers


def enrich_author_followers(
    captures: List[Dict[str, Any]],
    *,
    min_views: int = 0,
    cache_dir: Optional[Path] = None,
) -> Dict[str, int]:
    """Backward-compatible wrapper around enrich_candidates_via_glasser."""
    return enrich_candidates_via_glasser(captures, min_views=min_views, cache_dir=cache_dir)
