"""Shared, pure-stdlib (+ lazy yt-dlp/imageio-ffmpeg) utility functions for viral_analyzer."""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
from typing import Any, Dict, List, Optional
import unicodedata
import urllib.error
from urllib.parse import parse_qs, urljoin, urlparse
import urllib.request

FFMPEG_BIN = "/opt/homebrew/bin/ffmpeg"

SHORT_REDIRECT_MARKERS = (
    "facebook.com/share/",
    "fb.com/share/",
    "fb.watch/",
    "vm.tiktok.com/",
    "vt.tiktok.com/",
    "tiktok.com/t/",
    "instagram.com/share/",
    "instagr.am/",
    "google.com/goto",
)

_HTML_CANONICAL_PATTERNS = (
    re.compile(r'<meta[^>]+property=["\']og:url["\'][^>]+content=["\']([^"\']+)["\']', re.I),
    re.compile(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:url["\']', re.I),
    re.compile(r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\']([^"\']+)["\']', re.I),
    re.compile(r'<link[^>]+href=["\']([^"\']+)["\'][^>]+rel=["\']canonical["\']', re.I),
)


# -- Short URL & Redirect Resolution ----------------------------------------

def is_short_redirect_url(url: str) -> bool:
    """Return True if URL matches a known short/redirect domain or path."""
    parsed = urlparse(url)
    target = f"{parsed.netloc}{parsed.path}".lower() if parsed.netloc else url.lower()
    return any(x in target for x in SHORT_REDIRECT_MARKERS)


def _ipv4_first_create_connection(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    host, port = address
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    infos.sort(key=lambda item: 0 if item[0] == socket.AF_INET else 1)
    last_err: Optional[Exception] = None
    for af, socktype, proto, _canon, sa in infos:
        sock = None
        try:
            sock = socket.socket(af, socktype, proto)
            if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sa)
            return sock
        except OSError as exc:
            last_err = exc
            if sock is not None:
                sock.close()
    if last_err is not None:
        raise last_err
    raise OSError(f"getaddrinfo returned an empty list for {address!r}")


class _IPv4FirstHTTPConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = _ipv4_first_create_connection((self.host, self.port), self.timeout, self.source_address)


class _IPv4FirstHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        sock = _ipv4_first_create_connection((self.host, self.port), self.timeout, self.source_address)
        server_hostname = self._tunnel_host if self._tunnel_host else self.host
        self.sock = self._context.wrap_socket(sock, server_hostname=server_hostname)


class _IPv4FirstHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_IPv4FirstHTTPConnection, req)


class _IPv4FirstHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_IPv4FirstHTTPSConnection, req)


def _unwrap_redirect_target(current: str, candidate: str) -> str:
    next_url = urljoin(current, candidate)
    parsed_next = urlparse(next_url)
    path_stripped = parsed_next.path.rstrip("/")
    if path_stripped in {"/login", "/login.php"}:
        nxt = parse_qs(parsed_next.query).get("next")
        if nxt and nxt[0]:
            return urljoin(current, nxt[0])
    if parsed_next.netloc.lower() == "l.facebook.com" and path_stripped == "/l.php":
        u_param = parse_qs(parsed_next.query).get("u")
        if u_param and u_param[0]:
            return urljoin(current, u_param[0])
    return next_url


def resolve_short_url(url: str, timeout: float = 8.0) -> str:
    """Resolve short/redirect URLs (fb.watch, facebook.com/share/*, vm.tiktok.com, google.com/goto) to target URL."""
    if not url or not is_short_redirect_url(url):
        return url

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_IPv4FirstHTTPHandler, _IPv4FirstHTTPSHandler, _NoRedirect)
    current = url
    for _ in range(5):
        try:
            req = urllib.request.Request(
                current,
                headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"},
            )
            body_bytes = b""
            try:
                resp = opener.open(req, timeout=timeout)
                loc = resp.headers.get("Location")
                if not loc:
                    body_bytes = resp.read(65536)
            except urllib.error.HTTPError as exc:
                loc = exc.headers.get("Location")
            if not loc and body_bytes:
                html = body_bytes.decode("utf-8", errors="ignore")
                for pat in _HTML_CANONICAL_PATTERNS:
                    m = pat.search(html)
                    if m:
                        cand = _unwrap_redirect_target(current, m.group(1).strip())
                        parsed_cand = urlparse(cand)
                        if (
                            parsed_cand.scheme in {"http", "https"}
                            and parsed_cand.path.rstrip("/") not in {"/login", "/login.php"}
                            and not is_short_redirect_url(cand)
                        ):
                            loc = cand
                            break
            if not loc:
                break
            current = _unwrap_redirect_target(current, loc)
            if not is_short_redirect_url(current):
                break
        except Exception:
            break
    return current


# -- Video / Audio / Frame Media Utilities ----------------------------------

