"""Shared pure-stdlib Chrome DevTools Protocol (CDP) client and browser launcher."""

from __future__ import annotations

import base64
from collections import deque
import json
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import time
from typing import Any, Deque, Dict, List, Optional, Tuple
from urllib.parse import urlparse
import urllib.request

from loop.viral_analyzer.utils import slugify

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


def _ensure_browser(
    channel: Any,
    config: Any,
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


ensure_browser = _ensure_browser
