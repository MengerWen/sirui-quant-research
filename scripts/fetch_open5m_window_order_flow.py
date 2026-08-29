#!/usr/bin/env python3
"""Cache per stock-day ordinary order-message flow inside the Open5m window.

The 2026-08-08 Open5m full-history panel carries the 490 formal columns but
every ``diag__*`` column is empty, so the same-window "ordinary flow" control
that the 2026-08-28 diagnosis asks for cannot be read off the panel.  This
script pulls it straight from the read-only company L2 ``order`` table and
writes one small parquet cache.

The counted quantity is *raw order messages in the window*, i.e. the ordinary
message flow a stock generates between 09:30 and 09:35.  It is deliberately
NOT the factor bank's deduplicated denominator: it is a control variable, not
a factor input.  Read-only; one grouped COUNT per trading day.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
_ALGOBENCH_SRC = str(REPO_ROOT / "因子" / "algobench" / "src")
if _ALGOBENCH_SRC not in sys.path:
    sys.path.insert(0, _ALGOBENCH_SRC)

from algobench.anchors import l1_io  # noqa: E402


def _dated_days(root: Path) -> list[str]:
    days = []
    for path in root.glob("date=*.parquet"):
        days.append(path.name[len("date=") : -len(".parquet")])
    return sorted(days)


def build_sql(day: str, window_start: str, window_end: str) -> str:
    return (
        "SELECT code, COUNT(*) AS window_order_messages, "
        "SUM(CASE WHEN ord_type = 'L' THEN 1 ELSE 0 END) AS window_limit_orders "
        "FROM `order` "
        f"WHERE `date` = '{day}' "
        f"AND data_time >= '{day} {window_start}' "
        f"AND data_time < '{day} {window_end}' "
        "GROUP BY code"
    )


def run(args: argparse.Namespace) -> None:
    days = _dated_days(Path(args.panel_root))
    if args.start:
        days = [d for d in days if d >= args.start]
    if args.end:
        days = [d for d in days if d <= args.end]
    if args.max_days:
        days = days[: args.max_days]
    if not days:
        raise ValueError("no trading days selected")

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    frames: list[pd.DataFrame] = []
    for index, day in enumerate(days, start=1):
        frame = l1_io.run_l1_query(
            build_sql(day, args.window_start, args.window_end),
            login_path=args.login_path,
            database=args.database,
            timeout_s=args.timeout_s,
        )
        frame["code"] = frame["code"].astype(str).str.zfill(6)
        frame["date"] = day
        for column in ("window_order_messages", "window_limit_orders"):
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
        frames.append(frame.loc[:, ["code", "date", "window_order_messages", "window_limit_orders"]])
        if index % 10 == 0 or index == len(days):
            print(f"[flow] {index}/{len(days)} days ({day}) rows={len(frame)}", flush=True)
            Path(args.progress).write_text(f"flow {index}/{len(days)}\n", encoding="utf-8")

    combined = pd.concat(frames, ignore_index=True)
    if combined.duplicated(["code", "date"]).any():
        raise ValueError("duplicate (code, date) rows in window order flow cache")
    combined.to_parquet(out_path, index=False)
    print(
        f"[flow] wrote {out_path} rows={len(combined)} "
        f"days={combined['date'].nunique()} codes={combined['code'].nunique()}",
        flush=True,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel-root", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--progress", required=True)
    parser.add_argument("--window-start", default="09:30:00")
    parser.add_argument("--window-end", default="09:35:00")
    parser.add_argument("--start", default="")
    parser.add_argument("--end", default="")
    parser.add_argument("--max-days", type=int, default=0)
    parser.add_argument("--login-path", default="l2")
    parser.add_argument("--database", default="l2")
    parser.add_argument("--timeout-s", type=int, default=600)
    return parser


if __name__ == "__main__":
    run(build_parser().parse_args())
