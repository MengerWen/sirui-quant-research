"""[flowaccount] v7 冻结账户矩阵（priority2_5_c3 1亿元 3% 现金档 A/B/C/D 四臂）与独立核验入口。"""
import json
from pathlib import Path
import sys

from prefund_grid import CAP, configs as prefund_configs
from verify import require, verify

FLOW_ARMS = (
    ("A", "priority2_flowA"),
    ("B", "priority2_flowB"),
    ("C", "priority2_flowC"),
    ("D", "priority2_flowD"),
)


def configs():
    base_rows = [r for r in prefund_configs() if r[0] == "priority2_5_c3" and r[1] == CAP]
    require(len(base_rows) == 1, "unique priority2_5_c3 baseline config")
    base = base_rows[0]
    require(base[5] == 0.97 and base[7] == 5 and base[-1] == "priority2", "priority2_5_c3 contract")
    result = []
    for tag, design in FLOW_ARMS:
        row = list(base)
        row[0] = f"priority2_5_c3_{tag}"
        row[-1] = design
        result.append(row)
    require([r[0] for r in result] == [f"priority2_5_c3_{t}" for t, _ in FLOW_ARMS], "fixed flowaccount grid")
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
                    flowaccount_v7=True,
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
