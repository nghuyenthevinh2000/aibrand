"""Composable Lego runner supporting sequential steps, parallel fan-out, and live progress."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Sequence, Union

from loop.viral_analyzer import runtime
from loop.viral_analyzer.pipeline.registry import StepFn, get_step
from loop.viral_analyzer.research.contracts import PipelineState, StageResult

StepSpec = Union[str, Sequence[str]]
DEFAULT_PROGRESS_PATH = Path("local/research_db/pipeline_progress.json")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_progress(path: Optional[Path], payload: Dict[str, Any]) -> None:
    if path is None:
        return
    payload["updated_at"] = _now_iso()
    runtime.atomic_write_json(path, payload)


def run_pipeline(
    steps: Sequence[StepSpec],
    *,
    config: Optional[Dict[str, Dict[str, Any]]] = None,
    initial_state: Optional[PipelineState] = None,
    registry: Optional[Dict[str, StepFn]] = None,
    max_workers: int = 4,
    progress_path: Optional[Path] = None,
    run_name: str = "pipeline",
) -> PipelineState:
    """Execute a sequence of steps or parallel step groups, merging each StageResult."""
    state = initial_state or PipelineState()
    step_cfg = config or {}
    trace: List[Dict[str, Any]] = []
    groups = [([e] if isinstance(e, str) else list(e)) for e in steps]
    groups = [g for g in groups if g]

    progress: Dict[str, Any] = {
        "run_name": run_name,
        "status": "running",
        "started_at": _now_iso(),
        "updated_at": _now_iso(),
        "finished_at": None,
        "current_stage": None,
        "error": None,
        "stages": [
            {
                "steps": g,
                "status": "pending",
                "elapsed_ms": 0.0,
                "creators": 0,
                "items": 0,
                "hits": 0,
                "misses": 0,
            }
            for g in groups
        ],
    }
    _write_progress(progress_path, progress)

    try:
        for idx, group in enumerate(groups):
            stage_label = " + ".join(group)
            progress["current_stage"] = stage_label
            progress["stages"][idx]["status"] = "running"
            _write_progress(progress_path, progress)

            t0 = time.monotonic()
            if len(group) == 1:
                name = group[0]
                fn = get_step(name, registry=registry)
                results = [(name, fn(state, dict(step_cfg.get(name) or {})))]
            else:
                import importlib
                for name in group:
                    if name in {"saved", "celebrity", "inflow", "keyword", "keyword_trend_7d", "creator_discovery", "hashtag", "content_48h", "channel", "outlier", "video"}:
                        importlib.import_module(f"loop.viral_analyzer.research.{name}")
                fns = [(name, get_step(name, registry=registry)) for name in group]
                with ThreadPoolExecutor(max_workers=min(max_workers, len(fns))) as pool:
                    futs = [(name, pool.submit(fn, state, dict(step_cfg.get(name) or {}))) for name, fn in fns]
                    results = [(name, fut.result()) for name, fut in futs]

            for name, res in results:
                if not isinstance(res, StageResult):
                    raise TypeError(f"Step {name!r} must return StageResult, got {type(res).__name__}")
                state.merge(res)

            entry = {
                "steps": group,
                "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
                "creators": len(state.creators),
                "items": len(state.items),
                "hits": sum(len(r.hits) for _, r in results),
                "misses": sum(len(r.misses) for _, r in results),
            }
            trace.append(entry)
            progress["stages"][idx] = {**entry, "status": "done"}
            _write_progress(progress_path, progress)
    except Exception as exc:
        progress["status"] = "error"
        progress["error"] = str(exc)
        for st in progress["stages"]:
            if st["status"] == "running":
                st["status"] = "error"
        _write_progress(progress_path, progress)
        raise

    progress["status"] = "done"
    progress["current_stage"] = None
    progress["finished_at"] = _now_iso()
    _write_progress(progress_path, progress)

    state.stage_outputs["_trace"] = trace
    return state
