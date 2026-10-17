"""通过正式分页入口核对单股票日的源时间戳，只保存日期分布和校验结论。"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
for directory in ("因子/algobench/src", "lv2_snapshot_workspace/src"):
    sys.path.insert(0, str(ROOT / directory))

import pandas as pd
from algobench.cancel_phase_panel import compute_cancel_phase_directions_stock_day
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code

TABLES = ("order", "trade", "cancel")


def summarize_dates(raw):
    midnight = pd.Timestamp(raw.date)
    parts, summaries = [], {}
    for table in TABLES:
        frame = getattr(raw, table)
        timestamps = pd.to_datetime(frame["data_time"], errors="raise").astype("datetime64[ns]")
        outside = timestamps.isna() | timestamps.lt(midnight) | timestamps.ge(midnight + pd.Timedelta(days=1))
        summaries[table] = dict(rows=len(frame), invalid_or_other_date_rows=int(outside.sum()),
            dates=timestamps.dt.strftime("%Y-%m-%d").fillna("<missing>").value_counts().sort_index().to_dict())
        parts.append(pd.DataFrame(dict(code=frame.code.astype(str), ts=timestamps)))
    events = pd.concat(parts, ignore_index=True)
    invalid = sum(row["invalid_or_other_date_rows"] for row in summaries.values())
    reproduced = False
    if invalid:
        try:
            compute_cancel_phase_directions_stock_day(events, day=raw.date, code=raw.code)
        except ValueError as error:
            if str(error) != "phase input must contain exactly the requested date":
                raise
            reproduced = True
        if not reproduced:
            raise AssertionError("实际相位入口没有拒绝已识别的跨日输入")
    return dict(date=raw.date, code=raw.code, tables=summaries,
        invalid_or_other_date_rows=invalid, phase_date_rejection_reproduced=reproduced)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True)
    parser.add_argument("--code", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--require-valid-date", action="store_true")
    args = parser.parse_args(argv)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if revision != args.expected_revision or args.output.exists():
        raise ValueError("诊断版本不符，或输出已存在")
    plan = QueryPlan.for_research(args.date, (args.code,), tables=TABLES,
        columns_by_table={table: ("code", "data_time") for table in TABLES},
        data_time_upper_bound=args.date + " 09:35:00")
    telemetry = []
    rows = list(iter_raw_day_by_code(plan, arrow_threads=4, telemetry_sink=lambda item: telemetry.append(asdict(item))))
    if len(rows) != 1 or (rows[0].date, rows[0].code) != (args.date, args.code):
        raise ValueError("诊断没有取得唯一的目标股票日")
    result = dict(schema_version="model328-input-date-probe-v1", revision=revision,
        at_utc=datetime.now(timezone.utc).isoformat(), research_query_policy="single-day-code-range-v1",
        raw_data_saved=False, factor_values_computed=False, summary=summarize_dates(rows[0]),
        query_telemetry=telemetry)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(json.dumps({key:result[key] for key in ("revision", "summary", "raw_data_saved", "factor_values_computed")}), flush=True)
    return 2 if args.require_valid_date and result["summary"]["invalid_or_other_date_rows"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
