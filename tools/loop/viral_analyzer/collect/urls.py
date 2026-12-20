"""Pure-stdlib short URL / redirect resolution with IPv4-first HTTP handlers."""

from __future__ import annotations

import http.client
import re
import socket
from typing import Optional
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


__all__ = [
    "FACEBOOK_SHORT_MARKERS",
    "GOOGLE_SHORT_MARKERS",
    "INSTAGRAM_SHORT_MARKERS",
    "SHORT_REDIRECT_MARKERS",
    "TIKTOK_SHORT_MARKERS",
    "is_short_redirect_url",
    "resolve_short_url",
]
