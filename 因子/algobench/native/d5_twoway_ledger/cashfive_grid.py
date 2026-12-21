"""[cashfive] v13 冻结账户矩阵（1 亿元 AM，3%/5% 目标现金档各 base_only / equal_2 / equal_5 / priority2_5）与独立核验入口。"""
import json
from pathlib import Path
import sys

from verify import require, verify

CAP = 100_000_000
CASHFIVE_ARMS = (
    ("base_only_c3",   3, 0.97, 5, "inactive"),
    ("equal_2_c3",     3, 0.97, 2, "equal"),
    ("equal_5_c3",     3, 0.97, 5, "equal"),
    ("priority2_5_c3", 3, 0.97, 5, "priority2"),
    ("base_only_c5",   5, 0.95, 5, "inactive"),
    ("equal_2_c5",     5, 0.95, 2, "equal"),
    ("equal_5_c5",     5, 0.95, 5, "equal"),
    ("priority2_5_c5", 5, 0.95, 5, "priority2"),
)


def configs():
    rows = []
    for name, _cash_pct, stock, pct, policy in CASHFIVE_ARMS:
        rows.append([
            name, CAP, "morning", "pre", "sz", stock, 1, pct,
            0, 0, 0, 0, 0, 0, policy,
        ])
    require(len(rows) == 8, "fixed 8-account cashfive grid")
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
                    cashfive_v13=True,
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
