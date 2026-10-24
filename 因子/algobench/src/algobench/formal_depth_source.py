"""Depth-match factor source with bounded scheduling and explicit empty facts."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import time

import pandas as pd

from .depth_match_registry import depth_match_columns
from .depth_match_run import validate_panel
from .replay_options import DEFAULT_REPLAY_OPTIONS, ReplayOptions

QUERY_COLUMNS = {
    "order": ("seq", "channel_no", "code", "qty", "price", "data_time", "side", "order_id", "ord_type"),
    "trade": ("seq", "channel_no", "code", "qty", "price", "data_time", "bid_id", "ask_id"),
    "cancel": ("seq", "channel_no", "code", "qty", "data_time", "order_id"),
}


def research_plan(day, codes):
    from snapshot.query_plan import QueryPlan
    return QueryPlan.for_research(day, codes, tables=tuple(QUERY_COLUMNS), columns_by_table=QUERY_COLUMNS,
                                  data_time_upper_bound=day + " 09:35:00")


@dataclass(frozen=True)
class DepthConsumer:
    replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS

    def __call__(self, item):
        from snapshot.scheduler import ConsumerOutput
        from run_open5m_depth_match_panel import compute_batch
        return ConsumerOutput(payload=compute_batch((item,), replay_options=self.replay_options)[0])


def empty_depth(day, code):
    from .depth_match_factors import aggregate_depth_match
    values, diagnostics = aggregate_depth_match(pd.DataFrame())
    return dict(date=day, code=code, **values), dict(date=day, code=code, **diagnostics), dict(input_rows=0, missing_reason="no_l2_facts")


def compute_depth_day(day, codes, settings, scratch, *, scheduler_factory=None):
    from snapshot.scheduler import DailyScheduler
    codes = tuple(sorted(codes))
    plan = research_plan(day, codes)
    query = []
    scheduler = (scheduler_factory or DailyScheduler)(settings, telemetry_sink=lambda item: query.append(asdict(item)))
    scheduler.register("depth24", DepthConsumer())
    scratch = Path(scratch)
    started = time.perf_counter()
    run = scheduler.run([plan], manifest_path=scratch / "scheduler.jsonl", progress_hot_path=scratch / "progress.jsonl")
    return finalize_depth_day(day, codes, run, query=query, business_wall_seconds=time.perf_counter() - started)


def finalize_depth_day(day, codes, run, *, query=(), business_wall_seconds=0.):
    codes = tuple(sorted(codes))
    if len(run.dates) != 1 or run.dates[0].status != "done":
        from .formal_factor_resources import SourceFailure
        detail = run.dates[0].error if run.dates else "no completed day"
        raise SourceFailure("depth scheduler day failed: " + detail, "database" if not run.tasks else "date_local")
    records = {item.code: item for item in run.tasks}
    if len(records) != len(run.tasks) or set(records) != set(codes):
        raise ValueError("depth scheduler stock ownership differs")
    results = []
    for code in codes:
        item = records[code]
        if item.status == "skipped_no_data":
            results.append(empty_depth(day, code))
        elif item.status == "done":
            results.append(item.payload)
        else:
            raise ValueError(f"depth {day}/{code} failed: {item.error}")
    panel = pd.DataFrame([row[0] for row in results], columns=["date", "code", *depth_match_columns()])
    audit = pd.DataFrame([row[1] for row in results])
    reason_columns = [c for c in audit if "__reason__" in c]
    audit[reason_columns] = audit[reason_columns].fillna(0)
    validate_panel(panel, audit, dict(date=day, codes=codes))
    acceptance = dict(rows=len(panel), columns=24, no_l2_facts=sum(item.status == "skipped_no_data" for item in run.tasks))
    measured = dict(business_wall_before_publication=business_wall_seconds, query=list(query),
                    stock_metrics=[row[2] for row in results], scheduler=asdict(run.dates[0]),
                    task_metrics=[asdict(item) | {"payload": None} for item in run.tasks])
    return panel, audit, acceptance, measured
