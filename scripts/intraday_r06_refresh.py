"""Run the two registered refresh scorers and their shared F99 projection."""
from __future__ import annotations

from copy import copy
from dataclasses import replace
from hashlib import sha256
import json
from math import fsum
import os
from pathlib import Path
from time import perf_counter_ns, process_time_ns

import numpy as np
import pandas as pd

from algobench.algorithm_purpose_factors import maker_refresh_contribution
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_bytes, durable_json
from algobench.formal_aggregation import reduce_count_directional_matrix
from algobench.formal_contexts import build_order_context_matrix
from algobench.formal_engine import FormalStockDayResult, ScoreParameters, _StockDayExecution, load_frozen_gate_bundle
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_exactness import frame_exactness_identity
from algobench.formal_f40_execution import F40Execution, f40_execution
from algobench.formal_model328_manifest import content_hash
from algobench.formal_pair_workload_routing import pair_stock_native_scope
from algobench.formal_panel import _cached_engine
from algobench.formal_structural_binding import resolve_stock_structural_scales
from intraday_r06_rolling_math import SZSE_OPTIONS, clock_audit, physical_prefix, prefix_identity, rolling_window, select_prefix
from intraday_r06_rolling_run import BASES, Timings, query_stock, validate_checkpoint, write_checkpoint
from intraday_r06_rolling_sources import AnchorReader, read_json
from snapshot.events import build_event_stream


MEMBERS = ("f13_refresh_c", "f40_iceberg_c")
ROOT = Path(__file__).resolve().parents[1]
GIB = 1024**3


class RefreshExecution(_StockDayExecution):
    """Use the formal artifact, pair-stream and censoring paths for the two scorers."""

    def _reduce_outputs(self):
        context = self.aggregation_context
        artifacts = self.artifacts
        spec = self.engine.config.window_spec
        if tuple(sorted(self.proxy_scores)) != self.members:
            raise ValueError("refresh scorer outputs differ from the selected frozen inventory")
        buy_sell_mask = context.count_base_mask & context.sell_side_mask
        if not self.include_f99:
            values = np.column_stack([self.proxy_scores[name] for name in self.members])
            masks = np.column_stack([self.proxy_observable[name] for name in self.members])
            passive = None
            context_ns = 0
        else:
            start = perf_counter_ns()
            scales = resolve_stock_structural_scales(self.engine.structural_parameters, artifacts.code,
                                                     date=artifacts.date)
            params = ScoreParameters.from_mapping(self.engine.specifications[0].parameters)
            tick = artifacts.quote_tick_metadata.raw_units_per_tick if artifacts.quote_tick_metadata else 1.
            contexts = build_order_context_matrix(
                artifacts.lifecycle, artifacts.order_prestate, artifacts.event_prestate,
                tick_size=tick, depth_scale=scales["depth_scale"], input_options=self.input_options,
                marketability_scale_ticks=params.theta_marketability_ticks, book_decay_ticks=params.theta_bbo_ticks,
                window_spec=spec,
            )
            if not np.array_equal(contexts.order_ids, context.order_id):
                raise ValueError("refresh context uses a different order axis")
            index = contexts.ids.index("x06_passive_neartouch")
            passive = contexts.values[:, index]
            first, second = (self.proxy_scores[name] for name in MEMBERS)
            first_known, second_known = (self.proxy_observable[name] for name in MEMBERS)
            values = np.column_stack((first, second, maker_refresh_contribution(np.maximum(first, second), passive)))
            masks = np.column_stack((first_known, second_known,
                                     (first_known | second_known) & contexts.coverage[:, index]))
            context_ns = perf_counter_ns() - start
        reduced = reduce_count_directional_matrix(context, values, preserve_column_sum_order=True)
        numerators = [fsum(values[buy_sell_mask, i]) for i in range(values.shape[1])]
        if passive is not None:
            numerators[-1] = fsum(max(row[0], row[1])*touch
                                  for row, touch in zip(values[buy_sell_mask], passive[buy_sell_mask], strict=True))
        independent = [x/reduced.denominator if reduced.denominator else np.nan for x in numerators]
        np.testing.assert_allclose(reduced.sell, independent, rtol=1e-12, atol=1e-12)
        table = pd.DataFrame(values)
        table["order_id"] = context.order_id
        table["sell_eligible"] = buy_sell_mask
        matching = self.workspace.cached_values("matching")
        f40_edges = self.workspace.cached_values("f40_matching_edges")
        return dict(values=tuple(reduced.sell), numerators=numerators, denominator=reduced.denominator,
                    observable=tuple(masks[buy_sell_mask].sum(axis=0).tolist()), context_ns=context_ns,
                    order_axis=frame_exactness_identity(table),
                    masks=frame_exactness_identity(pd.DataFrame(masks)),
                    f13_edges=tuple(frame_exactness_identity(frame) for frame in matching),
                    f40_edges=tuple(frame_exactness_identity(frame) for frame in f40_edges),
                    f40_telemetry=self.workspace.cached_values("f40_matching_telemetry"),
                    phases=dict(self.phase_seconds), scorers=dict(self.scorer_execution_seconds))

    def run(self):
        # The base execution releases its references at return; this scope owns the candidates.
        try:
            for operation in (self._prepare_execution, self._build_artifacts,
                              self._prepare_scorers, self._score_specifications):
                result = operation()
                if isinstance(result, FormalStockDayResult):
                    return None
                if result is not None:
                    raise RuntimeError("unexpected early return from the formal refresh path")
            return self._reduce_outputs()
        finally:
            candidates = getattr(getattr(self, "artifacts", None), "pair_candidates", None)
            if candidates is not None:
                candidates.close()
            self.__dict__.clear()


