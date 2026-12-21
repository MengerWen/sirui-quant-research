"""[historylot] v23 冻结四账户运行矩阵（仅新跑四档本金 20M/30M/50M/100M 的同格历史补手连续臂 W2；V2 与 U2 只读验签复用 v21/v20 旧账）。"""
import json
from pathlib import Path
import sys

from verify import require, verify

ALL_SCALES = (
    ("20m", 20_000_000),
    ("30m", 30_000_000),
    ("50m", 50_000_000),
    ("100m", 100_000_000),
)


def configs():
    rows = []
    for tag, cap in ALL_SCALES:
        rows.append([
            f"historylotW2_p5_c2_{tag}", cap, "morning", "pre", "sz", 0.98, 1, 5,
            0, 0, 0, 0, 0, 0, "priority2_historylotW2",
        ])
    require(len(rows) == 4, "fixed 4-account historylot W2 run grid (20M/30M/50M/100M)")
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
                    historylot_v23=True,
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