def ffmpeg_bin() -> str:
    """Resolve the ffmpeg binary path."""
    if Path(FFMPEG_BIN).exists():
        return FFMPEG_BIN
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def download_video_stream(
    url_or_cdn: str,
    target_path: Path,
    is_reel_page: bool = False,
    max_bytes: int = 80 * 1024 * 1024,
) -> bool:
    """Download video stream with direct CDN streaming and yt-dlp fallback."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if not is_reel_page and (url_or_cdn.startswith("http://") or url_or_cdn.startswith("https://")):
        try:
            req = urllib.request.Request(
                url_or_cdn,
                headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"},
            )
            downloaded = 0
            with urllib.request.urlopen(req, timeout=60) as resp, open(target_path, "wb") as out:
                while chunk := resp.read(64 * 1024):
                    out.write(chunk)
                    downloaded += len(chunk)
                    if downloaded >= max_bytes:
                        break
            return target_path.exists() and target_path.stat().st_size > 1000
        except Exception:
            pass

    try:
        from yt_dlp import YoutubeDL

        with YoutubeDL({
            "outtmpl": str(target_path),
            "format": "best[ext=mp4]/best",
            "quiet": True,
            "noplaylist": True,
        }) as ydl:
            ydl.download([url_or_cdn])
        if target_path.exists() and target_path.stat().st_size > 1000:
            return True
    except Exception:
        pass

    cmd = [
        "uv", "run", "yt-dlp",
        "--skip-download", "false",
        "-f", "best[ext=mp4]/best",
        "-o", str(target_path),
        "--quiet",
        url_or_cdn,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
        return res.returncode == 0 and target_path.exists() and target_path.stat().st_size > 1000
    except Exception:
        return False


def extract_audio_ffmpeg(
    video_path: Path,
    audio_path: Path,
    max_duration_sec: int = 180,
    sample_rate: int = 16000,
) -> bool:
    """Extract lightweight mono WAV audio capped at max_duration_sec."""
    cmd = [
        ffmpeg_bin(),
        "-y",
        "-i", str(video_path),
        "-vn",
        "-ar", str(sample_rate),
        "-ac", "1",
        "-t", str(max_duration_sec),
        str(audio_path),
    ]
    proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return proc.returncode == 0 and audio_path.exists() and audio_path.stat().st_size > 100


def extract_video_frames(video_path: Path, frame_dir: Path, count: int = 4) -> List[Path]:
    """Sample up to `count` frames (one every 3s) from a local video with FFmpeg."""
    frame_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_bin(),
        "-y",
        "-i", str(video_path),
        "-vf", "fps=1/3,scale=720:-2",
        "-frames:v", str(count),
        str(frame_dir / "frame_%02d.jpg"),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        return []
    return sorted(frame_dir.glob("frame_*.jpg"))


def video_duration_sec(video_path: Path) -> float:
    """Return video duration in seconds via ffprobe, or 0.0 on failure."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return 0.0
    try:
        res = subprocess.run(
            [
                ffprobe, "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(video_path),
            ],
            capture_output=True, text=True, timeout=5.0, check=False,
        )
        return max(0.0, float((res.stdout or "").strip() or 0.0))
    except Exception:
        return 0.0


# -- Text / JSON / Env Helpers ----------------------------------------------

def strip_accents(text: str) -> str:
    """Convert Vietnamese/Unicode text to ASCII-folded text (preserving d/D for đ/Đ)."""
    replaced = (text or "").replace("đ", "d").replace("Đ", "D")
    return "".join(
        ch for ch in unicodedata.normalize("NFD", replaced)
        if unicodedata.category(ch) != "Mn"
    )


def slugify(text: str, default: str = "item") -> str:
    """Convert Unicode/Vietnamese text into a lowercase ASCII URL/filename slug."""
    ascii_text = strip_accents(text).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-") or default


def extract_json_candidates(text: str) -> List[str]:
    """Extract candidate JSON substrings (raw, fenced code blocks, [...] and {...})."""
    text = text.strip()
    candidates = [text]
    candidates.extend(re.findall(r"```(?:json)?\s*(.*?)```", text, re.S | re.I))
    start, end = text.find("["), text.rfind("]")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    return candidates


def parse_json_object(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    """Parse the first JSON object embedded in a raw string, or return None."""
    match = re.search(r"\{[\s\S]*\}", raw or "")
    if not match:
        return None
    parsed = json.loads(match.group(0))
    return parsed if isinstance(parsed, dict) else None


def load_env_file(path: Optional[Path]) -> None:
    """Load key=value pairs from a dotenv file into os.environ via setdefault."""
    if not path or not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, val)


__all__ = [
    "FFMPEG_BIN",
    "SHORT_REDIRECT_MARKERS",
    "download_video_stream",
    "extract_audio_ffmpeg",
    "extract_json_candidates",
    "extract_video_frames",
    "ffmpeg_bin",
    "is_short_redirect_url",
    "load_env_file",
    "parse_json_object",
    "resolve_short_url",
    "slugify",
    "strip_accents",
    "video_duration_sec",
]
