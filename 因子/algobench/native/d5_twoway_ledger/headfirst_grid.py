"""[headfirst] v15 冻结四账户矩阵（1 亿元 3% 现金 AM：equal_2_c3 / v14 C / Arm E 仅头补满 / Arm F 先头后尾）。"""
import json
from pathlib import Path
import sys

from verify import require, verify

CAP = 100_000_000
HEADFIRST_ARMS = (
    ("equal_2_c3",        2, "equal"),
    ("spareC_head_c3",    5, "priority2_spareC"),
    ("headfirstE_eq2_c3", 2, "equal_headfirstE"),
    ("headfirstF_p5_c3",  5, "priority2_headfirstF"),
)


def configs():
    rows = []
    for name, pct, policy in HEADFIRST_ARMS:
        rows.append([
            name, CAP, "morning", "pre", "sz", 0.97, 1, pct,
            0, 0, 0, 0, 0, 0, policy,
        ])
    require(len(rows) == 4, "fixed 4-account headfirst grid")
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
                    headfirst_v15=True,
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
