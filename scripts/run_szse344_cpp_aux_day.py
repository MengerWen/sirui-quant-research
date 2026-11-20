"""Build native experiment day panels and compare them with an accepted A day."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
import json
from pathlib import Path
from time import perf_counter

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa

from algobench.cancel_phase_registry import cancel_phase_columns
from algobench.config import load_config
from algobench.depth_match_registry import depth_match_columns
from algobench.depth_match_run import validate_panel
from algobench.formal_cancel_source import validate_direction
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_engine import load_frozen_gate_bundle
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_model328_manifest import content_hash
from algobench.formal_model328_sources import resource_settings, source_panel_frame, validate_source_keys
from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE, _dated_query_intervals
from algobench.formal_price_units import resolve_quote_tick_metadata
from algobench.formal_production_source_gaps import production_source_registry, registered_source_candidate
from algobench.formal_reference import load_formal_universe
from algobench.formal_structural_binding import validate_structural_binding
from algobench.ml.artifacts import atomic_write_json
from algobench.paths import ensure_reuse_paths
from build_factor_result_collection import collection_store
from build_szse_model328_performance_gate import read_reference
from probe_szse344_cpp_pages import (
    ROOT, TABLES, NativePageCore, check_assignment_dependency, check_auxiliary_dependencies, envelope, opening_stock_options,
    page_build, run_page, sha256,
)
from snapshot.query_plan import QueryPlan
from snapshot.scheduler import CodeDayInput, ConsumerOutput, DailyScheduler


SOURCES = {"cancel_buy": cancel_phase_columns(), "cancel_sell": cancel_phase_columns(), "depth": depth_match_columns()}
DEPTH_REASONS = ("dependency_unknown", "book_unknown", "lag_state_unknown", "adjacent_order_unknown",
                 "initial_execution_unknown", "remainder_cancel_unknown")


@lru_cache(maxsize=1)
def binding(path):
    return NativePageCore(path)


def decode_sources(encoded, day, code, *, old=False):
    with pa.ipc.open_stream(encoded) as stream:
        packet = stream.read_all()
    expected = ["factors", "proxies", "cancel", "depth"] if old else ["cancel", "depth"]
    if packet.num_rows != 1 or packet.column_names != expected:
        raise ValueError("native stock output envelope differs")
    cancel, depth = [pa.RecordBatch.from_struct_array(packet[name][0].values).to_pylist()
                     for name in ("cancel", "depth")]
    if ([(row["direction"], row["factor_index"]) for row in cancel]
            != [(side, index) for side in range(2) for index in range(24)]
            or [row["factor_index"] for row in depth] != list(range(24))):
        raise ValueError("native auxiliary factor order or count differs")
    results = {}
    for source, rows in (("cancel_buy", cancel[:24]), ("cancel_sell", cancel[24:])):
        columns = SOURCES[source]
        values = {name: row["value"] for name, row in zip(columns, rows, strict=True)}
        audit = {name: value for name, value in rows[0].items() if name not in ("factor_index", "direction", "value")}
        results[source] = (dict(date=day, code=code, **values), dict(date=day, code=code, **audit))
    values = {name: row["value"] for name, row in zip(SOURCES["depth"], depth, strict=True)}
    audit = dict(date=day, code=code, N=depth[0]["orders"])
    for name, row in zip(SOURCES["depth"], depth, strict=True):
        side = name.rsplit("_", 1)[-1]
        count, observable = row["side_orders"], row["observable"]
        audit[f"{side}_orders"] = count
        audit[f"{name}__numerator"] = row["numerator"]
        audit[f"{name}__observable"] = observable
        audit[f"{name}__unknown"] = count - observable
        audit[f"{name}__observable_rate"] = observable / count if count else np.nan
        audit[f"{name}__entropy"] = row["entropy"]
        for reason in DEPTH_REASONS:
            audit[f"{name}__reason__{reason}"] = row[reason]
    results["depth"] = (dict(date=day, code=code, **values), audit)
    if old:
        base, proxies = (pa.RecordBatch.from_struct_array(packet[name][0].values).to_pylist()
                         for name in ("factors", "proxies"))
        values = {}
        for row in (*base, *proxies):
            alias = row["alias"]
            version = "__score_v2" if alias in ("f26_aggburst_c", "f27_childseq_c") else ""
            side = {1: "buy", -1: "sell"}[row["side"]]
            name = alias + version + "__side_" + side + "__den_all_orders__win_0930_0935"
            if name in values:
                raise ValueError("native stock sheet repeated " + name)
            values[name] = row["value"]
        if len(values) != 272 or len({row["denominator"] for row in base}) != 1:
            raise ValueError("native original source inventory or denominator differs")
        audit = dict(date=day, code=code, N=base[0]["denominator"])
        results["old"] = (dict(date=day, code=code, **values), audit)
    return results


@dataclass(frozen=True)
class AuxiliaryConsumer:
    driver: str
    use_binding: bool
    old_runtime: dict | None = None
    old_gate: object = None
    old_structural: dict | None = None

    def __call__(self, item):
        started = perf_counter()
        payload, pages, identities = envelope({kind: getattr(item, kind) for kind in TABLES},
                                               item.date, item.code, 65536)
        packed = perf_counter()
        driver = binding(self.driver) if self.use_binding else Path(self.driver)
        if self.old_runtime is None:
            options = ("opening-auxiliary",)
        else:
            tick = resolve_quote_tick_metadata(date=item.date, code=item.code)
            options = ("opening-four-sources", *opening_stock_options(self.old_runtime, self.old_gate, tick,
                item.date, item.code, purposes=True, structural_binding=self.old_structural))
        configured = perf_counter()
        encoded = run_page(driver, payload, options, timeout=600 if self.old_runtime else 90)
        completed = perf_counter()
        rows = decode_sources(encoded, item.date, item.code, old=self.old_runtime is not None)
        return ConsumerOutput(payload=dict(sources=rows, pack_seconds=packed-started,
            option_seconds=configured-packed, native_seconds=completed-configured, raw_rows=sum(row["rows"] for row in identities.values()),
            payload_bytes=len(payload), input_pages=pages, input_tables=identities))


def exact_panel_difference(expected, actual, columns, *, detailed=False):
    if (not expected.columns.equals(actual.columns) or not expected.dtypes.equals(actual.dtypes)
            or not expected[["date", "code"]].equals(actual[["date", "code"]])):
        raise ValueError("reference panel keys, dtypes or columns differ")
    lhs = expected[list(columns)].to_numpy(np.float64)
    rhs = actual[list(columns)].to_numpy(np.float64)
    same = (np.isnan(lhs) & np.isnan(rhs)) | (lhs.view(np.uint64) == rhs.view(np.uint64))
    if same.all():
        return None
    i, j = map(int, np.argwhere(~same)[0])
    summary = dict(date=str(actual.date.iat[i]), code=str(actual.code.iat[i]), column=columns[j],
                   expected_bits=f"{lhs.view(np.uint64)[i, j]:016x}", actual_bits=f"{rhs.view(np.uint64)[i, j]:016x}")
    if detailed:
        summary.update(differing_positions=int(np.count_nonzero(~same)),
                       differing_stocks=int(np.count_nonzero(np.any(~same, axis=1))),
                       differing_columns={name: int(n) for name, n in zip(columns, np.sum(~same, axis=0), strict=True) if n})
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("build", "reference", "input-preflight", "resource-config", "runtime", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--driver", choices=("binding", "standalone"), required=True)
    parser.add_argument("--sample-codes", nargs="+")
    parser.add_argument("--include-old", action="store_true")
    args = parser.parse_args(argv)
    root = args.output.resolve()
    day = args.date
    observed = observe_scope_resources()
    if observed["cpu_cores"] != 16 or observed["memory_max_bytes"] != 100*1024**3:
        raise ValueError("auxiliary day requires the account's 16-core/100 GiB guard")
    manifest, executable, core, _ = page_build(args.build)
    check_auxiliary_dependencies(manifest, phase=True)
    if args.include_old:
        check_assignment_dependency(manifest)
    preflight = json.loads(args.input_preflight.read_bytes())
    config = preflight["config"]
    if sha256(config["path"]) != config["file_sha256"] or sha256(args.runtime) != preflight["fixed_inputs"]["runtime"]["file_sha256"]:
        raise ValueError("frozen reference configuration or runtime differs")
    runtime = json.loads(args.runtime.read_bytes())
    registry = production_source_registry(runtime)
    cfg = load_config(config["path"])
    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    reference = json.loads(args.reference.read_bytes())
    baseline = read_reference(reference)
    if baseline["date"] != day or not baseline.get("business_correctness_passed"):
        raise ValueError("auxiliary comparison requires the accepted fresh A sample")
    codes = tuple(sorted(load_formal_universe(cfg, [day]).code.astype(str).tolist()))
    if len(codes) != len(set(codes)) or content_hash(codes) != baseline["identity"]["stock_keys_sha256"][day]:
        raise ValueError("current day universe differs from the accepted A identity")
    if args.sample_codes:
        subset = set(args.sample_codes)
        if len(subset) != len(args.sample_codes) or not subset <= set(codes):
            raise ValueError("auxiliary sample code coverage differs from the accepted A universe")
        codes = tuple(code for code in codes if code in subset)
    if any(registered_source_candidate(registry, day, code) for code in codes):
        raise ValueError("selected auxiliary day contains registered source-gap rows")
    specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    intervals = specs.consumer_required_time_intervals(["intraday_open5m_vwap0944_0945_v1"], build_labels=False)
    plan = QueryPlan.for_research(day, codes, tables=TABLES, columns_by_table=FORMAL_L2_COLUMNS_BY_TABLE,
                                 data_time_intervals_by_table=_dated_query_intervals(day, intervals))
    resources = json.loads(args.resource_config.read_bytes())
    settings = resource_settings(resources)
    settings = replace(settings, compute_workers=min(settings.compute_workers, 16-settings.parser_threads_per_stream),
                       streaming_next_day_after_extraction=False)
    use_binding = args.driver == "binding"
    gate = load_frozen_gate_bundle(args.runtime, window_spec=specs.factor_windows["open5m_v1"]).gate if args.include_old else None
    structural = validate_structural_binding(runtime["structural_calibration"]) if args.include_old else None
    consumer = AuxiliaryConsumer(str(core if use_binding else executable), use_binding,
        runtime if args.include_old else None, gate, structural)
    query = []
    scheduler = DailyScheduler(settings, telemetry_sink=lambda row: query.append(asdict(row)),
                               stop_on_failed_streaming_date=True)
    scheduler.register("auxiliary", consumer)
    root.mkdir(parents=True, exist_ok=False)
    mirror = collection_store(dict(root=baseline["output_root"], object_publication=baseline.get("object_publication")),
                              exchange="XSHE", hot_root=root / "reference")
    mirror.hot_root.mkdir(parents=True)
    started = perf_counter()
    run = scheduler.run([plan], manifest_path=root / "scheduler.jsonl", progress_hot_path=root / "progress.jsonl",
                        failure_path=root / "scheduler-failures.jsonl")
    records = {row.code: row for row in run.tasks}
    if (len(run.dates) != 1 or run.dates[0].status not in ("done", "complete")
            or len(records) != len(run.tasks) or set(records) != set(codes)):
        raise ValueError(f"auxiliary scheduler did not complete the registered stock pool: {run.dates!r}")
    payloads = {}
    for code in codes:
        row = records[code]
        if row.status == "skipped_no_data":
            raw = {name: pd.DataFrame(columns=columns) for name, columns in FORMAL_L2_COLUMNS_BY_TABLE.items()}
            payloads[code] = consumer(CodeDayInput(date=day, code=code, **raw)).payload
        elif row.status == "done":
            payloads[code] = row.payload
        else:
            raise ValueError(f"auxiliary stock status differs: {day}/{code}: {row.error}")
    ready = perf_counter()
    comparisons = {}
    panels = {}
    source_columns = dict(SOURCES)
    if args.include_old:
        source_columns["old"] = tuple(row["original_column"] for row in mirror.manifest["features"] if row["source"] == "old")
    for source, columns in source_columns.items():
        results = [value["sources"][source] for value in payloads.values()]
        if any(set(row[0]) != {"date", "code", *columns} for row in results):
            raise ValueError(f"native stock panel schema differs for {source}")
        panel = pd.DataFrame([row[0] for row in results], columns=["date", "code", *columns])
        audit = pd.DataFrame([row[1] for row in results])
        validate_source_keys(panel, day, codes, columns)
        if source == "depth":
            validate_panel(panel, audit, dict(date=day, codes=codes))
        elif source in ("cancel_buy", "cancel_sell"):
            validate_direction(panel, audit, day, codes)
        panel_path, audit_path = root / (source+".parquet"), root / (source+"-audit.parquet")
        panel.to_parquet(panel_path, index=False)
        audit.to_parquet(audit_path, index=False)
        receipt = mirror.load(day, source)
        artifact = next(item for item in receipt["artifacts"] if item["role"] == "panel")
        expected = source_panel_frame(mirror, artifact)
        expected = expected.loc[expected.code.isin(codes)].reset_index(drop=True)
        actual = pd.read_parquet(panel_path)
        panels[source] = actual
        difference = exact_panel_difference(expected, actual, columns, detailed=args.include_old)
        comparisons[source] = dict(rows=len(actual), columns=len(columns), difference=difference,
            panel_sha256=sha256(panel_path), audit_sha256=sha256(audit_path), reference_sha256=artifact["sha256"])
    if args.include_old:
        feature_records = mirror.manifest["features"]
        model_columns = [row["model_column"] for row in feature_records]
        pieces = [panels["old"][["date", "code"]]]
        for source, columns in source_columns.items():
            rename = {f["original_column"]: f["model_column"] for f in feature_records if f["source"] == source}
            pieces.append(panels[source][list(columns)].rename(columns=rename))
        merged = pd.concat(pieces, axis=1)[["date", "code", *model_columns]]
        validate_source_keys(merged, day, codes, model_columns)
        merged_path = root / "model344.parquet"
        merged.to_parquet(merged_path, index=False)
        receipt = mirror.load(day, "model328")
        artifact = next(item for item in receipt["artifacts"] if item["role"] == "panel")
        expected = source_panel_frame(mirror, artifact)
        expected = expected.loc[expected.code.isin(codes)].reset_index(drop=True)
        actual = pd.read_parquet(merged_path)
        comparisons["model344"] = dict(rows=len(actual), columns=len(model_columns),
            difference=exact_panel_difference(expected, actual, model_columns, detailed=True), panel_sha256=sha256(merged_path),
            reference_sha256=artifact["sha256"])
    accepted = not any(row["difference"] for row in comparisons.values())
    schema = "szse344-native-four-source-panel-probe-v1" if args.include_old else "szse344-native-auxiliary-day-v1"
    atomic_write_json(root / "comparison.json", dict(schema_version=schema,
        date=day, driver=args.driver, accepted=accepted, coverage="sample" if args.sample_codes else "full_pool",
        scientific_audits_checked=False,
        sources=comparisons, revision=manifest["revision"], library_sha256=manifest["library_sha256"],
        reference_receipt_sha256=reference["sha256"], input_preflight_sha256=sha256(args.input_preflight),
        runtime_sha256=sha256(args.runtime), universe_sha256=content_hash(codes), queries=query,
        stock_metrics={code: {key: value for key, value in row.items() if key != "sources"} for code, row in payloads.items()},
        panel_ready_seconds=ready-started, comparison_complete_seconds=perf_counter()-started,
        raw_tables_persisted=False))
    print(json.dumps(dict(date=day, accepted=accepted, rows=len(codes), sources=comparisons)))
    return 0 if accepted else 1


if __name__ == "__main__":
    raise SystemExit(main())
