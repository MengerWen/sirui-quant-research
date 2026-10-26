"""Factor-only cancellation directions over bounded research input."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import time

import numpy as np
import pandas as pd

from .cancel_phase_panel import compute_cancel_phase_directions_stock_day
from .cancel_phase_registry import cancel_phase_columns
from .replay_options import DEFAULT_REPLAY_OPTIONS, ReplayOptions

QUERY_COLUMNS = {
    "order": ("code", "channel_no", "seq", "data_time", "qty", "side", "price", "order_id", "ord_type"),
    "trade": ("code", "channel_no", "seq", "data_time", "qty", "side", "price", "bid_id", "ask_id"),
    "cancel": ("code", "channel_no", "seq", "data_time", "qty", "side", "order_id"),
}
EVENT_COLUMNS = ("code", "channel_no", "seq", "ts", "qty", "etype", "side", "price_tick", "order_id", "bid_id", "ask_id", "ord_type")
INTEGER_COLUMNS = ("channel_no", "seq", "qty", "price_tick", "order_id", "bid_id", "ask_id")


def research_plan(day, codes):
    from snapshot.query_plan import QueryPlan
    return QueryPlan.for_research(day, codes, tables=tuple(QUERY_COLUMNS), columns_by_table=QUERY_COLUMNS,
                                  data_time_upper_bound=day + " 09:35:00")


def phase_events(raw):
    """Preserve native integer identifiers, duplicate rows and legacy tie order."""
    parts = []
    for table in QUERY_COLUMNS:
        frame = getattr(raw, table)
        result = pd.DataFrame(index=frame.index)
        for column in ("code", "channel_no", "seq", "qty", "side"):
            result[column] = frame[column]
        result["ts"] = pd.to_datetime(frame["data_time"], errors="raise").astype("datetime64[ns]")
        result["etype"] = table
        result["price_tick"] = (pd.to_numeric(frame["price"], errors="raise") * 10000).round().astype("int64") if table != "cancel" else 0
        for column in ("order_id", "bid_id", "ask_id"):
            result[column] = frame[column].astype("int64") if column in frame else 0
        result["ord_type"] = frame["ord_type"] if table == "order" else ""
        for column in INTEGER_COLUMNS:
            result[column] = result[column].astype("int64")
        for column in ("code", "etype", "side", "ord_type"):
            result[column] = result[column].fillna("").astype(str)
        parts.append(result[list(EVENT_COLUMNS)])
    return pd.concat(parts, ignore_index=True).sort_values(["channel_no", "seq", "etype"], kind="stable").reset_index(drop=True)


def events_hash(events):
    return hashlib.sha256(pd.util.hash_pandas_object(events, index=False).to_numpy(np.uint64).tobytes()).hexdigest()


@dataclass(frozen=True)
class CancellationConsumer:
    directions: tuple[str, ...] = ("buy", "sell")
    replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS
    source_gap_registry: object = None

    def __post_init__(self):
        if not self.directions or len(set(self.directions)) != len(self.directions) or not set(self.directions) <= {"buy", "sell"}:
            raise ValueError("factor-only cancellation requires unique buy/sell directions")

    def __call__(self, item):
        from snapshot.scheduler import ConsumerOutput
        from .formal_production_source_gaps import registered_input_gap, unavailable_result
        gap = registered_input_gap(item, self.source_gap_registry, self.replay_options)
        events = phase_events(item)
        if gap is not None:
            template = compute_cancel_phase_directions_stock_day(events.iloc[:0], day=item.date, code=item.code,
                directions=self.directions, replay_options=self.replay_options)
            result = {side: unavailable_result(item.date, item.code, cancel_phase_columns(), template[side][1],
                      gap, len(events)) for side in self.directions}
            return ConsumerOutput(payload=dict(results=result, input_hash=events_hash(events), input_rows=len(events)))
        result = compute_cancel_phase_directions_stock_day(events, day=item.date, code=item.code,
            directions=self.directions, replay_options=self.replay_options)
        return ConsumerOutput(payload=dict(results=result, input_hash=events_hash(events), input_rows=len(events)))


def validate_direction(panel, audit, day, codes, *, registered_source_gaps=()):
    if list(panel.columns) != ["date", "code", *cancel_phase_columns()] or panel["code"].tolist() != list(codes):
        raise ValueError("cancellation columns or stock coverage differs")
    if not panel["date"].eq(day).all() or panel.duplicated(["date", "code"]).any():
        raise ValueError("cancellation stock-day keys differ")
    if not audit[["date", "code"]].equals(panel[["date", "code"]]):
        raise ValueError("cancellation audit keys differ")
    from .formal_production_source_gaps import validate_gap_rows, validate_gap_audit
    gaps = validate_gap_rows(panel, cancel_phase_columns(), registered_source_gaps, day)
    validate_gap_audit(audit, gaps)
    values = panel[list(cancel_phase_columns())].to_numpy(float)
    if np.isinf(values).any():
        raise ValueError("cancellation panel contains infinity")
    if (audit["eligible_orders"] < audit["cancel_orders"]).any() or (audit["cancel_events"] < audit["cancel_orders"]).any():
        raise ValueError("cancellation directional denominator conservation differs")
    empty = audit["cancel_events"].eq(0).to_numpy()
    if not np.isnan(values[empty]).all():
        raise ValueError("empty cancellation evidence must retain legal NaN")
    return dict(rows=len(panel), columns=24, empty_evidence_stocks=int(empty.sum()),
        **({"registered_source_gaps": list(registered_source_gaps)} if gaps else {}))


def compute_direction_day(day, codes, settings, scratch, *, directions=("buy", "sell"), scheduler_factory=None,
                          source_gap_registry=None, replay_options=DEFAULT_REPLAY_OPTIONS):
    from snapshot.scheduler import DailyScheduler, CodeDayInput
    from pathlib import Path
    codes = tuple(sorted(codes))
    plan = research_plan(day, codes)
    consumer = CancellationConsumer(tuple(directions), replay_options=replay_options, source_gap_registry=source_gap_registry)
    telemetry = []
    scheduler = (scheduler_factory or DailyScheduler)(settings, telemetry_sink=lambda item: telemetry.append(asdict(item)))
    scheduler.register("cancel_directions", consumer)
    scratch = Path(scratch)
    started = time.perf_counter()
    run = scheduler.run([plan], manifest_path=scratch / "scheduler.jsonl", progress_hot_path=scratch / "progress.jsonl")
    return finalize_direction_day(day, codes, run, directions=directions, query=telemetry,
                                  business_wall_seconds=time.perf_counter() - started)


def finalize_direction_day(day, codes, run, *, directions=("buy", "sell"), query=(), business_wall_seconds=0.):
    from snapshot.scheduler import CodeDayInput
    codes = tuple(sorted(codes))
    consumer = CancellationConsumer(tuple(directions))
    if len(run.dates) != 1 or run.dates[0].status not in ("done", "complete"):
        from .formal_factor_resources import SourceFailure
        detail = run.dates[0].error if run.dates else "no completed day"
        raise SourceFailure("cancellation scheduler day failed: " + detail,
                            "database" if not run.tasks else "date_local")
    records = {item.code: item for item in run.tasks}
    if len(records) != len(run.tasks) or set(records) != set(codes):
        raise ValueError("cancellation scheduler stock ownership differs")
    results = {side: [] for side in directions}
    hashes = []
    for code in codes:
        record = records[code]
        if record.status == "skipped_no_data":
            empty = {table: pd.DataFrame(columns=columns) for table, columns in QUERY_COLUMNS.items()}
            payload = consumer(CodeDayInput(date=day, code=code, **empty)).payload
        elif record.status == "done":
            payload = record.payload
        else:
            raise ValueError(f"cancellation {day}/{code} failed: {record.error}")
        hashes.append((code, payload["input_hash"]))
        for side in directions:
            results[side].append(payload["results"][side])
    panels, audits, acceptance = {}, {}, {}
    for side in directions:
        panels[side] = pd.DataFrame([item[0] for item in results[side]], columns=["date", "code", *cancel_phase_columns()])
        audits[side] = pd.DataFrame([item[1] for item in results[side]])
        gaps = [item[2]["registered_source_gap"] for item in results[side] if "registered_source_gap" in item[2]]
        acceptance[side] = validate_direction(panels[side], audits[side], day, codes, registered_source_gaps=gaps)
    measured = dict(business_wall_before_publication=business_wall_seconds, query=list(query),
                    input_hashes=hashes, task_metrics=[asdict(item) | {"payload": None} for item in run.tasks],
                    scheduler=asdict(run.dates[0]), direction_metrics={side: [item[2] for item in results[side]] for side in directions})
    return panels, audits, acceptance, measured
