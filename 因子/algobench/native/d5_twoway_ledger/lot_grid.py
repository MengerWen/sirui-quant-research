"""固定一亿、2% 现金、早退出的原前 2% 与前 5% 保额两条账户路径。"""
import json
from pathlib import Path
import sys

from allocation_grid import grid
from verify import require

ARMS = ("equal_2_am", "priority2_5_am")
CAP = 100_000_000


def matrix():
    rows = [r for r in grid() if r[1] == CAP and r[0] in ARMS]
    require(tuple(r[0] for r in rows) == ARMS and all(
        r[2:7] == ["morning", "pre", "sz", .98, 1] and not any(r[8:14]) for r in rows), "fixed terms")
    require([(r[7], r[-1]) for r in rows] == [(2, "equal"), (5, "priority2")], "fixed allocation")
    return rows


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    folder.mkdir()
    rows = matrix()
    (folder/"grid.cfg").write_text("".join(" ".join(map(str, row))+"\n" for row in rows))
    (folder/"trial-design.json").write_text(json.dumps(dict(configs=rows, max_date="2025-09-30",
                                                         model_fits=0, risk_trial_count=0))+"\n")
