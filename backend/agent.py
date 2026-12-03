"""Backend agent selector — routes backend agent interactions through `cloud` mode (Qwen auto)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from tools.loop.agent import cloud as cloud_agent
from tools.loop.agent.agent import resolve_agent_mode, run_agent_prompt

BACKEND_AGENT_MODE = resolve_agent_mode(os.environ.get("BACKEND_AGENT_MODE") or "cloud")


def get_backend_agent_mode() -> str:
    """Return the active agent interaction mode for backend services (`cloud` by default)."""
    return BACKEND_AGENT_MODE


def run_backend_agent(
    prompt: str,
    *,
    system_prompt: Optional[str] = None,
    model: Optional[str] = None,
    timeout_sec: float = 120.0,
    log: Optional[Callable[[str], None]] = None,
    cwd: Optional[Path] = None,
    agent_id: Optional[str] = None,
) -> Optional[str]:
    """Execute an agent prompt using the backend's selected agent mode (`cloud`)."""
    return run_agent_prompt(
        prompt,
        mode=BACKEND_AGENT_MODE,
        agent_id=agent_id,
        model=model,
        cwd=cwd,
        log=log,
        timeout_sec=timeout_sec,
        system_prompt=system_prompt,
    )


def chat_completion(
    prompt: str,
    *,
    system_prompt: Optional[str] = None,
    model: Optional[str] = None,
    timeout: float = 45.0,
) -> Dict[str, Any]:
    """Structured chat completion for backend endpoints using the cloud agent."""
    if BACKEND_AGENT_MODE == "cloud":
        return cloud_agent.qwen_chat_completion(
            prompt,
            system_prompt=system_prompt,
            model=model,
            timeout=timeout,
        )
    reply = run_backend_agent(prompt, system_prompt=system_prompt, model=model, timeout_sec=timeout) or ""
    return {"model": model or BACKEND_AGENT_MODE, "reply": reply}
