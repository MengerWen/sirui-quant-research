from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
LOWLAT_SRC = ROOT.parent / "lowlat" / "src"
SNAPSHOT_SRC = ROOT.parents[1] / "lv2_snapshot_workspace" / "src"
for path in [SRC, LOWLAT_SRC, SNAPSHOT_SRC]:
    text = str(path)
    if text not in sys.path:
        sys.path.insert(0, text)
