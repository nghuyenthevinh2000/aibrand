"""Cloud-based agent interaction using Qwen OpenAI-compatible chat completions (`auto` model)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
import base64
import urllib.parse
import urllib.request

_ENV_KEYS = (
    "QWEN_API_KEY",
    "QWEN_OPENAI_COMPATIBLE_ENDPOINT",
    "QWEN_CHAT_MODEL",
    "ASR_MODEL",
)


class CloudAgentError(RuntimeError):
    """Raised when a cloud agent call fails or is misconfigured."""


def _default_env_files() -> List[Path]:
    repo_root = Path(__file__).resolve().parents[3]
    return [
        repo_root / "local" / "deployment-service" / ".env",
        repo_root / "tools" / "app" / "backend" / ".env",
        repo_root / ".env",
        Path(".env"),
    ]


def load_qwen_chat_config(env_files: Optional[List[Path]] = None) -> Dict[str, str]:
    """Load QWEN_API_KEY, QWEN_OPENAI_COMPATIBLE_ENDPOINT, and QWEN_CHAT_MODEL (`auto` default)."""
    cfg = {k: os.environ.get(k, "").strip() for k in _ENV_KEYS}
    for env_path in env_files if env_files is not None else _default_env_files():
        if all(cfg.values()):
            break
        if not env_path.exists():
            continue
        try:
            for raw in env_path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                if "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                if key in cfg and not cfg[key]:
                    cleaned = val.strip().strip("\"'")
                    if cleaned:
                        cfg[key] = cleaned
        except Exception:
            continue
    return {
        "QWEN_API_KEY": cfg["QWEN_API_KEY"],
        "QWEN_OPENAI_COMPATIBLE_ENDPOINT": cfg["QWEN_OPENAI_COMPATIBLE_ENDPOINT"],
        "QWEN_CHAT_MODEL": cfg["QWEN_CHAT_MODEL"],
        "ASR_MODEL": cfg["ASR_MODEL"],
    }


def _build_chat_completions_url(endpoint: str) -> str:
    base = endpoint.strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def qwen_chat_completion(
    prompt: str,
    *,
    system_prompt: Optional[str] = None,
    model: Optional[str] = None,
    timeout: float = 45.0,
    env_files: Optional[List[Path]] = None,
    images: Optional[List[Tuple[bytes, str]]] = None,
) -> Dict[str, Any]:
    """Call Qwen Cloud OpenAI-compatible `/chat/completions` using QWEN_CHAT_MODEL (`auto`)."""
    cfg = load_qwen_chat_config(env_files=env_files)
    api_key = cfg["QWEN_API_KEY"].strip()
    endpoint = cfg["QWEN_OPENAI_COMPATIBLE_ENDPOINT"].strip()
    resolved_model = (model or cfg["QWEN_CHAT_MODEL"] or "auto").strip()
    if not api_key or not endpoint:
        raise ValueError("Qwen Cloud is not configured (missing QWEN_API_KEY or QWEN_OPENAI_COMPATIBLE_ENDPOINT).")

    messages: List[Dict[str, Any]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    content: Any = prompt
    if images:
        content = [{"type": "text", "text": prompt}] + [
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}
            for data, mime in images
        ]
    messages.append({"role": "user", "content": content})

    payload = {
        "model": resolved_model,
        "messages": messages,
    }
    req = urllib.request.Request(
        _build_chat_completions_url(endpoint),
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    choices = data.get("choices") or []
    content = ""
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        content = str(msg.get("content") or "").strip()
    return {
        "model": str(data.get("model") or resolved_model),
        "reply": content,
    }


class CloudAgentClient:
    """Minimal cloud agent client matching ACPClient's initialize/new_session/prompt lifecycle."""

    def __init__(
        self,
        model: Optional[str] = None,
        timeout_sec: float = 120.0,
        log: Optional[Callable[[str], None]] = None,
        system_prompt: Optional[str] = None,
        env_files: Optional[List[Path]] = None,
    ) -> None:
        self.model = model
        self.timeout_sec = timeout_sec
        self.log = log or (lambda _msg: None)
        self.system_prompt = system_prompt
        self.env_files = env_files

    def initialize(self) -> Dict[str, Any]:
        return {"mode": "cloud", "model": self.model or "auto"}

    def new_session(self) -> str:
        return "cloud"

    def prompt(self, _session_id: str, text: str, images: Optional[List[Tuple[bytes, str]]] = None, **_kwargs: Any) -> str:
        try:
            res = qwen_chat_completion(
                text,
                system_prompt=self.system_prompt,
                model=self.model,
                timeout=self.timeout_sec,
                env_files=self.env_files,
                images=images,
            )
            return str(res.get("reply") or "")
        except Exception as exc:
            raise CloudAgentError(f"Cloud agent error: {exc}") from exc

    def close(self) -> None:
        pass
