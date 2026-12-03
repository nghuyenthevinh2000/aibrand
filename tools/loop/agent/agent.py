"""Agent mode selector routing prompt interactions between `acp` and `cloud` (Qwen auto)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Optional

from tools.loop.agent.acp import ACPClient, ACPError
from tools.loop.agent.cloud import CloudAgentClient, CloudAgentError

VALID_AGENT_MODES = ("acp", "cloud")


def resolve_agent_mode(mode: Optional[str] = None) -> str:
    """Resolve and validate agent interaction mode (`acp` or `cloud`)."""
    selected = (mode or os.environ.get("AGENT_MODE") or "acp").strip().lower()
    if selected not in VALID_AGENT_MODES:
        raise ValueError(f"Invalid agent mode {selected!r}; expected one of {VALID_AGENT_MODES}.")
    return selected


def resolve_effective_agent_mode(mode: Optional[str] = None, agent_id: Optional[str] = None) -> Optional[str]:
    """Resolve agent mode for loop pipelines: explicit `mode`, `AGENT_MODE`, backend default, or ACP if `agent_id`."""
    if mode or os.environ.get("AGENT_MODE"):
        return resolve_agent_mode(mode)
    try:
        from backend.agent import get_backend_agent_mode

        return get_backend_agent_mode()
    except Exception:
        return "acp" if agent_id else None


def run_agent_prompt(
    prompt: str,
    *,
    mode: Optional[str] = None,
    agent_id: Optional[str] = None,
    model: Optional[str] = None,
    cwd: Optional[Path] = None,
    log: Optional[Callable[[str], None]] = None,
    timeout_sec: float = 180.0,
    system_prompt: Optional[str] = None,
) -> Optional[str]:
    """Run a single prompt turn via the selected agent mode (`acp` or `cloud`)."""
    selected = resolve_agent_mode(mode)
    if selected == "cloud":
        client = CloudAgentClient(
            model=model or "auto",
            timeout_sec=timeout_sec,
            log=log,
            system_prompt=system_prompt,
        )
        client.initialize()
        sid = client.new_session()
        return client.prompt(sid, prompt)

    if not agent_id:
        return None
    from backend.research_engine.research import _harness_lock, resolve_agent

    with _harness_lock(log or (lambda _msg: None)):
        preset = resolve_agent(agent_id, model=model)
        acp_client = ACPClient(preset["command"], cwd=cwd or Path.cwd(), timeout_sec=timeout_sec, log=log)
        try:
            acp_client.initialize()
            sid = acp_client.new_session()
            return acp_client.prompt(sid, prompt)
        finally:
            acp_client.close()


__all__ = [
    "ACPClient",
    "ACPError",
    "CloudAgentClient",
    "CloudAgentError",
    "VALID_AGENT_MODES",
    "resolve_agent_mode",
    "resolve_effective_agent_mode",
    "run_agent_prompt",
]
