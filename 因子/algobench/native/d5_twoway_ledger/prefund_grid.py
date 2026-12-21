"""事前现金账户矩阵和独立逐笔核验，只允许预登记的试跑与完整期。"""
import json
from pathlib import Path
import sys

from allocation_grid import grid
from verify import require, verify

CAP = 100_000_000
ARMS = ("equal_2", "equal_5", "priority2_5")
CASH = (2,3)


def configs():
    result = []
    for cash in CASH:
        for row in grid():
            if row[1]==CAP and row[0] in (name+"_am" for name in ARMS):
                row[0] = row[0][:-2]+"c"+str(cash)
                row[5] = (100-cash)/100
                result.append(row)
    require([r[0] for r in result]==[name+"_c"+str(c) for c in CASH for name in ARMS], "fixed grid")
    return result


def run(root,work,action):
    require(root.name in ("pilot","full"), "registered length")
    if action=="grid":
        root.mkdir()
        rows = configs()
        (root/"grid.cfg").write_text("".join(" ".join(map(str,r))+"\n" for r in rows))
        (root/"trial-design.json").write_text(json.dumps(dict(configs=rows, model_fits=0,
                  max_date="2025-09-30", sessions=24 if root.name=="pilot" else 308)))
    else:
        require(action=="check","phase")
        verify(root/"daily.csv",work,root,root,skip_parity=True,pilot=root.name=="pilot")


if __name__=="__main__":
    run(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3])
