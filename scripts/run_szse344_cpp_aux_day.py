"""Build native experiment day panels and compare them with an accepted A day."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
import json
from pathlib import Path
import struct
import subprocess
from time import perf_counter

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa

from _szse344_cpp_checkpoints import NativeCheckpoints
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
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code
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
    checkpoints: NativeCheckpoints | None = None

    def command(self, item):
        if self.old_runtime is None:
            return ("opening-auxiliary",)
        tick = resolve_quote_tick_metadata(date=item.date, code=item.code)
        return ("opening-four-sources", *opening_stock_options(self.old_runtime, self.old_gate, tick,
            item.date, item.code, purposes=True, structural_binding=self.old_structural))

    def __call__(self, item):
        started = perf_counter()
        payload, pages, identities = envelope({kind: getattr(item, kind) for kind in TABLES},
                                               item.date, item.code, 65536)
        packed = perf_counter()
        driver = binding(self.driver) if self.use_binding else Path(self.driver)
        options = self.command(item)
        configured = perf_counter()
        encoded = run_page(driver, payload, options, timeout=600 if self.old_runtime else 90)
        completed = perf_counter()
        rows = decode_sources(encoded, item.date, item.code, old=self.old_runtime is not None)
        metrics = dict(pack_seconds=packed-started,
            option_seconds=configured-packed, native_seconds=completed-configured, raw_rows=sum(row["rows"] for row in identities.values()),
            payload_bytes=len(payload), input_pages=pages, input_tables=identities)
        if self.checkpoints:
            self.checkpoints.save(item.code, encoded, metrics)
        return ConsumerOutput(payload=dict(sources=rows, **metrics))


def empty_stock(day, code):
    tables = {name: pd.DataFrame(columns=columns) for name, columns in FORMAL_L2_COLUMNS_BY_TABLE.items()}
    return CodeDayInput(date=day, code=code, **tables)


def native_stock_stream(consumer, plan, day, codes, settings, query, *, stop_after=0):
    """Use the common gateway and let the C++ executable schedule all scored stocks."""
    submitted = {}
    answers = {}
    seen = set()
    request_header = struct.Struct("<4Q")
    response_header = struct.Struct("<4Q")
    with subprocess.Popen([consumer.driver, "opening-stock-stream", str(settings.compute_workers),
            str(settings.streaming_memory_budget_bytes)], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:

        def receive():
            try:
                while True:
                    header = proc.stdout.read(response_header.size)
                    if not header:
                        return
                    ordinal, status, size, nanoseconds = response_header.unpack(header)
                    if size > 16 * 1024**2:
                        raise ValueError("native stock stream output exceeds sixteen MiB")
                    payload = proc.stdout.read(size)
                    if len(payload) != size:
                        raise ValueError("truncated native stock stream response")
                    if status:
                        code = submitted.get(ordinal, {}).get("code", "stream")
                        raise ValueError(f"{day}/{code}: {payload.decode('utf-8', errors='replace')}")
                    row = submitted[ordinal]
                    if row["code"] in answers:
                        raise ValueError("native stock stream returned a repeated stock")
                    code = row.pop("code")
                    row["stream_seconds"] = perf_counter() - row.pop("submitted_at")
                    row["native_seconds"] = nanoseconds / 1e9
                    sources = decode_sources(payload, day, code, old=True)
                    if consumer.checkpoints:
                        consumer.checkpoints.save(code, payload, row)
                    answers[code] = dict(sources=sources, **row)
                    if len(answers) == stop_after:
                        raise InterruptedError(f"injected interruption after {stop_after} stock checkpoints")
            except BaseException:
                if proc.poll() is None:
                    proc.terminate()
                raise

        def send(item):
            started = perf_counter()
            payload, pages, identities = envelope({kind: getattr(item, kind) for kind in TABLES}, day, item.code, 65536)
            packed = perf_counter()
            _, *parameters = consumer.command(item)
            options = ("\0".join(parameters) + "\0").encode("ascii")
            ordinal = len(submitted)
            raw = sum(row["rows"] for row in identities.values())
            budget = max(16 * 1024**2, raw * settings.streaming_memory_bytes_per_input_row, len(payload) + len(options))
            submitted[ordinal] = dict(code=item.code, pack_seconds=packed-started, option_seconds=perf_counter()-packed,
                raw_rows=raw, payload_bytes=len(payload), input_pages=pages, input_tables=identities, submitted_at=perf_counter())
            proc.stdin.write(request_header.pack(ordinal, budget, len(options), len(payload)))
            proc.stdin.write(options)
            proc.stdin.write(payload)
            proc.stdin.flush()

        with ThreadPoolExecutor(max_workers=1) as reader:
            incoming = reader.submit(receive)
            try:
                for item in iter_raw_day_by_code(plan, arrow_threads=settings.parser_threads_per_stream,
                                                 telemetry_sink=lambda row: query.append(asdict(row))):
                    if item.code in seen or item.code not in codes:
                        raise ValueError("gateway stock identity differs from the frozen stream pool")
                    seen.add(item.code)
                    send(item)
                for code in sorted(codes):
                    if code not in seen:
                        send(empty_stock(day, code))
                proc.stdin.close()
            except BaseException:
                if proc.poll() is None:
                    proc.terminate()
                incoming.result()
                raise
            incoming.result()
        if proc.wait() or set(answers) != set(codes):
            raise ValueError("native stock stream did not close the entire frozen stock pool")
    return {code: answers[code] for code in codes}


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
    parser.add_argument("--driver", choices=("binding", "standalone", "native-stream"), required=True)
    parser.add_argument("--sample-codes", nargs="+")
    parser.add_argument("--include-old", action="store_true")
    parser.add_argument("--checkpoints", type=Path)
    parser.add_argument("--inject-stop-after", type=int, default=0)
    args = parser.parse_args(argv)
    if args.driver == "native-stream" and not args.include_old:
        parser.error("the standalone stock stream produces all four sources")
    if args.checkpoints and not args.include_old:
        parser.error("native checkpoints are bound to a full four-source run")
    if args.inject_stop_after and not (args.checkpoints and args.driver == "native-stream"
            and args.sample_codes and 0 < args.inject_stop_after < len(args.sample_codes)):
        parser.error("interrupt injection requires a proper synchronized subset of a checkpointed sample")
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
    resources = json.loads(args.resource_config.read_bytes())
    settings = resource_settings(resources)
    settings = replace(settings, compute_workers=min(settings.compute_workers, 16-settings.parser_threads_per_stream),
                       streaming_next_day_after_extraction=False)
    use_binding = args.driver == "binding"
    gate = load_frozen_gate_bundle(args.runtime, window_spec=specs.factor_windows["open5m_v1"]).gate if args.include_old else None
    structural = validate_structural_binding(runtime["structural_calibration"]) if args.include_old else None
    checkpoints = NativeCheckpoints.initialize(args.checkpoints, dict(date=day, driver=args.driver,
        runtime_sha256=sha256(args.runtime), library_sha256=manifest["library_sha256"],
        executable_sha256=manifest["executable_sha256"], scope_sha256=baseline["identity"]["scientific_identity"]["feature_manifest_sha256"],
        reference_sha256=reference["sha256"], stock_keys_sha256=content_hash(codes), input_preflight=sha256(args.input_preflight),
        resource_config=sha256(args.resource_config))) if args.checkpoints else None
    consumer = AuxiliaryConsumer(str(core if use_binding else executable), use_binding,
        runtime if args.include_old else None, gate, structural, checkpoints)
    query = []
    root.mkdir(parents=True, exist_ok=False)
    mirror = collection_store(dict(root=baseline["output_root"], object_publication=baseline.get("object_publication")),
                              exchange="XSHE", hot_root=root / "reference")
    mirror.hot_root.mkdir(parents=True)
    started = perf_counter()
    payloads = {}
    if checkpoints:
        for code in codes:
            state = checkpoints.load(code)
            if state is not None:
                encoded, metrics = state
                payloads[code] = dict(sources=decode_sources(encoded, day, code, old=True), **metrics)
    reused = len(payloads)
    missing = tuple(code for code in codes if code not in payloads)
    if missing:
        plan = QueryPlan.for_research(day, missing, tables=TABLES, columns_by_table=FORMAL_L2_COLUMNS_BY_TABLE,
                                     data_time_intervals_by_table=_dated_query_intervals(day, intervals))
    if missing and args.driver == "native-stream":
        payloads.update(native_stock_stream(consumer, plan, day, frozenset(missing), settings, query,
                                           stop_after=args.inject_stop_after))
    elif missing:
        scheduler = DailyScheduler(settings, telemetry_sink=lambda row: query.append(asdict(row)),
                                   stop_on_failed_streaming_date=True)
        scheduler.register("auxiliary", consumer)
        run = scheduler.run([plan], manifest_path=root / "scheduler.jsonl", progress_hot_path=root / "progress.jsonl",
                            failure_path=root / "scheduler-failures.jsonl")
        records = {row.code: row for row in run.tasks}
        if (len(run.dates) != 1 or run.dates[0].status not in ("done", "complete")
                or len(records) != len(run.tasks) or set(records) != set(missing)):
            raise ValueError(f"auxiliary scheduler did not complete the registered stock pool: {run.dates!r}")
        for code in missing:
            row = records[code]
            if row.status == "skipped_no_data":
                payloads[code] = consumer(empty_stock(day, code)).payload
            elif row.status == "done":
                payloads[code] = row.payload
            else:
                raise ValueError(f"auxiliary stock status differs: {day}/{code}: {row.error}")
    payloads = {code: payloads[code] for code in codes}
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
        stock_checkpoints=dict(reused=reused, newly_scored=len(missing), identity=checkpoints.identity if checkpoints else None),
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
