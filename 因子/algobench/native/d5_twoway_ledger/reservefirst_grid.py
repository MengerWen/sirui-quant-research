"""[reservefirst] v17 冻结两账户运行矩阵（E2 复现核对 + 新臂 R2 先备 T0 头部后建仓；Q2/B2/E3 只读复用旧账）。"""
import json
from pathlib import Path
import sys

from verify import require, verify

CAP = 100_000_000
RESERVEFIRST_RUN_ARMS = (
    ("headfirstE_eq2_c2",     0.98, 2, "equal_headfirstE"),
    ("reservefirstR2_eq2_c2", 0.98, 2, "equal_reservefirstR2"),
)


def configs():
    rows = []
    for name, stock, pct, policy in RESERVEFIRST_RUN_ARMS:
        rows.append([
            name, CAP, "morning", "pre", "sz", stock, 1, pct,
            0, 0, 0, 0, 0, 0, policy,
        ])
    require(len(rows) == 2, "fixed 2-account reservefirst run grid")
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
                    reservefirst_v17=True,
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
