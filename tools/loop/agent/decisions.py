"""Gemini Decision 1 (`gemini-decision-1`) client for fast structured judgments."""

from __future__ import annotations

import json
import os
from typing import Any, Dict, Optional
import urllib.request

from tools.loop.agent.cloud import _default_env_files

GEMINI_DECISIONS_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
DEFAULT_DECISION_MODEL = "models/gemini-decision-1"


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
    body = {"model": resolved_model, "input": shared_input, "questions": safe_questions}
    req = urllib.request.Request(
        GEMINI_DECISIONS_URL,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "x-goog-api-key": resolved_key,
            "Content-Type": "application/json",
            "User-Agent": "aibrand/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw_answers = json.loads(resp.read().decode("utf-8")).get("answers") or {}
    return {id_to_key[qid]: ans for qid, ans in raw_answers.items() if qid in id_to_key}
