"""[replacebase] v25 冻结三账户补齐矩阵（仅新跑真正缺失的 20M/30M/50M 原 prefund priority2_5_c2 [A2]；其余 17 户全只读验签复用）。"""
import json
from pathlib import Path
import sys

from verify import require, verify

MISSING_A2_SCALES = (
    ("20m", 20_000_000),
    ("30m", 30_000_000),
    ("50m", 50_000_000),
)

ALL_SCALES = (
    ("20m", 20_000_000),
    ("30m", 30_000_000),
    ("50m", 50_000_000),
    ("100m", 100_000_000),
)


def configs():
    rows = []
    for tag, cap in MISSING_A2_SCALES:
        rows.append([
            f"priority2_5_c2_{tag}", cap, "morning", "pre", "sz", 0.98, 1, 5,
            0, 0, 0, 0, 0, 0, "priority2",
        ])
    require(len(rows) == 3, "fixed 3-account missing A2 grid (20M/30M/50M; all other 17 accounts reused read-only)")
    return rows


def run(root, work, action):
    require(root.name in ("pilot", "full"), "registered length")
    if action == "grid":
        root.mkdir(parents=True, exist_ok=True)
        rows = configs()
        (root / "grid.cfg").write_text("".join(" ".join(map(str, r)) + "\n" for r in rows), encoding="utf-8")
        (root / "trial-design.json").write_text(
            json.dumps(
                dict(
                    configs=rows,
                    model_fits=0,
                    max_date="2025-09-30",
                    sessions=24 if root.name == "pilot" else 308,
                    replacebase_v25=True,
                ),
                allow_nan=False,
            )
            + "\n",
            encoding="utf-8",
        )
    else:
        require(action == "check", "phase")
        verify(root / "daily.csv", work, root, root, skip_parity=True, pilot=root.name == "pilot")


if __name__ == "__main__":
    run(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
