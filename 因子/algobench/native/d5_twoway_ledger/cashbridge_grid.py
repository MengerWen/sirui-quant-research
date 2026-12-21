"""[cashbridge] v8 冻结账户矩阵（2%/3% 目标现金档：Active ON vs Active OFF 四臂）与独立核验入口。"""
import json
from pathlib import Path
import sys

from prefund_grid import CAP, configs as prefund_configs
from verify import require, verify

CASHBRIDGE_ARMS = (
    ("priority2_5_c2", 2, 0.98, "priority2"),
    ("base_only_c2",   2, 0.98, "inactive"),
    ("priority2_5_c3", 3, 0.97, "priority2"),
    ("base_only_c3",   3, 0.97, "inactive"),
)


def configs():
    by_name = {r[0]: list(r) for r in prefund_configs() if r[1] == CAP}
    require("priority2_5_c2" in by_name and "priority2_5_c3" in by_name, "prefund c2/c3 baselines")
    result = []
    for name, cash_pct, stock, policy in CASHBRIDGE_ARMS:
        template = list(by_name[f"priority2_5_c{cash_pct}"])
        template[0] = name
        template[5] = stock
        template[-1] = policy
        result.append(template)
    require([r[0] for r in result] == [a[0] for a in CASHBRIDGE_ARMS], "fixed cashbridge grid")
    return result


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
                    cashbridge_v8=True,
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
