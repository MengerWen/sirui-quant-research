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
from algobench.formal_cancel_source import QUERY_COLUMNS, phase_events
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code

TABLES = ("order", "trade", "cancel")


def phase_scope_check(events, *, day, code):
    """执行实际日期与股票守卫，在进入规范事件和因子计算前退出。"""
    from algobench import cancel_phase_panel as phase
    class ScopeAccepted(Exception):
        pass
    original = phase.canonicalize_phase_events
    def boundary(*args, **kwargs):
        raise ScopeAccepted
    phase.canonicalize_phase_events = boundary
    try:
        compute_cancel_phase_directions_stock_day(events, day=day, code=code)
    except ScopeAccepted:
        return True
    except ValueError as error:
        if str(error) != "phase input must contain exactly the requested date":
            raise
        return False
    finally:
        phase.canonicalize_phase_events = original
    raise AssertionError("相位守卫没有到达预期边界")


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
    parser.add_argument("--full-event-fields", action="store_true")
    args = parser.parse_args(argv)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if revision != args.expected_revision or args.output.exists():
        raise ValueError("诊断版本不符，或输出已存在")
    plan = QueryPlan.for_research(args.date, (args.code,), tables=TABLES,
        columns_by_table=QUERY_COLUMNS if args.full_event_fields else {table: ("code", "data_time") for table in TABLES},
        data_time_upper_bound=args.date + " 09:35:00")
    telemetry = []
    rows = list(iter_raw_day_by_code(plan, arrow_threads=4, telemetry_sink=lambda item: telemetry.append(asdict(item))))
    if len(rows) != 1 or (rows[0].date, rows[0].code) != (args.date, args.code):
        raise ValueError("诊断没有取得唯一的目标股票日")
    summary = summarize_dates(rows[0])
    if args.full_event_fields:
        converted = phase_events(rows[0])
        summary["full_phase_date_check_passed"] = phase_scope_check(converted, day=args.date, code=args.code)
        summary["phase_date_rejection_reproduced"] = not summary["full_phase_date_check_passed"]
        summary["converted_rows"] = len(converted)
    result = dict(schema_version="model328-input-date-probe-v1", revision=revision,
        at_utc=datetime.now(timezone.utc).isoformat(), research_query_policy="single-day-code-range-v1",
        raw_data_saved=False, factor_values_computed=False, full_event_fields=args.full_event_fields, summary=summary,
        query_telemetry=telemetry)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(json.dumps({key:result[key] for key in ("revision", "summary", "raw_data_saved", "factor_values_computed")}), flush=True)
    invalid = summary["invalid_or_other_date_rows"] or not summary.get("full_phase_date_check_passed", True)
    return 2 if args.require_valid_date and invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
