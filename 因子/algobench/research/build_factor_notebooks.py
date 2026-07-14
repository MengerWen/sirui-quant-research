# -*- coding: utf-8 -*-
"""Generate and execute one evaluation notebook per frozen PLAN 13 factor.

Each notebook is self-contained: open it and the tables/charts are already
rendered; re-run any time to refresh against the latest shards.
"""
import json
import os
import sys
import time

import nbformat as nbf
from nbclient import NotebookClient

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "factors")
os.makedirs(OUT_DIR, exist_ok=True)

sys.path.insert(0, HERE)
import factor_lab as fl  # noqa: E402

panel = fl.load_panel()
factors = fl.factor_columns(panel)
days = sorted(panel["date"].unique())
window_note = f"{days[0]} ~ {days[-1]}（{len(days)} 个交易日，中期读数）"
print(f"{len(factors)} factors, window {window_note}")


def make_nb(col: str) -> nbf.NotebookNode:
    nb = nbf.v4.new_notebook()
    nb.metadata["kernelspec"] = {"name": "rq", "display_name": "Python (rq)", "language": "python"}
    nb.cells = [
        nbf.v4.new_markdown_cell(
            f"# `{col}`\n\n"
            f"PLAN 13 预注册因子的**中期**评价读数，窗口 {window_note}。\n\n"
            "正式结果以 Task 6 全月产物为准；本 notebook 重跑即自动吸收最新 shard。"
        ),
        nbf.v4.new_code_cell(
            "import sys\n"
            "from pathlib import Path\n"
            "for _p in [Path.cwd(), *Path.cwd().parents]:\n"
            "    if (_p / 'factor_lab.py').exists():\n"
            "        sys.path.insert(0, str(_p)); break\n"
            "    if (_p / 'research' / 'factor_lab.py').exists():\n"
            "        sys.path.insert(0, str(_p / 'research')); break\n"
            "import factor_lab as fl\n"
            "\n"
            "panel = fl.load_panel()\n"
            f"fac = panel[['code', 'date']].copy()\n"
            f"fac['value'] = panel['{col}']\n"
            f"res = fl.evaluate(fac, name='{col}', dist_label='ret_co_1d')\n"
            "res['summary'].round(4)"
        ),
        nbf.v4.new_code_cell(
            "res['weekly'].pivot(index='iso_week', columns='label', values='mean_ic').round(4)"
        ),
        nbf.v4.new_code_cell(
            "res['groups'].filter(regex='avg_size|factor_mean|cc_.d_bps').round(2)"
        ),
        nbf.v4.new_code_cell(
            "from IPython.display import display\n"
            "display(res['diagnostics'].round(4))\n"
            "display(res['availability'].round(4))\n"
            "res['bins'].round(2).head(10)"
        ),
    ]
    return nb


failed = []
for i, col in enumerate(factors, 1):
    path = os.path.join(OUT_DIR, f"{col}.ipynb")
    nb = make_nb(col)
    t0 = time.time()
    try:
        client = NotebookClient(nb, kernel_name="rq", timeout=600, resources={"metadata": {"path": HERE}})
        client.execute()
        status = "ok"
    except Exception as exc:  # keep going; report at the end
        failed.append((col, repr(exc)))
        status = f"FAILED {exc!r}"
    with open(path, "w", encoding="utf-8") as f:
        nbf.write(nb, f)
    print(f"[{i:2d}/{len(factors)}] {col}: {status} ({time.time()-t0:.0f}s)", flush=True)

print(f"\ndone. {len(factors)-len(failed)} ok, {len(failed)} failed -> {OUT_DIR}")
for col, err in failed:
    print(f"  FAILED {col}: {err}")