def load_refresh_engine(runtime, hot):
    spec = load_formal_evaluation_specs(ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    window = spec.factor_windows["open5m_v1"]
    path = hot / "refresh-runtime.json"
    if not path.exists():
        publication = ObjectPublication.for_path(runtime["path"])
        publication.stage_verified(runtime["path"], path, expected_sha256=runtime["sha256"],
                                   maximum_bytes=4 * 1024**2)
    document = read_json(path, runtime["sha256"])
    gate = load_frozen_gate_bundle(path, window_spec=window)
    bound = _cached_engine(
        str(hot), str(ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v7.yaml"), str(path),
        "score", "sufficient", "stream", "fused", "optimized", window,
        pair_candidate_window_seconds=gate.gate.pair_horizon_seconds,
        pair_candidate_window_events=gate.gate.event_horizon,
        quantity_gate_fraction=gate.gate.quantity_gate_fraction,
        response_lookback_seconds=gate.gate.response_lookback_seconds,
        frozen_gate_bundle_hash=gate.bundle_sha256,
        feature_manifest_path=str(ROOT / "因子/algobench/configs/open5m_corrected_344_scope_v3.json"),
        replay_options=SZSE_OPTIONS, stock_scoring_mode="matrix", order_audit_storage="summary",
    )
    parameters = dict(file_sha256=runtime["sha256"], content_sha256=gate.bundle_sha256,
        dates=[document["kernel_calibration"]["dates"][i] for i in (0, -1)],
        sources=document["source_files"], kernel=document["parameters"],
        structural_sha256=document["structural_calibration_content_sha256"],
        f40={name:document["structural_calibration"]["parameter_groups"][name]["values"]
             for name in ("f40_matching_gates", "lambda40")})
    return bound, parameters


def selected_refresh(engine, prefix, cutoff, stock, *, include_f99=True, pair_scoring_mode="stream",
                     matching_lock=None, members=MEMBERS, factor_input=None, matching_memory_gib=16):
    started, cpu = perf_counter_ns(), process_time_ns()
    selected = copy(engine)
    selected.config = replace(engine.config, window_spec=rolling_window(cutoff, engine.config.window_spec),
                              stock_scoring_mode="reference", pair_scoring_mode=pair_scoring_mode)
    selected.specifications = tuple(spec for spec in selected.specifications
        if selected._count_proxy_alias_by_specification.get(spec.specification_id) in members)
    if len(selected.specifications) != len(members) or (include_f99 and members != MEMBERS):
        raise ValueError("refresh requires the requested frozen scorer specifications")
    execution = RefreshExecution(engine=selected, events=prefix, code=stock["code"], date=stock["date"],
        historical_baselines=None, pair_candidate_staging_path=None, pair_candidate_sinks=(),
        source_projections_only=False, replay_plan=None, factor_input=factor_input, event_prestate_observer=None)
    execution.include_f99 = include_f99
    execution.members = members
    resources = F40Execution(stock=f"{stock['date']}/{stock['code']}", candidate_memory_bytes=128 * 1024**2,
        matching_lock=matching_lock, matching_memory_bytes=matching_memory_gib * GIB if matching_lock else 0)
    with pair_stock_native_scope(), f40_execution(resources):
        result = execution.run()
    if result is not None:
        result.update(wall_ns=perf_counter_ns()-started, cpu_ns=process_time_ns()-cpu)
    return result


def assert_refresh_equivalent(result, reference):
    if result is None or reference is None:
        if result is not reference:
            raise ValueError("refresh reference changed order coverage")
        return
    for field in ("denominator", "observable", "order_axis", "masks", "f13_edges", "f40_edges"):
        if content_hash(result[field]) != content_hash(reference[field]):
            raise ValueError(f"refresh reference differs on {field}")
    np.testing.assert_allclose(result["values"], reference["values"], rtol=1e-12, atol=1e-12)


def analyze_refresh(stock, definitions, engine, raw, anchors, timing, *, matching_lock=None):
    results, audit = [], []
    failures = {}
    if stock["market"] == "XSHG":
        failures.update(E="matching_cutoff_q_equity_evidence_unavailable",
                        R="matching_cutoff_q_equity_evidence_unavailable")
    elif stock["subset"] != "ordinary" and matching_lock is None:
        failures.update(E="heavy_candidate_and_matching_workset_unverified",
                        R="heavy_candidate_and_matching_workset_unverified")
    elif engine is None or raw is None:
        failures.update(E="verified_runtime_or_l2_unavailable", R="verified_runtime_or_l2_unavailable")
    events = None if raw is None else timing.measure("normalize", build_event_stream, raw.order, raw.trade, raw.cancel)
    for label in stock["cutoffs"]:
        cutoff = pd.Timestamp(f"{stock['date']} {label}")
        diagnostics = {"cutoff": label, "bases": {}}
        scored = {}
        for basis in ("E", "R"):
            if basis in failures:
                continue
            try:
                prefix = select_prefix(events, cutoff, basis)
                reference = physical_prefix(raw, cutoff, basis)
                pd.testing.assert_frame_equal(prefix, reference, check_exact=True)
                computed = timing.measure(f"{basis}.refresh", selected_refresh, engine, prefix, cutoff, stock,
                                          matching_lock=matching_lock)
                independent = timing.measure(f"{basis}.physical_reference", selected_refresh,
                                             engine, reference, cutoff, stock, matching_lock=matching_lock)
                assert_refresh_equivalent(computed, independent)
                diagnostics["bases"][basis] = dict(prefix=prefix_identity(prefix), rows=len(prefix),
                    score=None if computed is None else {k:v for k,v in computed.items()
                                                        if k not in ("values","numerators")})
                scored[basis] = computed
                if basis == "E" and label == "09:35" and computed is not None:
                    for c, value in zip(definitions, computed["values"], strict=True):
                        key = c["formal_column"]
                        if key not in anchors or not np.isclose(value, anchors[key], atol=1e-12,
                                                                rtol=1e-12, equal_nan=True):
                            raise ValueError(f"signed 09:35 mismatch for {key}: {value!r} vs {anchors.get(key)!r}")
            except (AssertionError, OSError, RuntimeError, ValueError) as error:
                failures[basis] = f"{label} {type(error).__name__}: {str(error)[:400]}"
        if events is not None:
            diagnostics["clocks"] = clock_audit(events, cutoff)
        for i, col in enumerate(definitions):
            name = col["formal_column"]
            for basis in BASES:
                value = numerator = denominator = observed = None
                result = scored.get(basis)
                if result is not None:
                    value = result["values"][i]
                    numerator = result["numerators"][i]
                    denominator = result["denominator"]
                    observed = result["observable"][i]
                reason = failures.get(basis)
                if basis == "P":
                    reason = "historical_parameter_bundle_unverified"
                elif basis == "R" and reason is None:
                    reason = "received_clock_and_channel_watermark_unproved"
                status = "blocked" if reason else "missing" if pd.isna(value) else "valid"
                results.append(dict(date=stock["date"], market=stock["market"], code=stock["code"], cutoff=label,
                    formal_column=name, group="refresh", basis=basis, status=status, reason=reason,
                    value=value if reason is None else None, diagnostic_value=value if reason else None,
                    numerator=numerator, denominator=denominator, observable_orders=observed,
                    anchor_0935=anchors.get(name), formula_match=result is not None,
                    market_pit=False, parameter_pit=False, r11_ready=False))
        audit.append(diagnostics)
    return results, {"points": audit, "first_failures": failures}


def heavy_sz_admission(reference, stock):
    """Retain the isolated opening resource proof and reserve the current matcher."""
    if (stock["date"], stock["code"]) != (reference["date"], reference["code"]):
        raise ValueError("heavy-stock profile identity differs")
    old = read_json(reference["path"], reference["sha256"])
    previous_peak = old["scope_memory_peak_bytes"]
    if old["exit_code"] or not 0 < previous_peak < 16 * GIB:
        raise ValueError("isolated opening resource proof exceeds the matching reservation")
    account = Path(f"/sys/fs/cgroup/user.slice/user-{os.getuid()}.slice")
    current = int((account / "memory.current").read_text())
    maximum = int((account / "memory.max").read_text())
    if current + 32 * GIB >= maximum:
        raise ValueError("account lacks working margin for the isolated heavy stock")
    runtime = Path(os.environ["SIRUI_GUARD_RUNTIME_ROOT"])
    runtime.mkdir(parents=True, exist_ok=True)
    return str(runtime / "f40-matching.lock"), dict(
        opening_profile=reference, previous_peak_bytes=previous_peak,
        account_memory_current=current, account_memory_maximum=maximum,
        exact_match_graph_reservation=16 * GIB, components_serial=True,
    )


def run_b(registered, revision, control, sources):
    config = json.loads(sources.read_bytes())
    if config["schema"] != "r06-rolling-sources-v1":
        raise ValueError("source manifest schema differs")
    hot = control / "stage"
    hot.mkdir(parents=True, exist_ok=True)
    identity = dict(scope_sha256=registered["content_sha256"], revision=revision,
                    source_sha256=sha256(sources.read_bytes()).hexdigest())
    frames, receipts = [], []
    for stock in registered["stock_days"]:
        day, market, code = (stock[k] for k in ("date", "market", "code"))
        root = control / market / day / code
        definitions = registered["columns"][market]
        stock_identity = {**identity, "stock": stock, "columns_sha256": content_hash(definitions)}
        timing = Timings()
        if (root / "checkpoint.json").is_file():
            frame, receipt = timing.measure("resume_readback", validate_checkpoint, root,
                                           stock_identity, stock, definitions)
            frames.append(frame)
            receipts.append(dict(stock=stock, reused=True, sql_queries=0, timings=timing.records, receipt=receipt))
            continue
        print(json.dumps(dict(stage="stock_begin", date=day, market=market, code=code)), flush=True)
        anchors, sources_found, failures = {}, {}, {}
        try:
            anchor_reader = AnchorReader(config["anchors"][market], market, hot)
            panel, sources_found["anchors"] = timing.measure("anchor_readback", anchor_reader.day, day)
            anchors = {c["formal_column"]: panel.at[code, c["formal_column"]] for c in definitions}
        except (KeyError, OSError, RuntimeError, ValueError) as error:
            failures["anchors"] = str(error)
        engine = raw = matching_lock = None
        queries = []
        if market == "XSHE":
            try:
                if stock["subset"] == "heavy-sz":
                    matching_lock, sources_found["heavy_admission"] = heavy_sz_admission(
                        config["heavy_sz_resource_reference"], stock)
                engine, sources_found["runtime"] = timing.measure("frozen_runtime", load_refresh_engine,
                                                                  config["refresh_runtime"][market], hot)
                if sources_found["anchors"]["runtime"]["runtime_content_sha256"] != sources_found["runtime"]["content_sha256"]:
                    raise ValueError("refresh runtime and panel science differ")
                raw = timing.measure("l2.bounded_gateway", query_stock, stock, queries)
            except (KeyError, OSError, RuntimeError, ValueError) as error:
                failures["runtime_or_input"] = str(error)
        rows, audit = analyze_refresh(stock, definitions, engine, raw, anchors, timing,
                                      matching_lock=matching_lock)
        audit.update(sources=sources_found, source_failures=failures)
        frame, receipt = write_checkpoint(root, stock_identity, stock, definitions, rows, audit, timing.records)
        frames.append(frame)
        receipts.append(dict(stock=stock, reused=False, queries=queries,
            sql_queries=sum(row["query_count"] for row in queries), timings=timing.records, receipt=receipt,
            first_failures=audit["first_failures"], source_failures=failures))
        print(json.dumps(dict(stage="stock_complete", date=day, market=market, code=code)), flush=True)
    summary = pd.concat(frames, ignore_index=True)
    data = summary.to_parquet(index=False, compression="zstd")
    durable_bytes(control / "values.parquet", data)
    durable_json(control / "manifest.json", {**identity, "scope": registered, "source_manifest": config,
        "values": dict(bytes=len(data), sha256=sha256(data).hexdigest()), "stock_days": receipts})
    return summary, receipts
