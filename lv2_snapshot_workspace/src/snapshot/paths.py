from __future__ import annotations

import os
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = PROJECT_ROOT.parent


def _environment_path(name: str, fallback: Path) -> Path:
    value = os.environ.get(name)
    path = Path(value).expanduser() if value else fallback
    return path.resolve()


DATASET_ROOT = _environment_path(
    "SIRUI_DATASET_ROOT",
    REPO_ROOT / "data" / "rql2_tick_20240102_20260622",
)
OUTPUT_BASE = _environment_path("SIRUI_OUTPUT_ROOT", REPO_ROOT / "outputs")
DEFAULT_OUTPUT_ROOT = (OUTPUT_BASE / "lv2_snapshot_workspace").resolve()
