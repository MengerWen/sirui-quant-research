from __future__ import annotations

import os
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parents[1]
TEMP_PARENT = (
    Path(REPO_ROOT.anchor) / ".pt"
    if os.name == "nt"
    else REPO_ROOT / ".pytest_tmp"
)
TEMP_PARENT.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("SIRUI_REPO_ROOT", str(REPO_ROOT))
os.environ.setdefault("SIRUI_OUTPUT_ROOT", str(TEMP_PARENT / "outputs"))
os.environ.setdefault("SIRUI_SCRATCH_ROOT", str(TEMP_PARENT / "scratch"))
SRC = ROOT / "src"
LOWLAT_SRC = ROOT.parent / "lowlat" / "src"
SNAPSHOT_SRC = ROOT.parents[1] / "lv2_snapshot_workspace" / "src"
for path in [SRC, LOWLAT_SRC, SNAPSHOT_SRC]:
    text = str(path)
    if text not in sys.path:
        sys.path.insert(0, text)


def pytest_configure(config) -> None:
    """Make the documented repository-root pytest invocation self-contained."""

    # Legacy attention tests intentionally use paths such as ``configs/...``;
    # their public test entry point is the AlgoBench project root regardless
    # of the shell directory used to invoke pytest.
    os.chdir(ROOT)

    # Some Windows developer machines expose a system pytest temp directory
    # that exists but is not readable by the current process.  Keep test-only
    # files under the submodule and use a short path to avoid MAX_PATH issues.
    if config.option.basetemp is None:
        config.option.basetemp = str(TEMP_PARENT / "a")
