"""[sparelot] v14 冻结三账户矩阵（1 亿元 3% 现金 AM：A 原 priority2_5_c3 / B 尾部松余额轮转补手 / C 头部松余额轮转补手对照）。"""
import json
from pathlib import Path
import sys

from verify import require, verify

CAP = 100_000_000
SPARELOT_ARMS = (
    ("priority2_5_c3", "priority2"),
    ("spareB_tail_c3", "priority2_spareB"),
    ("spareC_head_c3", "priority2_spareC"),
)


def configs():
    rows = []
    for name, policy in SPARELOT_ARMS:
        rows.append([
            name, CAP, "morning", "pre", "sz", 0.97, 1, 5,
            0, 0, 0, 0, 0, 0, policy,
        ])
    require(len(rows) == 3, "fixed 3-account sparelot grid")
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
                    sparelot_v14=True,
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
