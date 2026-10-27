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
    source_gap_registry: object = None

    def __call__(self, item):
        from snapshot.scheduler import ConsumerOutput
        from run_open5m_depth_match_panel import compute_batch
        from .formal_production_source_gaps import registered_input_gap, unavailable_result
        gap = registered_input_gap(item, self.source_gap_registry, self.replay_options)
        if gap is not None:
            template = empty_depth(item.date, item.code)[1]
            return ConsumerOutput(payload=unavailable_result(item.date, item.code, depth_match_columns(),
                template, gap, sum(len(getattr(item, table)) for table in QUERY_COLUMNS)))
        from .formal_shared_depth_replay import consume_depth_replay
        shared = consume_depth_replay(item, self.replay_options)
        return ConsumerOutput(payload=compute_batch((item,), replay_options=self.replay_options,
            shared_replay=shared)[0])


def empty_depth(day, code):
    from .depth_match_factors import aggregate_depth_match
    values, diagnostics = aggregate_depth_match(pd.DataFrame())
    return dict(date=day, code=code, **values), dict(date=day, code=code, **diagnostics), dict(input_rows=0, missing_reason="no_l2_facts")


def compute_depth_day(day, codes, settings, scratch, *, scheduler_factory=None,
                      source_gap_registry=None, replay_options=DEFAULT_REPLAY_OPTIONS):
    from snapshot.scheduler import DailyScheduler
    codes = tuple(sorted(codes))
    plan = research_plan(day, codes)
    query = []
    scheduler = (scheduler_factory or DailyScheduler)(settings, telemetry_sink=lambda item: query.append(asdict(item)))
    scheduler.register("depth24", DepthConsumer(replay_options=replay_options, source_gap_registry=source_gap_registry))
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
    gaps = [row[2]["registered_source_gap"] for row in results if "registered_source_gap" in row[2]]
    from .formal_production_source_gaps import validate_gap_rows, validate_gap_audit
    gap_codes = validate_gap_rows(panel, depth_match_columns(), gaps, day)
    usable = ~audit.code.isin(gap_codes)
    audit.loc[usable, reason_columns] = audit.loc[usable, reason_columns].fillna(0)
    validate_gap_audit(audit, gap_codes)
    if usable.any():
        validate_panel(panel.loc[usable].reset_index(drop=True), audit.loc[usable].reset_index(drop=True),
            dict(date=day, codes=tuple(code for code in codes if code not in gap_codes)))
    acceptance = dict(rows=len(panel), columns=24, no_l2_facts=sum(item.status == "skipped_no_data" for item in run.tasks))
    if gaps:
        acceptance["registered_source_gaps"] = gaps
    measured = dict(business_wall_before_publication=business_wall_seconds, query=list(query),
                    stock_metrics=[row[2] for row in results], scheduler=asdict(run.dates[0]),
                    task_metrics=[asdict(item) | {"payload": None} for item in run.tasks])
    return panel, audit, acceptance, measured
