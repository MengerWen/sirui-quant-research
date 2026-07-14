from __future__ import annotations

import os
import sys
from pathlib import Path


LOWLAT_ROOT = Path(__file__).resolve().parents[2]
RESEARCH_ROOT = LOWLAT_ROOT.parent
REPO_ROOT = RESEARCH_ROOT.parent


def _environment_path(name: str, fallback: Path) -> Path:
    value = os.environ.get(name)
    path = Path(value).expanduser() if value else fallback
    return path.resolve()


DEFAULT_OUTPUT_ROOT = (
    _environment_path("SIRUI_OUTPUT_ROOT", REPO_ROOT / "outputs") / "lowlat"
).resolve()
DEFAULT_DATASET_ROOT = _environment_path(
    "SIRUI_DATASET_ROOT",
    REPO_ROOT / "data" / "rql2_tick_20240102_20260622",
)
DEFAULT_SNAPSHOT_SRC = REPO_ROOT / "lv2_snapshot_workspace" / "src"


def ensure_snapshot_on_path(snapshot_src: str | Path = DEFAULT_SNAPSHOT_SRC) -> Path:
    path = Path(snapshot_src)
    if not path.exists():
        raise FileNotFoundError(f"snapshot source directory not found: {path}")
    text = str(path)
    if text not in sys.path:
        sys.path.insert(0, text)
    return path


def output_dir(code: str, date: str, *, output_root: str | Path = DEFAULT_OUTPUT_ROOT) -> Path:
    return Path(output_root) / f"code={code}" / f"date={date}"
