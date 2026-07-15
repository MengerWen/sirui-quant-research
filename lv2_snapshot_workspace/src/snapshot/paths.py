from __future__ import annotations

import os
from pathlib import Path


def _environment_path(name: str, fallback: Path) -> Path:
    value = os.environ.get(name)
    path = Path(value).expanduser() if value else fallback
    return path.resolve()


def _positive_int_environment(name: str, default: int) -> int:
    value = int(os.environ.get(name, str(default)))
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


_DISCOVERED_REPO_ROOT = Path(__file__).resolve().parents[3]
REPO_ROOT = _environment_path("SIRUI_REPO_ROOT", _DISCOVERED_REPO_ROOT)
PROJECT_ROOT = (REPO_ROOT / "lv2_snapshot_workspace").resolve()

DB_LOGIN_PATH = os.environ.get("SIRUI_DB_LOGIN_PATH", "l2")
DB_NAME = os.environ.get("SIRUI_DB_NAME", "l2")
OUTPUT_BASE = _environment_path("SIRUI_OUTPUT_ROOT", REPO_ROOT / "outputs")
DEFAULT_OUTPUT_ROOT = (OUTPUT_BASE / "lv2_snapshot_workspace").resolve()
SCRATCH_BASE = _environment_path("SIRUI_SCRATCH_ROOT", REPO_ROOT / "scratch")
DEFAULT_SCRATCH_ROOT = (SCRATCH_BASE / "lv2_snapshot_workspace").resolve()
CPU_QUOTA = _positive_int_environment("SIRUI_CPU_QUOTA", 16)
MEM_QUOTA_GIB = _positive_int_environment("SIRUI_MEM_QUOTA_GIB", 128)
