"""[restorescale] v19 冻结九账户运行矩阵（仅补齐 20M/30M/50M 三档的 E2/R2/P2；100M 三臂只读复用 v17/v18 旧账，绝不重跑）。"""
import json
from pathlib import Path
import sys

from verify import require, verify

MISSING_SCALES = (
    ("20m", 20_000_000),
    ("30m", 30_000_000),
    ("50m", 50_000_000),
)

ALL_SCALES = MISSING_SCALES + (("100m", 100_000_000),)

ARM_POLICIES = (
    ("E2", "headfirstE_eq2_c2", "equal_headfirstE"),
    ("R2", "reservefirstR2_eq2_c2", "equal_reservefirstR2"),
    ("P2", "lotrestoreP2_eq2_c2", "equal_lotrestoreP2"),
)


def configs():
    rows = []
    for tag, cap in MISSING_SCALES:
        for _short, base_name, policy in ARM_POLICIES:
            rows.append([
                f"{base_name}_{tag}", cap, "morning", "pre", "sz", 0.98, 1, 2,
                0, 0, 0, 0, 0, 0, policy,
            ])
    require(len(rows) == 9, "fixed 9-account restorescale run grid (20M/30M/50M x E2/R2/P2)")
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
                    restorescale_v19=True,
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
