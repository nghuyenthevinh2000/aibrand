"""Gemini Decision 2 (`gemini-decision-2`) client for fast structured judgments."""

from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
from typing import Any, Dict, Optional
import urllib.request

from loop.agent.cloud import _default_env_files

GEMINI_DECISIONS_HOST = "generativelanguage.googleapis.com"
GEMINI_DECISIONS_PATH = "/v1beta/decisions"
GEMINI_DECISIONS_URL = f"https://{GEMINI_DECISIONS_HOST}{GEMINI_DECISIONS_PATH}"
DEFAULT_DECISION_MODEL = "models/gemini-decision-2"


def load_gemini_api_key() -> str:
    """Read GEMINI_API_KEY from env or repo .env files."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if key:
        return key
    for env_path in _default_env_files():
        if not env_path.exists():
            continue
        try:
            for raw in env_path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if line.startswith("export "):
                    line = line[7:].strip()
                if line.startswith("GEMINI_API_KEY="):
                    val = line.split("=", 1)[1].strip().strip("\"'")
                    if val:
                        return val
        except Exception:
            continue
    return ""


def _post_json_ipv4_first(url_host: str, url_path: str, payload: bytes, headers: Dict[str, str], timeout: float) -> bytes:
    """POST JSON preferring IPv4 to avoid stalled IPv6 SYN-SENT hangs, with urllib fallback."""
    try:
        ipv4 = socket.getaddrinfo(url_host, 443, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
    except OSError:
        ipv4 = ""
    if ipv4:
        conn = http.client.HTTPSConnection(url_host, 443, timeout=timeout)
        try:
            raw_sock = socket.create_connection((ipv4, 443), timeout=timeout)
            conn.sock = ssl.create_default_context().wrap_socket(raw_sock, server_hostname=url_host)
            conn.request("POST", url_path, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status >= 400:
                raise urllib.error.HTTPError(GEMINI_DECISIONS_URL, resp.status, resp.reason, resp.headers, None)
            return raw
        finally:
            conn.close()

    req = urllib.request.Request(GEMINI_DECISIONS_URL, data=payload, method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def system_one(
    state: Any,
    questions: Dict[str, Dict[str, Any]],
    *,
    model: str = DEFAULT_DECISION_MODEL,
    timeout: float = 90.0,
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Call Gemini Decisions API (`/v1beta/decisions`) and return the `answers` mapping."""
    resolved_key = (api_key if api_key is not None else load_gemini_api_key()).strip()
    if not resolved_key:
        raise ValueError("GEMINI_API_KEY is not configured.")
    resolved_model = model if model.startswith("models/") else f"models/{model}"
    shared_input = state if isinstance(state, str) else json.dumps(state, ensure_ascii=False)
    id_to_key = {f"q_{i}": k for i, k in enumerate(questions.keys())}
    safe_questions = {qid: questions[k] for qid, k in id_to_key.items()}
    body = json.dumps({"model": resolved_model, "input": shared_input, "questions": safe_questions}).encode("utf-8")
    headers = {
        "x-goog-api-key": resolved_key,
        "Content-Type": "application/json",
        "User-Agent": "aibrand/1.0",
    }
    raw = _post_json_ipv4_first(GEMINI_DECISIONS_HOST, GEMINI_DECISIONS_PATH, body, headers, timeout)
    raw_answers = json.loads(raw.decode("utf-8")).get("answers") or {}
    return {id_to_key[qid]: ans for qid, ans in raw_answers.items() if qid in id_to_key}
