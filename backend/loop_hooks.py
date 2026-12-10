"""Register backend Postgres, telemetry, blob, and agent-mode hooks into loop."""

from __future__ import annotations

from typing import Any, Callable

_INSTALLED = False


def _glasser_runner(**kwargs: Any) -> dict[str, Any]:
    from backend.telemetry import cost_control

    return cost_control.run_glasser_tracked(**kwargs)


def _on_cost_event(**kwargs: Any) -> None:
    from backend.telemetry import cost_control

    cost_control.record_cost_event(**kwargs)


def _submit_fn(executor: Any, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    from backend.telemetry import cost_control

    return cost_control.submit_with_context(executor, fn, *args, **kwargs)


def _blob_put(key: str, data: bytes, content_type: str) -> None:
    from backend import blobs

    blobs.put(key, data, content_type=content_type)


def _default_agent_mode() -> str:
    from backend.agent import get_backend_agent_mode

    return get_backend_agent_mode()


def install_loop_hooks() -> None:
    """Idempotently wire backend adapters into loop's runtime and cache store."""
    global _INSTALLED
    if _INSTALLED:
        return
    from backend.loop_store import PostgresCacheStore
    from loop.viral_analyzer import cache, runtime

    runtime.configure_hooks(
        glasser_runner=_glasser_runner,
        on_cost_event=_on_cost_event,
        submit_fn=_submit_fn,
        blob_put=_blob_put,
        default_agent_mode=_default_agent_mode,
    )
    cache.set_default_store(PostgresCacheStore())
    _INSTALLED = True
