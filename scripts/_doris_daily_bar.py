"""逐个交易日读取 l1.daily_bar：每条查询只带单日 date，深市股票过滤和排序在本地做。"""
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "lv2_snapshot_workspace/src") not in sys.path:
    sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))
from snapshot.io import wait_for_doris_window  # noqa: E402

SZSE_A_SHARE = r"[03]\d{5}"
BARS_SQL = ('SELECT date, code, prev_close, open, high, low, close, volume, total_turnover, num_trades '
            'FROM l1.daily_bar WHERE date = "{day}" AND exchange = "XSHE";\n')
# reports/2026-10/2026-10-08-market-layer-precheck-evidence/szse_market_daily.sql 的单日形式，汇总口径不变。
MARKET_SQL = ('SELECT date, COUNT(*) AS n_rows, SUM(volume>0) AS n_traded, '
              'SUM(total_turnover) AS amount, SUM(num_trades) AS trades, SUM(volume) AS volume, '
              'percentile_approx(CASE WHEN volume>0 AND prev_close>0 THEN (high-low)/prev_close END, 0.5) AS med_range, '
              'percentile_approx(CASE WHEN volume>0 AND prev_close>0 THEN ABS(open/prev_close-1) END, 0.5) AS med_abs_gap, '
              'percentile_approx(CASE WHEN volume>0 THEN prev_close END, 0.5) AS med_prev_close '
              'FROM l1.daily_bar WHERE date = "{day}" AND exchange = "XSHE" AND code REGEXP "^[03][0-9]{{5}}$" '
              'GROUP BY date;\n')


def run_mysql(sql):
    wait_for_doris_window()
    command = ["mysql", "--login-path=" + os.environ["SIRUI_DB_LOGIN_PATH"], "--batch", "-e", sql]
    output = subprocess.run(command, stdout=subprocess.PIPE, check=True).stdout
    if not output.strip():
        return None
    return pd.read_csv(BytesIO(output), sep="\t", dtype={"code": str}, na_values=["NULL", "\\N"])


def extract_daily_bars(days, run=run_mysql):
    """按日期顺序一条一条查询；返回按 (code, date) 排序的日线、按日期排序的市场汇总和逐日行数。"""
    bars, market, counts = [], [], []
    for day in sorted(set(days)):
        frame = run(BARS_SQL.format(day=day))
        if frame is not None:
            frame = frame.loc[frame["code"].astype(str).str.fullmatch(SZSE_A_SHARE)]
        summary = run(MARKET_SQL.format(day=day))
        counts.append({"date": day, "bars": 0 if frame is None else len(frame),
                       "market": 0 if summary is None else len(summary)})
        if frame is not None and len(frame):
            bars.append(frame)
        if summary is not None and len(summary):
            market.append(summary)
    if not bars or not market:
        raise ValueError("l1.daily_bar returned no rows for the requested dates")
    bars = pd.concat(bars, ignore_index=True).sort_values(["code", "date"], kind="stable").reset_index(drop=True)
    market = pd.concat(market, ignore_index=True).sort_values("date", kind="stable").reset_index(drop=True)
    return bars, market, counts
