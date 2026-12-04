"""Unified agent interaction package supporting ACP (`acp.py`) and Cloud (`cloud.py`)."""

from tools.loop.agent.acp import ACPClient, ACPError
from tools.loop.agent.agent import VALID_AGENT_MODES, resolve_agent_mode, resolve_effective_agent_mode, run_agent_prompt
from tools.loop.agent.cloud import CloudAgentClient, CloudAgentError, load_qwen_chat_config, qwen_chat_completion
from tools.loop.agent.decisions import load_gemini_api_key, system_one

__all__ = [
    "ACPClient",
    "ACPError",
    "CloudAgentClient",
    "CloudAgentError",
    "VALID_AGENT_MODES",
    "load_gemini_api_key",
    "load_qwen_chat_config",
    "qwen_chat_completion",
    "resolve_agent_mode",
    "resolve_effective_agent_mode",
    "run_agent_prompt",
    "system_one",
]
