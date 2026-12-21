"""[lotrestore] v18 冻结两账户运行矩阵（R2 v17 八文件复现 + 新臂 P2 非头部建仓整手恢复；E2 只读复用 v17 旧账）。"""
import json
from pathlib import Path
import sys

from verify import require, verify

CAP = 100_000_000
LOTRESTORE_RUN_ARMS = (
    ("reservefirstR2_eq2_c2", 0.98, 2, "equal_reservefirstR2"),
    ("lotrestoreP2_eq2_c2",   0.98, 2, "equal_lotrestoreP2"),
)


def configs():
    rows = []
    for name, stock, pct, policy in LOTRESTORE_RUN_ARMS:
        rows.append([
            name, CAP, "morning", "pre", "sz", stock, 1, pct,
            0, 0, 0, 0, 0, 0, policy,
        ])
    require(len(rows) == 2, "fixed 2-account lotrestore run grid")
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
                    lotrestore_v18=True,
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
