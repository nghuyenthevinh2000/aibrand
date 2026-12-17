"""Centralized video engine for AIBrand: brand, motion_library, edit, sound, analyze, generate."""

from __future__ import annotations

import functools
import os
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parents[1]

ENV_CANDIDATES = (
    REPO_ROOT / ".env",
    PACKAGE_DIR / ".env",
    REPO_ROOT / "local" / "deployment-service" / ".env",
    REPO_ROOT / ".agents" / "skills" / "video-editing" / "scripts" / ".env",
)


@functools.lru_cache(maxsize=1)
def load_env() -> None:
    """Load environment variables from gitignored .env files without overwriting existing vars."""
    for env_path in ENV_CANDIDATES:
        if not env_path.is_file():
            continue
        for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip("'\""))


__all__ = ["PACKAGE_DIR", "REPO_ROOT", "ENV_CANDIDATES", "load_env"]
