"""Pure-stdlib short URL / redirect resolution with IPv4-first HTTP handlers."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import http.client
import re
import socket
from typing import Any, Dict, List, Optional, Sequence
import urllib.error
from urllib.parse import parse_qs, urljoin, urlparse
import urllib.request

FACEBOOK_SHORT_MARKERS = (
    "facebook.com/share/",
    "fb.com/share/",
    "fb.watch/",
)

TIKTOK_SHORT_MARKERS = (
    "vm.tiktok.com/",
    "vt.tiktok.com/",
    "tiktok.com/t/",
)

INSTAGRAM_SHORT_MARKERS = (
    "instagram.com/share/",
    "instagr.am/",
)

GOOGLE_SHORT_MARKERS = ("google.com/goto",)

SHORT_REDIRECT_MARKERS = (
    *FACEBOOK_SHORT_MARKERS,
    *TIKTOK_SHORT_MARKERS,
    *INSTAGRAM_SHORT_MARKERS,
    *GOOGLE_SHORT_MARKERS,
)

_HTML_CANONICAL_PATTERNS = (
    re.compile(r'<meta[^>]+property=["\']og:url["\'][^>]+content=["\']([^"\']+)["\']', re.I),
    re.compile(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:url["\']', re.I),
    re.compile(r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\']([^"\']+)["\']', re.I),
    re.compile(r'<link[^>]+href=["\']([^"\']+)["\'][^>]+rel=["\']canonical["\']', re.I),
)


def is_short_redirect_url(url: str) -> bool:
    """Return True if URL matches a known short/redirect domain or path."""
    parsed = urlparse(url)
    target = f"{parsed.netloc}{parsed.path}".lower() if parsed.netloc else url.lower()
    return any(x in target for x in SHORT_REDIRECT_MARKERS)


def _ipv4_first_create_connection(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    host, port = address
    infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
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


def install_ipv4_opener() -> None:
    """Install a process-wide urllib opener that uses IPv4 only (avoids IPv6 stalls)."""
    urllib.request.install_opener(urllib.request.build_opener(_IPv4FirstHTTPHandler, _IPv4FirstHTTPSHandler))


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


def resolve_video_redirects(
    raw_videos: Sequence[Dict[str, Any]],
    *,
    drop_unresolved: bool = True,
    max_workers: int = 8,
) -> List[Dict[str, Any]]:
    """Resolve short/redirect video and author URLs (incl. `google.com/goto` / `@goto`) in parallel."""
    from loop.viral_analyzer.collect.platforms import detect_platform, social_handle

    redirect_urls = list({
        u
        for v in raw_videos
        for u in (
            str(v.get("author_url") or "").strip(),
            str(v.get("url") or v.get("reel_url") or "").strip(),
        )
        if u and is_short_redirect_url(u)
    })
    resolved_map: Dict[str, str] = {}
    if redirect_urls:
        with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(redirect_urls)))) as pool:
            for raw_u, res in zip(redirect_urls, pool.map(resolve_short_url, redirect_urls)):
                resolved_map[raw_u] = res

    cleaned: List[Dict[str, Any]] = []
    for v in raw_videos:
        v_copy = dict(v)
        raw_vurl = str(v_copy.get("url") or v_copy.get("reel_url") or "").strip()
        if raw_vurl in resolved_map:
            res_vurl = resolved_map[raw_vurl]
            if not res_vurl or is_short_redirect_url(res_vurl):
                if drop_unresolved:
                    continue
            else:
                v_copy["url"] = res_vurl
                v_copy["reel_url"] = res_vurl
                res_plat = detect_platform(res_vurl)
                if res_plat and res_plat != "web":
                    v_copy["platform"] = res_plat

        raw_aurl = str(v_copy.get("author_url") or "").strip()
        if raw_aurl in resolved_map:
            res_raw = resolved_map[raw_aurl]
            if not res_raw or is_short_redirect_url(res_raw):
                if drop_unresolved:
                    v_copy["author_url"] = ""
                    if str(v_copy.get("author_handle") or "").lower() == "goto":
                        v_copy["author_handle"] = ""
            else:
                res_handle, res_aurl = social_handle(res_raw)
                target_aurl = res_aurl or res_raw
                v_copy["author_url"] = target_aurl
                if not v_copy.get("author_handle") or str(v_copy.get("author_handle")).lower() == "goto":
                    v_copy["author_handle"] = res_handle
                res_plat = detect_platform(target_aurl)
                if res_plat and res_plat != "web":
                    v_copy["platform"] = res_plat
        elif is_short_redirect_url(raw_aurl) and drop_unresolved:
            continue
        cleaned.append(v_copy)
    return cleaned


__all__ = [
    "FACEBOOK_SHORT_MARKERS",
    "GOOGLE_SHORT_MARKERS",
    "INSTAGRAM_SHORT_MARKERS",
    "SHORT_REDIRECT_MARKERS",
    "install_ipv4_opener",
    "resolve_video_redirects",
    "TIKTOK_SHORT_MARKERS",
    "is_short_redirect_url",
    "resolve_short_url",
]
