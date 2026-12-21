"""[exitcapacity] v12 冻结账户矩阵（4 规模 x AM/PM x equal_2/priority2_5 + base_only，目标现金固定 3%）与独立核验入口。"""
import json
from pathlib import Path
import sys

from verify import require, verify

CAPITALS = (20_000_000, 30_000_000, 50_000_000, 100_000_000)
STOCK_RATIO = 0.97
EXITCAP_ARMS = (
    ("equal_2_am_c3",     "morning", 2, "equal"),
    ("priority2_5_am_c3", "morning", 5, "priority2"),
    ("equal_2_pm_c3",     "close",   2, "equal"),
    ("priority2_5_pm_c3", "close",   5, "priority2"),
    ("base_only_c3",      "morning", 5, "inactive"),
)


def configs():
    rows = []
    for cap in CAPITALS:
        for name, ch, pct, policy in EXITCAP_ARMS:
            rows.append([
                name, cap, ch, "pre", "sz", STOCK_RATIO, 1, pct,
                0, 0, 0, 0, 0, 0, policy,
            ])
    require(len(rows) == 20, "fixed 20-account exitcapacity grid")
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
                    exitcapacity_v12=True,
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
