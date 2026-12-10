"""Agent mode selector routing prompt interactions between `acp` and `cloud` (Qwen auto)."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple

from loop.agent.acp import ACPClient, ACPError
from loop.agent.cloud import CloudAgentClient, CloudAgentError

VALID_AGENT_MODES = ("acp", "cloud")

AGENT_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "agy",
        "label": "Antigravity (agy)",
        "command": ["agy", "acp"],
        "detect": "agy",
        "login_hint": "agy",
        "note": "Gemini/Antigravity CLI ở chế độ ACP.",
    },
    {
        "id": "opencode",
        "label": "OpenCode",
        "command": ["opencode", "acp"],
        "detect": "opencode",
        "login_hint": "opencode auth login",
        "note": "Agent mặc định trong repo.",
    },
    {
        "id": "claude",
        "label": "Claude Code",
        "command": ["npx", "-y", "@zed-industries/claude-code-acp"],
        "detect": "npx",
        "login_hint": "claude",
        "note": "Lần đầu sẽ tải ACP adapter qua npx.",
    },
    {
        "id": "codex",
        "label": "Codex",
        "command": ["npx", "-y", "@zed-industries/codex-acp"],
        "detect": "npx",
        "login_hint": "codex login",
        "note": "Lần đầu sẽ tải ACP adapter qua npx.",
    },
]

_MACHO_MAGICS = {
    b"\xcf\xfa\xed\xfe",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xfe\xed\xfa\xce",
    b"\xca\xfe\xba\xbe",
}
_ELF_MAGIC = b"\x7fELF"


def _check_agent_binary(binary_name: str) -> Tuple[bool, Optional[str]]:
    """Verify binary exists in PATH and matches the host OS executable format."""
    if binary_name == "agy" and os.environ.get("AGY_HOST_BRIDGE", "").strip():
        return True, None
    resolved = shutil.which(binary_name)
    if not resolved:
        return False, None
    if os.path.isfile(resolved):
        try:
            with open(resolved, "rb") as fh:
                magic = fh.read(4)
        except OSError:
            return True, None
        if sys.platform.startswith("linux") and magic in _MACHO_MAGICS:
            return (
                False,
                f"Binary '{binary_name}' tại {resolved} là định dạng macOS (Mach-O), "
                f"không thể chạy trong container Linux (Exec format error).",
            )
        if sys.platform == "darwin" and magic == _ELF_MAGIC:
            return (
                False,
                f"Binary '{binary_name}' tại {resolved} là định dạng Linux (ELF), "
                f"không thể chạy trên macOS (Exec format error).",
            )
    return True, None


def resolve_agent(agent_id: str, model: Optional[str] = None) -> Dict[str, Any]:
    for preset in AGENT_PRESETS:
        if preset["id"] == agent_id:
            ok, reason = _check_agent_binary(preset["detect"])
            if not ok:
                raise ACPError(
                    reason
                    or (
                        f"Không tìm thấy harness '{preset['label']}' trên máy. "
                        f"Cài đặt rồi thử lại (gợi ý đăng nhập: {preset['login_hint']})."
                    )
                )
            result = dict(preset)
            if agent_id == "agy":
                selected_model = (model or os.environ.get("VIRAL_APP_AGY_MODEL", "")).strip()
                if selected_model:
                    result["model"] = selected_model
                    result["command"] = ["agy", "--model", selected_model, "acp"]
            return result
    raise ACPError(f"Harness không hợp lệ: {agent_id}")


def configured_agent() -> Dict[str, Any]:
    """Harness from VIRAL_APP_AGENT, else the first installed preset."""
    agent_id = os.environ.get("VIRAL_APP_AGENT")
    if agent_id:
        try:
            return resolve_agent(agent_id)
        except ACPError:
            pass
    for preset in AGENT_PRESETS:
        if _check_agent_binary(preset["detect"])[0]:
            return resolve_agent(preset["id"])
    raise ACPError("Không tìm thấy harness nào trên máy (agy, opencode, claude, codex).")


def resolve_agent_mode(mode: Optional[str] = None) -> str:
    """Resolve and validate agent interaction mode (`acp` or `cloud`)."""
    selected = (mode or os.environ.get("AGENT_MODE") or "acp").strip().lower()
    if selected not in VALID_AGENT_MODES:
        raise ValueError(f"Invalid agent mode {selected!r}; expected one of {VALID_AGENT_MODES}.")
    return selected


def resolve_effective_agent_mode(mode: Optional[str] = None, agent_id: Optional[str] = None) -> Optional[str]:
    """Resolve agent mode for loop pipelines: explicit `mode`, `AGENT_MODE`, host default, or ACP if `agent_id`."""
    if mode or os.environ.get("AGENT_MODE"):
        return resolve_agent_mode(mode)
    from loop.viral_analyzer import runtime

    host_mode = runtime.get_default_agent_mode()
    if host_mode:
        return host_mode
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
    "AGENT_PRESETS",
    "CloudAgentClient",
    "CloudAgentError",
    "VALID_AGENT_MODES",
    "configured_agent",
    "resolve_agent",
    "resolve_agent_mode",
    "resolve_effective_agent_mode",
    "run_agent_prompt",
]
