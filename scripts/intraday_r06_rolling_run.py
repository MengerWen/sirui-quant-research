"""Execute bounded R06 comparisons and publish stock-day receipts."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import io
import json
from pathlib import Path
from time import perf_counter_ns, process_time_ns

import numpy as np
import pandas as pd

from algobench.durable_control import durable_bytes, durable_json
from algobench.formal_model328_manifest import content_hash
from algobench.rolling_cancel_gap import CancelGapScan, MINUTE
from baseline_fill_inputs import query as query_snapshots
from intraday_r06_rolling_math import (
    CostDistribution, GROUP_TOLERANCES, clock_audit, physical_prefix, prefix_identity,
    prepare_szse_lifecycle, rolling_window, score_cph, score_dm, select_prefix,
)
from intraday_r06_rolling_sources import AnchorReader, GainmassReader
from snapshot.events import build_event_stream
from snapshot.io import DataTimeInterval, TABLE_COLUMNS
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code


BASES = ("E", "R", "P")
CELL_KEY = ["date", "market", "code", "cutoff", "formal_column", "basis"]
PAYLOAD_LIMIT = 2**20
L2 = ("order", "trade", "cancel")


class Timings:
    def __init__(self):
        self.records = []

    def measure(self, stage, operation, *args, **kwargs):
        start, cpu = perf_counter_ns(), process_time_ns()
        try:
            return operation(*args, **kwargs)
        finally:
            self.records.append(dict(stage=stage, wall_ns=perf_counter_ns()-start,
                                     cpu_ns=process_time_ns()-cpu))


def query_stock(stock, queries):
    day, code = stock["date"], stock["code"]
    interval = DataTimeInterval(f"{day} 00:00:00", f"{day} {stock['cutoffs'][-1]}:00")
    plan = QueryPlan.for_research(day, [code], tables=L2,
                                  columns_by_table={table: TABLE_COLUMNS[table] for table in L2},
                                  data_time_intervals_by_table={table: (interval,) for table in L2})
    items = list(iter_raw_day_by_code(plan, arrow_threads=4, telemetry_sink=lambda r: queries.append(asdict(r))))
    if len(items) > 1 or (items and (items[0].date, items[0].code) != (day, code)):
        raise ValueError("query returned a different stock-day")
    return items[0] if items else None


def snapshot_coverage(stock, telemetry):
    day, code = stock["date"], stock["code"]
    midnight = pd.Timestamp(day).value
    right = np.array([pd.Timestamp(f"{day} {label}").value for label in stock["cutoffs"]],
                     dtype=np.int64)
    windows = [(int(right[0] - midnight - 5 * MINUTE), int(right[-1] - midnight))]
    results = dict(query_snapshots(day, [code], windows, telemetry,
                                   columns=("code", "source_event_time")))
    snapshot = results.get(code)
    if snapshot is None:
        return {label: None for label in stock["cutoffs"]}
    timestamps = pd.to_datetime(snapshot.source_event_time)
    if timestamps.isna().any() or timestamps.dt.tz is not None:
        raise ValueError("snapshot clock is not a valid local exchange time")
    stamps = timestamps.to_numpy(dtype="datetime64[ns]").view("int64")
    scan = CancelGapScan(np.empty(0, dtype=np.int64), stamps)
    _, _, covered, _ = scan.measure(right - 5 * MINUTE, right)
    return dict(zip(stock["cutoffs"], map(bool, covered), strict=True))


def expected_keys(stock, columns):
    return {(stock["date"], stock["market"], stock["code"], cutoff, col["formal_column"], basis)
            for cutoff in stock["cutoffs"] for col in columns for basis in BASES}


def check_frame(frame, stock, columns):
    keys = frame[CELL_KEY]
    if keys.duplicated().any() or set(keys.itertuples(index=False, name=None)) != expected_keys(stock, columns):
        raise ValueError("checkpoint coverage or uniqueness differs")


def validate_checkpoint(root, identity, stock, columns):
    receipt = json.loads((root / "checkpoint.json").read_bytes())
    if receipt["identity"] != identity:
        raise ValueError("checkpoint science identity differs")
    meta = receipt["values"]
    path = root / "values.parquet"
    if path.stat().st_size != meta["bytes"] or meta["bytes"] > PAYLOAD_LIMIT:
        raise ValueError("checkpoint values byte count differs")
    data = path.read_bytes()
    if sha256(data).hexdigest() != meta["sha256"]:
        raise ValueError("checkpoint values content differs")
    frame = pd.read_parquet(io.BytesIO(data))
    check_frame(frame, stock, columns)
    for name in ("pit-audit.json", "timing.json"):
        data = (root / name).read_bytes()
        if sha256(data).hexdigest() != receipt["sidecar_sha256"][name]:
            raise ValueError(f"checkpoint sidecar differs: {name}")
    return frame, receipt


def write_checkpoint(root, identity, stock, columns, rows, audit, timing):
    frame = pd.DataFrame(rows)
    check_frame(frame, stock, columns)
    data = frame.to_parquet(index=False, compression="zstd")
    if len(data) > PAYLOAD_LIMIT:
        raise ValueError("stock-day values exceed the bounded footprint")
    durable_bytes(root / "values.parquet", data)
    sidecars = {}
    for name, value in [("pit-audit.json", audit), ("timing.json", timing)]:
        durable_json(root / name, value)
        sidecars[name] = sha256((root / name).read_bytes()).hexdigest()
    receipt = dict(identity=identity, values=dict(bytes=len(data), sha256=sha256(data).hexdigest()),
                   sidecar_sha256=sidecars)
    durable_json(root / "checkpoint.json", receipt)
    return validate_checkpoint(root, identity, stock, columns)


def anchor_value(value, anchor, group):
    rtol, atol = GROUP_TOLERANCES[group]
    if pd.isna(anchor):
        return bool(pd.isna(value))
    if pd.isna(value):
        return False
    dtype = np.asarray(anchor).dtype
    if dtype.kind == "f":
        value = np.asarray(value, dtype=dtype).item()
    return bool(np.isclose(value, anchor, rtol=rtol, atol=atol))


def score_l2(raw, events, cutoff, columns, basis, stopped, timing):
    if raw is None or events.empty:
        return {}, {}, "l2_input_missing"
    prefix = timing.measure(f"{basis}.prefix", select_prefix, events, cutoff, basis)
    reference = timing.measure(f"{basis}.physical_prefix", physical_prefix, raw, cutoff, basis)
    pd.testing.assert_frame_equal(prefix, reference, check_exact=True)
    identity = prefix_identity(prefix)
    groups = {name: [col for col in columns if col["group"] == name] for name in ("cph", "dm")}
    outputs, diagnostics = {}, {"prefix": identity}
    for group, definitions in groups.items():
        if not definitions or group in stopped:
            continue
        try:
            if group == "cph":
                lifecycle, canonical = timing.measure(f"{basis}.cph_lifecycle", prepare_szse_lifecycle, prefix, cutoff)
                ref_life, ref_canonical = timing.measure(f"{basis}.cph_lifecycle_reference",
                                                         prepare_szse_lifecycle, reference, cutoff)
                values, diag = timing.measure(f"{basis}.cph_bank_reference_checked", score_cph, lifecycle, canonical,
                    ref_life, ref_canonical, cutoff, definitions, rolling_window(cutoff))
            else:
                values, diag = timing.measure(f"{basis}.dm_projection_reduce_reference_checked", score_dm,
                                              prefix, reference, cutoff, definitions)
            outputs.update(values)
            diagnostics[group] = diag
        except (AssertionError, ValueError) as error:
            stopped[group] = f"{cutoff.isoformat()} {type(error).__name__}: {str(error)[:400]}"
    return outputs, diagnostics, None


def analyze_stock(stock, columns, inputs, timing, anchors, heartbeat):
    day, market, code = (stock[k] for k in ("date", "market", "code"))
    raw, gain = inputs
    rows, audit = [], []
    stopped = {basis: {} for basis in BASES}
    if market == "XSHG":
        for basis in BASES:
            stopped[basis]["cph"] = "matching_cutoff_q_equity_evidence_unavailable"
    events = (timing.measure("l2.normalize", build_event_stream, raw.order, raw.trade, raw.cancel)
              if raw is not None else None)
    prepared = None
    if gain is not None:
        previous, current, k, previous_day, gain_sources = gain
        prepared = timing.measure("gainmass.previous_cost_distribution", CostDistribution, previous, previous_day, k)
    else:
        gain_sources = None

    for label in stock["cutoffs"]:
        cutoff = pd.Timestamp(f"{day} {label}")
        point = dict(cutoff=label, bases={}, snapshot_9s_covered=heartbeat.get(label))
        if events is not None:
            point["clocks"] = clock_audit(events, cutoff)
        values = {}
        for basis in ("E", "R"):
            if market != "XSHE" or events is None:
                continue
            if all(group in stopped[basis] for group in ("cph", "dm")):
                continue
            try:
                result, diagnostics, reason = score_l2(raw, events, cutoff, columns, basis, stopped[basis], timing)
                values[basis] = result
                point["bases"][basis] = {**diagnostics, "reason": reason}
            except (AssertionError, ValueError) as error:
                stopped[basis].update({g: f"{label} {type(error).__name__}: {str(error)[:400]}"
                                       for g in ("cph", "dm") if g not in stopped[basis]})
        if prepared is not None and "gainmass" not in stopped["E"]:
            try:
                scores, numerators, denominator, error = timing.measure("E.gainmass_score_reference_checked",
                                                                         prepared.score, current, cutoff)
                values.setdefault("E", {}).update({
                    col["formal_column"]: (value, numerator, denominator, None, error)
                    for col, value, numerator in zip([c for c in columns if c["group"] == "gainmass"],
                                                     scores, numerators, strict=True)
                })
            except (AssertionError, ValueError) as error:
                stopped["E"]["gainmass"] = f"{label} {type(error).__name__}: {str(error)[:400]}"
        if label == "09:35":
            for col in columns:
                name, group = col["formal_column"], col["group"]
                anchor = anchors.get(name)
                entry = values.get("E", {}).get(name)
                if entry is not None and anchor is not None and not anchor_value(entry[0], anchor, group):
                    stopped["E"].setdefault(group, f"{label} {name} signed anchor mismatch "
                                           f"observed={entry[0]!r} stored={anchor!r}")
        for col in columns:
            group, name = col["group"], col["formal_column"]
            anchor = anchors.get(name)
            entry = values.get("E", {}).get(name)
            incoming = values.get("R", {}).get(name)
            r_minus_e = (incoming[0] - entry[0] if entry is not None and incoming is not None
                         and np.isfinite(entry[0]) and np.isfinite(incoming[0]) else None)
            for basis in BASES:
                scored = values.get(basis, {}).get(name)
                reason = stopped[basis].get(group)
                if reason is None and basis in ("R", "P"):
                    reason = ("minute_publication_and_reference_pit_unproved" if group == "gainmass"
                              else "received_clock_and_channel_watermark_unproved")
                if scored is None and reason is None:
                    reason = "signed_minute_input_unavailable" if group == "gainmass" else "l2_input_unavailable"
                observed, numerator, denominator, count, error = scored or (None,) * 5
                status = "blocked" if reason else "missing" if pd.isna(observed) else "valid"
                rows.append(dict(date=day, market=market, code=code, cutoff=label,
                    formal_column=name, group=group, basis=basis, status=status, reason=reason,
                    value=observed if reason is None else None, diagnostic_value=observed if reason else None,
                    anchor_0935=anchor, numerator=numerator, denominator=denominator, observable_orders=count,
                    reference_abs_error=error, formula_match=scored is not None,
                    diagnostic_r_minus_e=r_minus_e if basis == "R" else None,
                    anchor_match=None if entry is None or anchor is None or label != "09:35"
                    else anchor_value(entry[0], anchor, group), market_pit=False,
                    parameter_pit=group in ("cph", "dm"),
                    r11_ready=False))
        audit.append(point)
    return rows, dict(points=audit, gainmass_sources=gain_sources, first_failures=stopped)


def run_a(registered, revision, control, sources):
    """Read only the registered A inputs and retain independent group failures."""
    source_spec = json.loads(sources.read_bytes())
    if source_spec["schema"] != "r06-rolling-sources-v1":
        raise ValueError("source manifest schema differs")
    control.mkdir(parents=True, exist_ok=True)
    hot = control / "stage"
    hot.mkdir(exist_ok=True)
    identity = dict(scope_sha256=registered["content_sha256"], revision=revision,
                    source_sha256=sha256(sources.read_bytes()).hexdigest())
    results, frames = [], []
    readers = {}
    for stock in registered["stock_days"]:
        market, day, code = (stock[k] for k in ("market", "date", "code"))
        columns = registered["columns"][market]
        stock_identity = {**identity, "stock": stock, "columns_sha256": content_hash(columns)}
        root = control / market / day / code
        timing = Timings()
        if (root / "checkpoint.json").exists():
            frame, receipt = timing.measure("resume_readback", validate_checkpoint, root,
                                            stock_identity, stock, columns)
            results.append(dict(market=market, date=day, code=code, receipt=receipt["values"],
                                reused=True, sql_queries=0, timings=timing.records))
            frames.append(frame)
            continue
        print(json.dumps(dict(stage="stock_begin", market=market, date=day, code=code)), flush=True)
        anchors, evidence, errors = {}, {}, {}
        specs = source_spec.get("anchors", {})
        names = [col["formal_column"] for col in columns if col["group"] != "gainmass"]
        if market in specs:
            try:
                if market not in readers:
                    readers[market] = AnchorReader(specs[market], market, hot)
                bank, evidence["bank"] = timing.measure("anchor_readback", readers[market].day, day)
                anchors.update({name: bank.at[code, name] for name in names})
            except (KeyError, OSError, RuntimeError, ValueError) as error:
                errors["bank"] = str(error)
        gain = None
        if "gainmass" in source_spec:
            try:
                if "gainmass" not in readers:
                    readers["gainmass"] = GainmassReader(source_spec["gainmass"], hot)
                gain_reader = readers["gainmass"]
                selected = tuple(c["formal_column"] for c in columns if c["group"] == "gainmass")
                bank, evidence["gainmass"] = timing.measure("gainmass.anchor_readback", gain_reader.anchors,
                                                            market, day[:4], selected)
                anchors.update({name: bank.at[(day, code), name] for name in selected})
                gain = timing.measure("gainmass.signed_inputs", gain_reader.stock, day, code)
            except (KeyError, OSError, RuntimeError, ValueError) as error:
                errors["gainmass"] = str(error)
        queries = []
        try:
            raw = timing.measure("l2.bounded_gateway", query_stock, stock, queries)
        except (OSError, RuntimeError, ValueError) as error:
            raw = None
            errors["l2"] = str(error)
        snapshot_io = Counter()
        try:
            heartbeat = timing.measure("snapshot.gateway_and_nine_second_gate", snapshot_coverage, stock, snapshot_io)
        except (OSError, RuntimeError, ValueError) as error:
            heartbeat = {}
            errors["snapshot"] = str(error)
        rows, audit = analyze_stock(stock, columns, (raw, gain), timing, anchors, heartbeat)
        audit.update(anchors=evidence, source_failures=errors, snapshot_io=dict(snapshot_io))
        frame, receipt = write_checkpoint(root, stock_identity, stock, columns, rows, audit, timing.records)
        frames.append(frame)
        results.append(dict(market=market, date=day, code=code, receipt=receipt["values"], reused=False,
                            sql_queries=sum(row["query_count"] for row in queries) + snapshot_io["sql"],
                            queries=queries, snapshot_io=dict(snapshot_io),
                            first_failures=audit["first_failures"], source_failures=errors,
                            timings=timing.records))
        print(json.dumps(dict(stage="stock_complete", market=market, date=day, code=code)), flush=True)
    summary = pd.concat(frames, ignore_index=True)
    data = summary.to_parquet(index=False, compression="zstd")
    durable_bytes(control / "values.parquet", data)
    durable_json(control / "manifest.json", {**identity, "scope": registered, "source_manifest": source_spec,
        "values": dict(bytes=len(data), sha256=sha256(data).hexdigest()), "stock_days": results})
    return summary, results
