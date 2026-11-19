"""Paired E-basis timings on identical in-memory prefixes and one warmup round."""
from __future__ import annotations

from collections import defaultdict
from functools import partial
from hashlib import sha256
import json
from statistics import median
from time import perf_counter_ns, process_time_ns

import pandas as pd

from algobench.cancel_phase_panel import compute_phase_from_lifecycle
from algobench.depth_match_factors import aggregate_depth_match
from algobench.depth_match_panel import project_depth_match_events
from algobench.durable_control import durable_json
from algobench.formal_engine import Artifact, build_shared_artifacts
from intraday_r06_rolling_math import (
    CostDistribution, FIVE_MINUTES, SZSE_OPTIONS, prefix_identity, prepare_szse_lifecycle,
    rolling_window, select_prefix,
)
from intraday_r06_rolling_run import Timings, query_stock
from intraday_r06_rolling_sources import GainmassReader
from snapshot.events import build_event_stream


def paired_measurement(scenarios):
    """Warm once, then alternate order and record all three matched rounds."""
    schedule = tuple(scenarios)
    for operation in scenarios.values():
        operation()
    records = defaultdict(list)
    for turn in range(3):
        order = schedule if turn % 2 == 0 else schedule[::-1]
        for name in order:
            start, cpu = perf_counter_ns(), process_time_ns()
            scenarios[name]()
            records[name].append(dict(wall_ns=perf_counter_ns()-start, cpu_ns=process_time_ns()-cpu))
    return dict(records)


def a_scenarios(prefix, cutoff, distribution, current):
    def cost():
        distribution.score(current, cutoff, verify=False)

    scenarios = {}
    if prefix is not None:
        def groups(cph=False, dm=False, gainmass=False):
            lifecycle, canonical = prepare_szse_lifecycle(prefix, cutoff)
            if cph:
                for side in ("buy", "sell"):
                    compute_phase_from_lifecycle(lifecycle, canonical, direction=side,
                                                 window_spec=rolling_window(cutoff))
            if dm:
                times = dict(window_start=(cutoff-FIVE_MINUTES).time(), cutoff=cutoff.time())
                projection = project_depth_match_events(prefix, replay_options=SZSE_OPTIONS,
                                                        canonical_ordered=True, **times)
                aggregate_depth_match(projection, **times)
            if gainmass:
                cost()
        scenarios = {"S": groups, "S+CPH": partial(groups, cph=True), "S+DM": partial(groups, dm=True),
                     "S+CPH+DM+GAINMASS": partial(groups, cph=True, dm=True, gainmass=distribution is not None)}
    if distribution is not None:
        scenarios["GAINMASS"] = cost
    return scenarios


def b_scenarios(engine, prefix, cutoff, stock):
    from intraday_r06_refresh import MEMBERS, selected_refresh
    evaluate = partial(selected_refresh, engine, prefix, cutoff, stock)

    def shared():
        artifacts = build_shared_artifacts(prefix, prestate_top_n=engine.config.prestate_top_n,
            trade_lookback_ms=engine.config.trade_lookback_ms,
            event_replay_mode=engine.config.event_replay_mode, replay_options=engine.config.replay_options,
            required_artifacts={Artifact.LIFECYCLE, Artifact.PRESTATE},
            window_spec=rolling_window(cutoff, engine.config.window_spec))
        if artifacts.pair_candidates is not None:
            artifacts.pair_candidates.close()

    return {"S": shared,
            "S+F13": partial(evaluate, include_f99=False, members=MEMBERS[:1]),
            "S+F40": partial(evaluate, include_f99=False, members=MEMBERS[1:]),
            "S+F13+F40": partial(evaluate, include_f99=False),
            "S+F13+F40+F99": evaluate}


def summarize_points(points):
    by_scenario = defaultdict(lambda: [0, 0, 0])
    for point in points:
        for name, rows in point["timing"].items():
            for repeat, row in enumerate(rows):
                by_scenario[name][repeat] += row["wall_ns"]
    return {name: dict(round_wall_ns=rounds, median_wall_ns=median(rounds))
            for name, rounds in by_scenario.items()}


def run_cost_only(registered, revision, control, source_path):
    if registered["subset"] not in (None, "ordinary"):
        raise ValueError("paired timings are limited to ordinary stocks")
    if registered["batch"] == "B" and registered["subset"] is None:
        raise ValueError("B paired timings require the ordinary subset")
    sources = json.loads(source_path.read_bytes())
    control.mkdir(parents=True, exist_ok=False)
    hot = control / "stage"
    hot.mkdir()
    a_batch = registered["batch"] == "A"
    gain = GainmassReader(sources["gainmass"], hot) if a_batch else None
    engine = None
    stock_days = []
    for stock in registered["stock_days"]:
        date, code, market = (stock[k] for k in ("date", "code", "market"))
        print(json.dumps(dict(stage="timing_stock_begin", date=date, code=code, market=market)), flush=True)
        timing = Timings()
        queries, points = [], []
        events = None
        if market == "XSHE":
            raw = timing.measure("l2.bounded_gateway", query_stock, stock, queries)
            if raw is not None:
                events = timing.measure("l2.normalize", build_event_stream, raw.order, raw.trade, raw.cancel)
            if not a_batch and engine is None:
                from intraday_r06_refresh import load_refresh_engine
                engine, _ = timing.measure("frozen_runtime", load_refresh_engine,
                                           sources["refresh_runtime"][market], hot)
        distribution = current = minute_identity = None
        if gain is not None:
            previous, current, k, previous_day, minute_identity = timing.measure("gainmass.signed_inputs",
                                                                                gain.stock, date, code)
            distribution = timing.measure("gainmass.previous_cost_distribution", CostDistribution,
                                          previous, previous_day, k)
        for label in stock["cutoffs"]:
            cutoff = pd.Timestamp(f"{date} {label}")
            start, cpu = perf_counter_ns(), process_time_ns()
            prefix = select_prefix(events, cutoff, "E") if events is not None else None
            prefix_timing = None if prefix is None else dict(wall_ns=perf_counter_ns()-start,
                                                              cpu_ns=process_time_ns()-cpu)
            if a_batch:
                scenarios = a_scenarios(prefix, cutoff, distribution, current)
            else:
                scenarios = b_scenarios(engine, prefix, cutoff, stock) if prefix is not None else {}
            points.append(dict(cutoff=label, prefix=None if prefix is None else prefix_identity(prefix),
                               prefix_timing=prefix_timing,
                               timing=paired_measurement(scenarios)))
        stock_days.append(dict(stock=stock, points=points, summary=summarize_points(points),
                               normalization_and_io_timing=timing.records, queries=queries,
                               signed_minute_identity=minute_identity))
        durable_json(control / "timing.json", dict(scope_sha256=registered["content_sha256"],
            revision=revision, source_sha256=sha256(source_path.read_bytes()).hexdigest(),
            warmup_rounds=1, measured_rounds=3, stock_days=stock_days))
        print(json.dumps(dict(stage="timing_stock_complete", date=date, code=code, market=market)), flush=True)
