"""Build native experiment day panels and compare them with an accepted A day."""
from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field, replace
from functools import lru_cache
import gzip
import json
from pathlib import Path
import re
import struct
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from _szse344_cpp_checkpoints import NativeCheckpoints
from _szse344_cpp_order_recovery import read_order_permutation, restore_order_permutation, restore_signed_sequence_order
from algobench.cancel_phase_registry import cancel_phase_columns
from algobench.config import load_config
from algobench.depth_match_registry import depth_match_columns
from algobench.depth_match_run import validate_panel
from algobench.formal_cancel_source import validate_direction
from algobench.formal_derived_fragments import OwnedRawBankAuditInput, persisted_raw_bank_audit_fingerprint
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_engine import load_frozen_gate_bundle
from algobench.formal_exactness import frame_exactness_identity, identities_sha256
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_factor_run_schedule import business_clock
from algobench.formal_model328_manifest import content_hash
from algobench.formal_model328_sources import resource_settings, source_panel_frame, validate_source_keys
from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE, _dated_query_intervals
from algobench.formal_price_units import resolve_quote_tick_metadata
from algobench.formal_production_audit import CENSORING_FIELDS, daily_production_audit, read_accepted_day_audit
from algobench.formal_production_source_gaps import production_source_registry, registered_source_candidate
from algobench.formal_reference import load_formal_universe
from algobench.formal_structural_binding import validate_structural_binding
from algobench.ml.artifacts import atomic_write_json
from algobench.paths import ensure_reuse_paths
from build_factor_result_collection import collection_store
from build_szse_model328_performance_gate import read_reference, scientific_audits
from compare_factor_bank_days import accepted_sample
from probe_szse344_cpp_pages import (
    OPENING_MAXIMUM_FIELDS, ROOT, TABLES, NativePageCore, check_assignment_dependency, check_auxiliary_dependencies,
    compare_opening_attribution, decode_opening_attribution, envelope, opening_stock_options,
    page_build, reference_opening_attribution, run_page, sha256,
)
from snapshot.native_doris_prepared import prepared_mysql_factory, prepared_mysql_identity
from snapshot.page_processing import stock_page_to_pandas
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code
from snapshot.scheduler import CodeDayInput, ConsumerOutput, DailyScheduler


SOURCES = {"cancel_buy": cancel_phase_columns(), "cancel_sell": cancel_phase_columns(), "depth": depth_match_columns()}


@lru_cache(maxsize=1)
def binding(path):
    return NativePageCore(path)


@lru_cache(maxsize=512)
def native_opening_column(alias, direction):
    version = "__score_v2" if alias in ("f26_aggburst_c", "f27_childseq_c") else ""
    side = {1: "buy", -1: "sell"}[direction]
    return alias + version + "__side_" + side + "__den_all_orders__win_0930_0935"


def decode_sources(encoded, day, code, *, old=False, numeric_hash=None):
    with pa.ipc.open_stream(encoded) as stream:
        packet = stream.read_all()
    expected = ["factors", "proxies", "order_maxima", "matching", "f40_matching_edges", "cancel", "depth"] if old else ["cancel", "depth"]
    if packet.num_rows != 1 or packet.column_names != expected:
        raise ValueError("native stock output envelope differs")
    cancel, depth = (packet[name][0].values for name in ("cancel", "depth"))
    if (cancel.null_count or depth.null_count
            or cancel.field("direction").to_pylist() != [0] * 24 + [1] * 24
            or cancel.field("factor_index").to_pylist() != list(range(24)) * 2
            or depth.field("factor_index").to_pylist() != list(range(24))):
        raise ValueError("native auxiliary factor order or count differs")
    results = {}
    cancel_values = cancel.field("value").to_pylist()
    for side, source in enumerate(("cancel_buy", "cancel_sell")):
        first = side * 24
        values = dict(zip(SOURCES[source], cancel_values[first:first + 24], strict=True))
        audit = {field.name: cancel.field(field.name)[first].as_py()
                 for field in cancel.type if field.name not in ("factor_index", "direction", "value")}
        results[source] = (dict(date=day, code=code, **values), dict(date=day, code=code, **audit))
    from algobench.formal_opening_depth_native import depth_rows
    results["depth"] = depth_rows(lambda field: depth.field(field).to_pylist(), day, code,
                                  include_empty_fields=True)
    if old:
        base, proxies = (packet[name][0].values for name in ("factors", "proxies"))
        values = {}
        for group in (base, proxies):
            if group.null_count:
                raise ValueError("native original source has a null factor record")
            columns = (group.field(name).to_pylist() for name in ("alias", "side", "value"))
            for alias, side, value in zip(*columns, strict=True):
                name = native_opening_column(alias, side)
                if name in values:
                    raise ValueError("native stock sheet repeated " + name)
                values[name] = value
        denominators = base.field("denominator").to_pylist()
        if len(values) != 272 or len(set(denominators)) != 1:
            raise ValueError("native original source inventory or denominator differs")
        audit = dict(date=day, code=code, N=denominators[0])
        results["old"] = (dict(date=day, code=code, **values), audit)
        results["order_maxima"] = decode_opening_attribution(packet)
        matching, = pa.RecordBatch.from_struct_array(packet["matching"][0].values).to_pylist()
        results["matching"] = matching
        kind = "f40_matching_edges"
        edges = pa.Table.from_batches([pa.RecordBatch.from_struct_array(packet[kind][0].values)])
        if edges.num_rows != matching["f40_matches"]:
            raise ValueError("native F40 edge audit does not cover the selected matching")
        fingerprint = persisted_raw_bank_audit_fingerprint(kind, OwnedRawBankAuditInput(kind, edges),
            date=day, code=code, numeric_hash=numeric_hash)
        results["f40_matching_audit"] = dict(row_count=edges.num_rows, logical_fingerprint=fingerprint)
    return results


@dataclass(frozen=True)
class AuxiliaryConsumer:
    driver: str
    use_binding: bool
    old_runtime: dict | None = None
    old_gate: object = None
    old_structural: dict | None = None
    checkpoints: NativeCheckpoints | None = None
    response_budget: int = 2 * 1024**3
    iceberg_budget: int = 1024**3
    trace_input_codes: frozenset[str] = frozenset()
    memory_bytes_per_input_row: int = 0
    stock_workspace: dict = field(default_factory=dict)
    clock_start: float = 0.0
    parallel_iceberg: bool = False

    def workspace(self, item):
        quota = item.input_rows * self.memory_bytes_per_input_row
        usable = quota * 3 // 4
        response, iceberg = self.stock_workspace.get(item.code, (self.response_budget, self.iceberg_budget))
        return (max(response, min(usable, 32 * 1024**3)), max(iceberg, min(usable, 16 * 1024**3)))

    def estimated_stock_bytes(self, item):
        estimate = item.input_rows * self.memory_bytes_per_input_row
        floors = self.stock_workspace.get(item.code)
        if floors is None and (self.response_budget, self.iceberg_budget) != (2 * 1024**3, 1024**3):
            floors = self.response_budget, self.iceberg_budget
        return max(estimate, max(floors) + 2 * 1024**3) if floors else estimate

    def overlapping_stock_bytes(self, item, estimate, *, early_bbo=False):
        response, iceberg = self.workspace(item)
        own_workspace = item.input_rows * self.memory_bytes_per_input_row
        during_iceberg = response if early_bbo else response // 2
        return max(estimate, iceberg + during_iceberg + 4 * 1024**3,
                   response + own_workspace + 4 * 1024**3)

    def command(self, item):
        if self.old_runtime is None:
            return ("opening-auxiliary",)
        tick = resolve_quote_tick_metadata(date=item.date, code=item.code)
        response, iceberg = self.workspace(item)
        return ("opening-four-sources", *opening_stock_options(self.old_runtime, self.old_gate, tick,
            item.date, item.code, purposes=True, structural_binding=self.old_structural,
            response_budget=response, iceberg_budget=iceberg))

    def __call__(self, item):
        started = perf_counter()
        multisets = {} if item.code in self.trace_input_codes else None
        payload, pages, identities = envelope({kind: getattr(item, kind) for kind in TABLES},
                                               item.date, item.code, 65536, input_multisets=multisets)
        packed = perf_counter()
        driver = binding(self.driver) if self.use_binding else Path(self.driver)
        options = self.command(item)
        configured = perf_counter()
        encoded = run_page(driver, payload, options, timeout=600 if self.old_runtime else 90)
        completed = perf_counter()
        rows = decode_sources(encoded, item.date, item.code, old=self.old_runtime is not None)
        metrics = dict(pack_seconds=packed-started,
            option_seconds=configured-packed, native_seconds=completed-configured, raw_rows=sum(row["rows"] for row in identities.values()),
            payload_bytes=len(payload), input_pages=pages, input_tables=identities,
            page_available_seconds=started-self.clock_start,
            factor_packet_received_seconds=completed-self.clock_start)
        if multisets is not None:
            metrics["input_table_multisets"] = multisets
        if self.old_runtime is not None:
            metrics["response_budget_bytes"], metrics["iceberg_budget_bytes"] = self.workspace(item)
        if self.checkpoints:
            self.checkpoints.save(item.code, encoded, metrics)
        return ConsumerOutput(payload=dict(sources=rows, **metrics))


def empty_stock(day, code):
    tables = {name: pd.DataFrame(columns=columns) for name, columns in FORMAL_L2_COLUMNS_BY_TABLE.items()}
    return CodeDayInput(date=day, code=code, **tables)


def native_stock_stream(consumer, plan, day, codes, settings, query, *, stop_after=0, arrow_pages=False,
                        numeric_hash=None, compact_pages=False, required_input_hashes=None, context_codes=(),
                        order_permutation=None, popen_factory_by_table=None, pack_workers=1):
    """Use the common gateway and let the C++ executable schedule all scored stocks."""
    if context_codes and required_input_hashes is None:
        raise ValueError("unscored extraction context requires an ordered input signature")
    extraction_codes = frozenset(codes).union(context_codes)
    submitted = {}
    answers = {}
    rejected = {}
    seen = set()
    request_header = struct.Struct("<4Q")
    response_header = struct.Struct("<4Q")
    command = [consumer.driver, "opening-stock-stream", str(settings.compute_workers),
               str(settings.streaming_memory_budget_bytes), str(settings.streaming_compute_workers_after_extraction)]
    if consumer.parallel_iceberg:
        command.append("parallel-iceberg")
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:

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
                    received = perf_counter()
                    row["stream_seconds"] = received - row.pop("submitted_at")
                    row["factor_packet_received_seconds"] = received - consumer.clock_start
                    row["native_seconds"] = nanoseconds / 1e9
                    sources = decode_sources(payload, day, code, old=True, numeric_hash=numeric_hash)
                    row["decode_seconds"] = perf_counter() - received
                    if consumer.checkpoints:
                        consumer.checkpoints.save(code, payload, row)
                    answers[code] = dict(sources=sources, **row)
                    if len(answers) == stop_after:
                        raise InterruptedError(f"injected interruption after {stop_after} stock checkpoints")
            except BaseException:
                if proc.poll() is None:
                    proc.terminate()
                raise

        def pack(item):
            started = perf_counter()
            multisets = {} if item.code in consumer.trace_input_codes else None
            tables = {kind: getattr(item, kind) for kind in TABLES}
            payload, pages, identities = envelope(tables, day, item.code, 65536,
                input_multisets=multisets, numeric_hash=numeric_hash, compact=compact_pages)
            return started, tables, payload, pages, identities, multisets, perf_counter() - started

        def send(item, packed):
            started, tables, payload, pages, identities, multisets, pack_seconds = packed
            restored_input = None
            if required_input_hashes is not None:
                expected = required_input_hashes[item.code]
                measured = identities_sha256(identities)
                if measured != expected and "order" in identities:
                    order = tables["order"]
                    frame = stock_page_to_pandas(order) if isinstance(order, pa.Table) else order
                    restored = restore_signed_sequence_order(frame, identities, expected)
                    recovery = dict(method="stable_sequence_order", original_sha256=measured)
                    if restored is None and order_permutation and order_permutation["code"] == item.code:
                        restored = restore_order_permutation(frame, order_permutation)
                        recovery.update(method="signed_permutation", certificate_sha256=order_permutation["certificate_sha256"])
                    if restored is not None:
                        restore_started = perf_counter()
                        payload, pages, identities = envelope({**tables, "order": restored}, day, item.code, 65536,
                            input_multisets=multisets, numeric_hash=numeric_hash, compact=compact_pages)
                        pack_seconds += perf_counter() - restore_started
                        restored_input = recovery
                        measured = identities_sha256(identities)
                if measured != expected:
                    rejected[item.code] = dict(input_tables=identities, native_compute_skipped=True)
                    if restored_input is not None:
                        rejected[item.code]["input_order_recovery"] = restored_input
                    return
            option_started = perf_counter()
            _, *parameters = consumer.command(item)
            ordinal = len(submitted)
            raw = sum(row["rows"] for row in identities.values())
            response, iceberg = consumer.workspace(item)
            estimate = consumer.estimated_stock_bytes(item)
            if consumer.parallel_iceberg and estimate >= 8 * 1024**3:
                early = consumer.overlapping_stock_bytes(item, estimate, early_bbo=True)
                concurrent = consumer.overlapping_stock_bytes(item, estimate)
                if early <= settings.streaming_memory_budget_bytes:
                    parameters.append("allow-early-bbo")
                    estimate = early
                elif concurrent <= settings.streaming_memory_budget_bytes:
                    parameters.append("allow-heavy-overlap")
                    estimate = concurrent
            options = ("\0".join(parameters) + "\0").encode("ascii")
            budget = max(16 * 1024**2, estimate, len(payload) + len(options))
            submitted[ordinal] = dict(code=item.code, pack_seconds=pack_seconds, option_seconds=perf_counter()-option_started,
                raw_rows=raw, payload_bytes=len(payload), input_pages=pages, input_tables=identities, submitted_at=perf_counter(),
                page_available_seconds=started-consumer.clock_start,
                response_budget_bytes=response, iceberg_budget_bytes=iceberg)
            if multisets is not None:
                submitted[ordinal]["input_table_multisets"] = multisets
            if restored_input is not None:
                submitted[ordinal]["input_order_recovery"] = restored_input
            proc.stdin.write(request_header.pack(ordinal, budget, len(options), len(payload)))
            proc.stdin.write(options)
            proc.stdin.write(payload)
            proc.stdin.flush()

        pack_pool = ThreadPoolExecutor(max_workers=pack_workers) if pack_workers > 1 else nullcontext()
        with ThreadPoolExecutor(max_workers=1) as reader, pack_pool as packing:
            incoming = reader.submit(receive)
            queued = deque()

            def send_next():
                stock, packet = queued.popleft()
                send(stock, packet.result())

            def submit(item):
                if packing is None:
                    send(item, pack(item))
                else:
                    if len(queued) == pack_workers:
                        send_next()
                    queued.append((item, packing.submit(pack, item)))

            try:
                for item in iter_raw_day_by_code(plan, arrow_threads=settings.parser_threads_per_stream,
                                                 telemetry_sink=lambda row: query.append(asdict(row)),
                                                 arrow_frames=arrow_pages,
                                                 popen_factory_by_table=popen_factory_by_table):
                    if item.code in seen or item.code not in extraction_codes:
                        raise ValueError("gateway stock identity differs from the frozen stream pool")
                    seen.add(item.code)
                    if item.code in codes:
                        submit(item)
                for code in sorted(codes):
                    if code not in seen:
                        submit(empty_stock(day, code))
                while queued:
                    send_next()
                proc.stdin.close()
            except BaseException:
                if proc.poll() is None:
                    proc.terminate()
                try:
                    proc.stdin.close()
                except BrokenPipeError:
                    pass
                incoming.result()
                raise
            incoming.result()
        if proc.wait() or (answers.keys() | rejected.keys()) != set(codes):
            raise ValueError("native stock stream did not close the entire frozen stock pool")
    return {code: rejected[code] if code in rejected else answers[code] for code in codes}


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


def compare_stored_panel(store, artifact, native_path, codes, columns, *, detailed):
    if store.publisher:
        with TemporaryDirectory(prefix="source-panel-", dir=store.hot_root) as temporary:
            path = Path(temporary) / "factors.parquet"
            store.publisher.stage_verified(artifact["path"], path, expected_sha256=artifact["sha256"],
                                          maximum_bytes=64 * 1024**2)
            reference = pq.read_table(path)
    else:
        path = Path(artifact["path"])
        if sha256(path) != artifact["sha256"]:
            raise ValueError("reference Parquet file digest differs")
        reference = pq.read_table(path)
    native = pq.read_table(native_path)
    reference = reference.filter(pc.is_in(reference["code"], value_set=pa.array(codes)))
    if not reference.schema.equals(native.schema, check_metadata=False):
        raise ValueError("reference and native Parquet schemas differ")
    if len(reference) != len(native) or not reference.select(["date", "code"]).equals(native.select(["date", "code"])):
        raise ValueError("reference and native Parquet keys differ")
    for column in columns:
        expected_nulls = reference[column].is_null()
        actual_nulls = native[column].is_null()
        if not expected_nulls.equals(actual_nulls):
            row = int(np.flatnonzero(expected_nulls.to_numpy() != actual_nulls.to_numpy())[0])
            return len(native), dict(date=native["date"][row].as_py(), code=native["code"][row].as_py(), column=column,
                                     expected_null=expected_nulls[row].as_py(), actual_null=actual_nulls[row].as_py())
    return len(native), exact_panel_difference(reference.to_pandas(), native.to_pandas(), columns, detailed=detailed)


def compare_auxiliary_audit(reference, native, source):
    if not reference[["date", "code"]].equals(native[["date", "code"]]):
        raise ValueError("signed auxiliary audit keys differ")
    execution_fields = {"replay_options", "lifecycle_clean_integer_reduction"} if source != "depth" else set()
    missing = set(reference) - set(native) - execution_fields
    shared = [column for column in reference if column in native and column not in ("date", "code")]
    if not shared:
        raise ValueError("signed auxiliary evidence has no comparable fields")
    differing = {}
    for column in shared:
        left, right = reference[column], native[column]
        if "__reason__" in column and left.dtype.kind == "f" and right.dtype.kind in "iu":
            converted = right.astype(left.dtype)
            if not converted.astype(right.dtype).equals(right):
                raise ValueError("depth reason count exceeds its reference encoding range")
            right = converted
        if frame_exactness_identity(left.to_frame()) != frame_exactness_identity(right.to_frame()):
            differing[column] = str(left.dtype), str(right.dtype)
    return dict(columns=shared, differing_columns=differing,
                missing_fields=sorted(missing),
                reference_only=sorted(set(reference) - set(native)), native_only=sorted(set(native) - set(reference)))


def compare_production_audit(mirror, day, payloads):
    codes = tuple(payloads)
    available = {code for code, row in payloads.items() if row["raw_rows"]}
    proxy = []
    for code in codes:
        if code in available:
            row = payloads[code]["sources"]["matching"]
            proxy.append(dict(code=code, special_positive_gap_edges=row["special_positive_gap_edges"],
                aggressive_censoring=dict(specification_id="f26_adjacent_v2", observation="strict_lt_fixed_3.11_seconds",
                    message_axis="S", **{field: row[field] for field in CENSORING_FIELDS})))
    native = daily_production_audit(dict(date=day, expected_codes=list(codes), available_codes=sorted(available),
        no_evidence_codes=sorted(set(codes) - available), stock_proxy_bank_telemetry=proxy), market="XSHE")
    reference, reference_artifact = read_accepted_day_audit(mirror, day)
    left = [row for row in reference["stocks"] if row["code"] in payloads]
    differences = {}
    for signed, measured in zip(left, native["stocks"], strict=True):
        if signed["code"] != measured["code"]:
            raise ValueError("signed production audit stock order differs")
        delta = {key: [signed[key], value] for key, value in measured.items() if signed[key] != value}
        if delta:
            differences[measured["code"]] = delta
    return native, dict(compared_stocks=len(left), differing_stocks=len(differences),
        discrepancies=dict(list(differences.items())[:12]), native_sha256=native["content_sha256"],
        reference_sha256=reference["content_sha256"], reference_artifact=reference_artifact)


def complete_signed_stock_audits(inputs, maxima, matching, f40, methods):
    return bool(inputs and maxima and matching and f40 and methods
        and not inputs["uncovered_nonempty"] and not maxima["stocks_without_signed_arrays"]
        and not matching["stocks_without_signed_counts"] and not f40["stocks_without_signed_edges"])


def read_signed_reference(baseline, codes, include_old):
    started = perf_counter()
    stock_keys = frozenset(codes)
    maxima, matching = {}, {}

    def collect_maxima(rows):
        for row in rows:
            code = row["code"]
            if code not in stock_keys:
                continue
            directional = row.get("mechanism_audit", {}).get("directional_maxima")
            if directional:
                maxima[code] = reference_opening_attribution(directional)
            f40 = row.get("f40_matching", [])
            bbo = row.get("bbo_matching", [])
            if len(f40) == 1 and len(bbo) == 2:
                matching[code] = dict(f40_episodes=f40[0]["episode_count"], f40_candidates=f40[0]["candidates"],
                    f40_positive_edges=f40[0]["retained_candidates"], f40_matches=f40[0]["matched_edge_count"],
                    bbo_edges=sum(item["matching_graph_edges"] for item in bbo),
                    bbo_matches=sum(item["matched_edges"] for item in bbo))

    # 三个辅助来源在面板对照时逐字段核对签收对象。
    evidence = scientific_audits(baseline, retained_exactness=None,
        proxy_maxima_reader=collect_maxima if include_old else None, include_auxiliary_audits=False,
        stock_evidence_only=True)
    return evidence, maxima, matching, perf_counter() - started


def read_signed_reference_index(receipt_path, baseline, reference_hash, codes, mirror):
    started = perf_counter()
    receipt = json.loads(receipt_path.read_bytes())
    if receipt["date"] != baseline["date"] or receipt["reference_sha256"] != reference_hash:
        raise ValueError("stock index receipt belongs to another accepted reference")
    source = Path(receipt["path"])
    account = mirror.publisher
    size = receipt["bytes"]
    digest = receipt["sha256"]
    if (account is None or not source.is_absolute() or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)):
        raise ValueError("stock index requires an immutable object with its SHA-256")
    account.target(source)
    if type(size) is not int or not 0 < size <= 16 * 1024**2:
        raise ValueError("stock index compressed byte count is outside its limit")
    compressed = mirror.hot_root / "reference-stock-index.json.gz"
    if account.stage_verified(source, compressed, expected_sha256=digest, maximum_bytes=size) != size:
        raise ValueError("stock index bytes differ from its receipt")
    limit = 32 * 1024**2
    with gzip.open(compressed, "rb") as stream:
        payload = stream.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("stock index exceeds its uncompressed byte limit")
    index = json.loads(payload)
    if (index["schema"] != "szse344-reference-stock-index-experiment-v1"
            or index["date"] != baseline["date"] or index["reference_sha256"] != reference_hash
            or index["merged_receipt_sha256"] != baseline["merged_receipt_sha256"]
            or index["stock_keys_sha256"] != content_hash(codes)):
        raise ValueError("stock index identity differs from the accepted panel or stock pool")
    evidence = index["evidence"]
    input_keys = {row["code"] for row in evidence["exactness"]}
    maxima = {code: {(family, side): values for family, side, values in rows}
              for code, rows in index["maxima"].items()}
    matching = index["matches"]
    f40 = [row["stable"]["entries"]["f40_matching_edges"] for row in evidence["calibration"]["manifests"]]
    if (not input_keys or len(input_keys) != len(evidence["exactness"])
            or input_keys != maxima.keys() or input_keys != matching.keys()
            or not input_keys <= set(codes) or len(f40) != 1 or f40[0].keys() != set(codes)):
        raise ValueError("stock index coverage differs from the accepted stock pool")
    identity = dict(path=str(source), sha256=digest, bytes=size, reference_sha256=reference_hash)
    return (evidence, maxima, matching, perf_counter() - started), identity


def reference_day(args, staging):
    if args.reference:
        item = json.loads(args.reference.read_bytes())
        sample = read_reference(item)
        if sample["date"] != args.date or not sample.get("business_correctness_passed"):
            raise ValueError("native comparison requires the accepted A sample for that day")
        return sample, item["sha256"]
    document = json.loads(args.reference_collection.read_bytes())
    if (document.get("exchange") != "XSHE" or document.get("content_sha256") !=
            content_hash({k: v for k, v in document.items() if k != "content_sha256"})):
        raise ValueError("native comparison requires the intact SZSE result collection")
    banks = [row for row in document["banks"] if args.date in row["dates"]]
    if len(banks) != 1:
        raise ValueError("native comparison date has no unique accepted bank")
    bank = banks[0]
    sample = accepted_sample(bank, day=args.date, exchange="XSHE", hot_root=staging)
    if (dict(exchange="XSHE", **sample["identity"]["scientific_identity"]) != document["scientific_identity"]
            or sample["columns"] != document["columns"]):
        raise ValueError("native comparison science identity differs from the collection")
    return sample, bank["acceptance"]["sha256"]


def stock_workspace_option(token):
    try:
        code, response, iceberg = token.split(":")
        mib = tuple(map(int, (response, iceberg)))
    except ValueError as error:
        raise argparse.ArgumentTypeError("workspace must be CODE:RESPONSE_MIB:F40_MIB") from error
    if len(code) != 6 or not code.isascii() or not code.isdigit() or not all(0 < value <= 65536 for value in mib):
        raise argparse.ArgumentTypeError("workspace requires a six-digit stock and positive MiB within 64 GiB")
    return code, tuple(value * 1024**2 for value in mib)


def main(argv=None, *, on_stocks_ready=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("build", "input-preflight", "resource-config", "runtime", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    reference_input = parser.add_mutually_exclusive_group(required=True)
    reference_input.add_argument("--reference", type=Path)
    reference_input.add_argument("--reference-collection", type=Path)
    parser.add_argument("--date", required=True)
    parser.add_argument("--driver", choices=("binding", "standalone", "native-stream"), required=True)
    parser.add_argument("--sample-codes", nargs="+")
    parser.add_argument("--include-old", action="store_true")
    parser.add_argument("--checkpoints", type=Path)
    parser.add_argument("--inject-stop-after", type=int, default=0)
    parser.add_argument("--native-workers", type=int)
    parser.add_argument("--arrow-pages", action="store_true")
    parser.add_argument("--prepared-mysql", type=Path, help="Use a verified Doris prepared-statement client")
    parser.add_argument("--prepared-mysql-sha256")
    parser.add_argument("--prepared-mysql-tables", nargs="+", choices=TABLES,
                        help="Select tables for the prepared transport, defaulting to all tables")
    parser.add_argument("--compact-stock-pages", action="store_true")
    parser.add_argument("--input-pack-workers", type=int, choices=(1, 2), default=1)
    parser.add_argument("--code-range-page-size", type=int, default=80)
    parser.add_argument("--page-density-history", type=Path)
    parser.add_argument("--overlap-reference-audits", action="store_true")
    parser.add_argument("--reference-stock-index", type=Path,
                        help="read a verified full-pool stock index bound to the accepted A reference")
    parser.add_argument("--parallel-iceberg", action="store_true")
    parser.add_argument("--response-budget-mib", type=int, default=2048)
    parser.add_argument("--iceberg-budget-mib", type=int, default=1024)
    parser.add_argument("--stock-workspace", action="append", type=stock_workspace_option, default=[])
    parser.add_argument("--verify-signed-inputs", action="store_true")
    parser.add_argument("--retry-signed-inputs", type=int, default=0)
    parser.add_argument("--retry-signed-input-rounds", type=int, choices=(1, 2), default=1)
    parser.add_argument("--signed-order-permutation", type=Path,
                        help="allow a verified order permutation during the final signed retry")
    parser.add_argument("--trace-input-codes", nargs="+", default=[])
    parser.add_argument("--publish-experiment", type=Path)
    args = parser.parse_args(argv)
    if args.compact_stock_pages and (args.driver != "native-stream" or not args.arrow_pages):
        parser.error("compact stock pages require the native stream with Arrow pages")
    if args.driver == "native-stream" and not args.include_old:
        parser.error("the standalone stock stream produces all four sources")
    if args.checkpoints and not args.include_old:
        parser.error("native checkpoints are bound to a full four-source run")
    if args.inject_stop_after and not (args.checkpoints and args.driver == "native-stream"
            and args.sample_codes and 0 < args.inject_stop_after < len(args.sample_codes)):
        parser.error("interrupt injection requires a proper synchronized subset of a checkpointed sample")
    if args.native_workers is not None and args.driver != "native-stream":
        parser.error("native worker count is used by the independent C++ stream")
    if args.arrow_pages and args.driver != "native-stream":
        parser.error("Arrow stock pages require the independent C++ stream")
    if args.input_pack_workers > 1 and (args.driver != "native-stream" or not args.arrow_pages):
        parser.error("parallel input packing requires the independent C++ stream with Arrow stock pages")
    if args.prepared_mysql is not None and args.driver != "native-stream":
        parser.error("prepared Doris transport requires the independent C++ stream")
    prepared_mysql = prepared_mysql_identity(args.prepared_mysql, expected_sha256=args.prepared_mysql_sha256)
    if args.prepared_mysql_tables and not prepared_mysql:
        parser.error("prepared Doris tables require the verified client")
    if prepared_mysql:
        prepared_mysql["tables"] = [table for table in TABLES
                                    if args.prepared_mysql_tables is None or table in args.prepared_mysql_tables]
    if args.code_range_page_size < 1:
        parser.error("the initial code range must contain at least one stock")
    if args.overlap_reference_audits and (args.driver != "native-stream" or not args.verify_signed_inputs):
        parser.error("reference overlap requires signed input comparison on the native stream")
    if args.reference_stock_index and (args.driver != "native-stream" or not args.verify_signed_inputs
            or not args.include_old or args.sample_codes or args.trace_input_codes):
        parser.error("the stock index requires a signed full-pool native stream with aggregate input signatures")
    overlap_reference_audits = args.overlap_reference_audits and args.reference_stock_index is None
    if args.parallel_iceberg and args.driver != "native-stream":
        parser.error("heavy stock phase overlap requires the independent C++ stream")
    if args.retry_signed_inputs < 0 or (args.retry_signed_inputs and
            (not args.verify_signed_inputs or args.driver != "native-stream" or args.checkpoints)):
        parser.error("a signed input retry budget requires a fresh signed native stream")
    if args.retry_signed_input_rounds > 1 and not args.retry_signed_inputs:
        parser.error("additional signed input rounds require a stock retry budget")
    if args.signed_order_permutation and (args.retry_signed_input_rounds != 2 or args.trace_input_codes):
        parser.error("order permutation requires two signed input rounds without raw tracing")
    if args.trace_input_codes and (not args.verify_signed_inputs or args.checkpoints):
        parser.error("raw multiset tracing requires signed input comparison on a fresh run")
    if args.publish_experiment and (not args.include_old or not args.verify_signed_inputs or args.sample_codes or args.checkpoints):
        parser.error("native publication requires a fresh full-pool comparison of all four sources")
    stock_workspaces = dict(args.stock_workspace)
    if args.stock_workspace and (not args.include_old or len(stock_workspaces) != len(args.stock_workspace)):
        parser.error("explicit stock workspaces require unique stocks and all four sources")
    workspace_identity = {code: list(budgets) for code, budgets in stock_workspaces.items()}
    if not 0 < args.response_budget_mib <= 65536 or not 0 < args.iceberg_budget_mib <= 65536:
        parser.error("native matching workspaces must fit the guard")
    if (args.response_budget_mib, args.iceberg_budget_mib) != (2048, 1024) and (
            not args.include_old or not args.sample_codes or len(args.sample_codes) != 1):
        parser.error("nondefault workspace diagnostics require one explicitly selected stock")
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
    root.mkdir(parents=True, exist_ok=False)
    baseline, reference_hash = reference_day(args, root / "history-stage")
    codes = tuple(sorted(load_formal_universe(cfg, [day]).code.astype(str).tolist()))
    if len(codes) != len(set(codes)) or content_hash(codes) != baseline["identity"]["stock_keys_sha256"][day]:
        raise ValueError("current day universe differs from the accepted A identity")
    if args.sample_codes:
        subset = set(args.sample_codes)
        if len(subset) != len(args.sample_codes) or not subset <= set(codes):
            raise ValueError("auxiliary sample code coverage differs from the accepted A universe")
        codes = tuple(code for code in codes if code in subset)
    if not set(args.trace_input_codes) <= set(codes):
        raise ValueError("input tracing requires registered stocks")
    if not stock_workspaces.keys() <= set(codes):
        raise ValueError("explicit workspaces require registered stocks")
    if any(registered_source_candidate(registry, day, code) for code in codes):
        raise ValueError("selected auxiliary day contains registered source-gap rows")
    specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    intervals = specs.consumer_required_time_intervals(["intraday_open5m_vwap0944_0945_v1"], build_labels=False)
    resources = json.loads(args.resource_config.read_bytes())
    settings = resource_settings(resources)
    worker_budget = 16 - settings.parser_threads_per_stream - int(overlap_reference_audits)
    worker_budget -= args.input_pack_workers - 1
    after_extraction = min(settings.streaming_compute_workers_after_extraction, 16 - int(overlap_reference_audits))
    settings = replace(settings, compute_workers=min(settings.compute_workers, worker_budget),
                       streaming_compute_workers_after_extraction=after_extraction,
                       streaming_next_day_after_extraction=False)
    if args.native_workers is not None:
        if not 0 < args.native_workers <= settings.compute_workers:
            parser.error("native workers must fit the shared gateway and worker budget")
        settings = replace(settings, compute_workers=args.native_workers,
                           streaming_compute_workers_after_extraction=args.native_workers)
    use_binding = args.driver == "binding"
    gate = load_frozen_gate_bundle(args.runtime, window_spec=specs.factor_windows["open5m_v1"]).gate if args.include_old else None
    structural = validate_structural_binding(runtime["structural_calibration"]) if args.include_old else None
    checkpoints = NativeCheckpoints.initialize(args.checkpoints, dict(date=day, driver=args.driver,
        runtime_sha256=sha256(args.runtime), library_sha256=manifest["library_sha256"],
        executable_sha256=manifest["executable_sha256"], scope_sha256=baseline["identity"]["scientific_identity"]["feature_manifest_sha256"],
        reference_sha256=reference_hash, stock_keys_sha256=content_hash(codes), input_preflight=sha256(args.input_preflight),
        resource_config=sha256(args.resource_config), response_budget_mib=args.response_budget_mib,
        iceberg_budget_mib=args.iceberg_budget_mib, stock_workspace=workspace_identity,
        **({"code_range_page_size": args.code_range_page_size} if args.code_range_page_size != 80 else {}),
        **({"arrow_pages": True} if args.arrow_pages else {}),
        **({"compact_stock_pages": True} if args.compact_stock_pages else {}),
        **({"prepared_mysql": prepared_mysql} if prepared_mysql else {}),
        **({"input_pack_workers": args.input_pack_workers} if args.input_pack_workers > 1 else {}),
        **({"parallel_iceberg": True} if args.parallel_iceberg else {}))) if args.checkpoints else None
    numeric_hash = binding(str(core)).numeric_hash if args.driver == "native-stream" else None
    consumer = AuxiliaryConsumer(str(core if use_binding else executable), use_binding,
        runtime if args.include_old else None, gate, structural, checkpoints,
        args.response_budget_mib * 1024**2, args.iceberg_budget_mib * 1024**2, frozenset(args.trace_input_codes),
        settings.streaming_memory_bytes_per_input_row, stock_workspaces, parallel_iceberg=args.parallel_iceberg)
    query = []
    mirror = collection_store(dict(root=baseline["output_root"], object_publication=baseline.get("object_publication")),
                              exchange="XSHE", hot_root=root / "reference")
    mirror.hot_root.mkdir(parents=True)
    started = perf_counter()
    active_started = business_clock()
    consumer = replace(consumer, clock_start=started)
    payloads = {}
    if checkpoints:
        for code in codes:
            state = checkpoints.load(code)
            if state is not None:
                encoded, metrics = state
                payloads[code] = dict(sources=decode_sources(encoded, day, code, old=True, numeric_hash=numeric_hash), **metrics)
    reused = len(payloads)
    missing = tuple(code for code in codes if code not in payloads)
    popen_factory_by_table = None
    if prepared_mysql and missing:
        factory = prepared_mysql_factory(prepared_mysql["path"], expected_sha256=prepared_mysql["sha256"])
        popen_factory_by_table = dict.fromkeys(prepared_mysql["tables"], factory)
    signed_reference = None
    reference_stock_index = None
    signed_reference_wait_seconds = None
    if args.reference_stock_index:
        signed_reference, reference_stock_index = read_signed_reference_index(
            args.reference_stock_index, baseline, reference_hash, codes, mirror)
    if missing:
        plan = QueryPlan.for_research(day, missing, tables=TABLES, columns_by_table=FORMAL_L2_COLUMNS_BY_TABLE,
            data_time_intervals_by_table=_dated_query_intervals(day, intervals),
            code_range_page_size=args.code_range_page_size, page_density_history_path=args.page_density_history,
            range_priority_codes=tuple(code for code in stock_workspaces if code in missing))
    if missing and args.driver == "native-stream":
        with ThreadPoolExecutor(max_workers=1) as reference_pool:
            reference_job = None
            if overlap_reference_audits:
                reference_job = reference_pool.submit(read_signed_reference, baseline, codes, args.include_old)
            payloads.update(native_stock_stream(consumer, plan, day, frozenset(missing), settings, query,
                                               stop_after=args.inject_stop_after, arrow_pages=args.arrow_pages,
                                               numeric_hash=numeric_hash, compact_pages=args.compact_stock_pages,
                                               popen_factory_by_table=popen_factory_by_table, pack_workers=args.input_pack_workers))
            if reference_job is not None:
                wait_started = perf_counter()
                signed_reference = reference_job.result()
                signed_reference_wait_seconds = perf_counter() - wait_started
    elif missing:
        scheduler = DailyScheduler(settings, telemetry_sink=lambda row: query.append(asdict(row)),
                                   stop_on_failed_streaming_date=True,
                                   streaming_memory_estimator=consumer.estimated_stock_bytes)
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
    input_retries = None
    if args.retry_signed_inputs:
        if signed_reference is None:
            signed_reference = read_signed_reference(baseline, codes, args.include_old)
        expected_inputs = {row["code"]: row["input_tables_sha256"] for row in signed_reference[0]["exactness"]}
        permutation = None
        if args.signed_order_permutation:
            permutation = read_order_permutation(args.signed_order_permutation,
                date=day, reference_sha256=reference_hash, codes=expected_inputs)
            if permutation["expected_input_sha256"] != expected_inputs[permutation["code"]]:
                raise ValueError("order permutation does not bind the accepted ordered input hash")
        original_inputs = {code: identities_sha256(payloads[code]["input_tables"])
                           for code in codes if code in expected_inputs}
        differing = [code for code, digest in original_inputs.items() if digest != expected_inputs[code]]
        input_retries = dict(budget=args.retry_signed_inputs, maximum_rounds=args.retry_signed_input_rounds,
                             first_pass_differences=differing, transport="text",
                             retried={}, query_count=0)
        if permutation:
            input_retries["signed_order_permutation"] = {key: permutation[key] for key in
                ("code", "certificate_sha256", "expected_input_sha256", "reference_sha256")}
        if 0 < len(differing) <= args.retry_signed_inputs:
            pending = differing
            for attempt in range(args.retry_signed_input_rounds):
                groups = [(code,) for code in pending] if attempt else [tuple(pending)]
                pending = []
                for requested in groups:
                    # Doris can return a different input order for singleton and range scans.
                    # Nearby stocks supply query context only. The signed stock keeps its original input gate.
                    extraction, priority = requested, requested
                    if attempt:
                        position = codes.index(requested[0])
                        extraction, priority = codes[max(0, position - 2):position + 3], ()
                    retry_plan = QueryPlan.for_research(day, extraction, tables=TABLES,
                        columns_by_table=FORMAL_L2_COLUMNS_BY_TABLE,
                        data_time_intervals_by_table=_dated_query_intervals(day, intervals), range_priority_codes=priority)
                    retry_queries = []
                    # The signed input uses the original text gateway's within-stock order.
                    retried = native_stock_stream(consumer, retry_plan, day, frozenset(requested), settings, retry_queries,
                        arrow_pages=args.arrow_pages, numeric_hash=numeric_hash, compact_pages=args.compact_stock_pages,
                        required_input_hashes=expected_inputs, context_codes=extraction if attempt else (),
                        order_permutation=permutation if attempt else None)
                    query.extend(retry_queries)
                    input_retries["query_count"] += sum(row["query_count"] for row in retry_queries)
                    for code, replay in retried.items():
                        digest = identities_sha256(replay["input_tables"])
                        matched = digest == expected_inputs[code]
                        record = input_retries["retried"].setdefault(code, dict(
                            expected=expected_inputs[code], first=original_inputs[code], attempts=[]))
                        record.update(replay=digest, matched=matched)
                        record["attempts"].append(dict(digest=digest,
                            native_compute_skipped=replay.get("native_compute_skipped", False),
                            query_context=list(extraction) if attempt else [code]))
                        if "input_order_recovery" in replay:
                            record["attempts"][-1]["input_order_recovery"] = replay["input_order_recovery"]
                        if matched:
                            payloads[code] = replay
                        else:
                            pending.append(code)
                if not pending:
                    break
                pending.sort()
    payloads = {code: payloads[code] for code in codes}
    stocks_ready = perf_counter()
    if on_stocks_ready is not None:
        on_stocks_ready()
    comparisons = {}
    panels = {}
    audits = {}
    source_columns = dict(SOURCES)
    if args.include_old:
        source_columns["old"] = tuple(row["original_column"] for row in mirror.manifest["features"] if row["source"] == "old")
    for source, columns in source_columns.items():
        results = [value["sources"][source] for value in payloads.values()]
        if any(set(row[0]) != {"date", "code", *columns} for row in results):
            raise ValueError(f"native stock panel schema differs for {source}")
        panels[source] = pd.DataFrame([row[0] for row in results], columns=["date", "code", *columns])
        audits[source] = pd.DataFrame([row[1] for row in results])
    if args.include_old:
        feature_records = mirror.manifest["features"]
        model_columns = [row["model_column"] for row in feature_records]
        pieces = [panels["old"][["date", "code"]]]
        for source, columns in source_columns.items():
            rename = {f["original_column"]: f["model_column"] for f in feature_records if f["source"] == source}
            pieces.append(panels[source][list(columns)].rename(columns=rename))
        merged = pd.concat(pieces, axis=1)[["date", "code", *model_columns]]
    ready = perf_counter()
    for source, columns in source_columns.items():
        panel, audit = panels[source], audits[source]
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
        rows, difference = compare_stored_panel(mirror, artifact, panel_path, codes, columns, detailed=args.include_old)
        comparisons[source] = dict(rows=rows, columns=len(columns), difference=difference,
            panel_sha256=sha256(panel_path), audit_sha256=sha256(audit_path), reference_sha256=artifact["sha256"])
        if args.verify_signed_inputs and source in SOURCES:
            audit_reference = next(item for item in receipt["artifacts"] if item["role"] == "audit")
            reference_audit = source_panel_frame(mirror, audit_reference)
            reference_audit = reference_audit.loc[reference_audit.code.isin(codes)].reset_index(drop=True)
            comparisons[source]["signed_audit"] = compare_auxiliary_audit(reference_audit, pd.read_parquet(audit_path), source)
            comparisons[source]["signed_audit"]["reference_sha256"] = audit_reference["sha256"]
    if args.include_old:
        f40_path = root / "old-f40-matching-digests.json"
        f40_digests = {code: payload["sources"]["f40_matching_audit"] for code, payload in payloads.items()}
        atomic_write_json(f40_path, f40_digests)
        maxima_path = root / "old-order-maxima.parquet"
        maxima = [dict(date=day, code=code, mechanism_group=group, side=side, **row)
            for code, payload in payloads.items() for (group, side), row in payload["sources"]["order_maxima"].items()]
        pd.DataFrame(maxima).to_parquet(maxima_path, index=False)
        by_stock = {code: {} for code in codes}
        for row in pd.read_parquet(maxima_path).to_dict("records"):
            by_stock[row["code"]][row["mechanism_group"], row["side"]] = {
                name: row[name] for name in OPENING_MAXIMUM_FIELDS}
        validate_source_keys(merged, day, codes, model_columns)
        merged_path = root / "model344.parquet"
        merged.to_parquet(merged_path, index=False)
        receipt = mirror.load(day, "model328")
        artifact = next(item for item in receipt["artifacts"] if item["role"] == "panel")
        rows, difference = compare_stored_panel(mirror, artifact, merged_path, codes, model_columns, detailed=True)
        comparisons["model344"] = dict(rows=rows, columns=len(model_columns),
            difference=difference, panel_sha256=sha256(merged_path),
            reference_sha256=artifact["sha256"])
    accepted = not any(row["difference"] or any(row.get("signed_audit", {}).get(key)
            for key in ("differing_columns", "missing_fields")) for row in comparisons.values())
    input_comparison = None
    maxima_comparison = None
    matching_comparison = None
    method_comparison = None
    f40_comparison = None
    signed_reference_seconds = None
    if args.verify_signed_inputs:
        if signed_reference is None:
            signed_reference = read_signed_reference(baseline, codes, args.include_old)
        a_evidence, a_maxima, a_matching, signed_reference_seconds = signed_reference
        a_inputs = {row["code"]: row["input_tables_sha256"] for row in a_evidence["exactness"]}
        if not a_inputs or len(a_inputs) != len(a_evidence["exactness"]):
            raise ValueError("signed A input evidence is empty or has repeated stock keys")
        covered = set(codes) & set(a_inputs)
        differences = [code for code in codes if code in covered
            and identities_sha256(payloads[code]["input_tables"]) != a_inputs[code]]
        uncovered = [code for code in codes if code not in covered and payloads[code]["raw_rows"]]
        input_comparison = dict(compared_stocks=len(covered), different_stocks=differences, uncovered_nonempty=uncovered,
            no_data_stocks=len(set(codes) - covered) - len(uncovered),
            reference_input_sha256=identities_sha256({code:a_inputs[code] for code in sorted(covered)}))
        if args.trace_input_codes:
            traced_references = {row["code"]: row for row in a_evidence["exactness"] if row["code"] in args.trace_input_codes}
            input_comparison["traced"] = {}
            for code, row in traced_references.items():
                ordered = row.get("input_tables")
                multiset = row.get("input_table_multisets")
                input_comparison["traced"][code] = dict(
                    ordered_differences=None if ordered is None else [
                        kind for kind in TABLES if ordered[kind] != payloads[code]["input_tables"][kind]],
                    multiset_differences=None if multiset is None else [
                        kind for kind in TABLES if multiset[kind] != payloads[code]["input_table_multisets"][kind]])
        accepted = accepted and not differences and not uncovered
        if args.include_old:
            maximum_differences = {code: delta for code in sorted(a_maxima)
                if (delta := compare_opening_attribution(by_stock[code], a_maxima[code]))}
            maxima_comparison = dict(compared_stocks=len(a_maxima), stocks_without_signed_arrays=len(covered - a_maxima.keys()),
                different_stocks=len(maximum_differences), discrepancies=dict(list(maximum_differences.items())[:8]),
                artifact_sha256=sha256(maxima_path))
            accepted = accepted and not maximum_differences
            matching_differences = {}
            for code, expected in sorted(a_matching.items()):
                actual = payloads[code]["sources"]["matching"]
                delta = {field: [value, actual[field]] for field, value in expected.items() if value != actual[field]}
                if delta:
                    matching_differences[code] = delta
            matching_comparison = dict(compared_stocks=len(a_matching),
                stocks_without_signed_counts=len(covered - a_matching.keys()),
                differing_stocks=len(matching_differences), discrepancies=dict(list(matching_differences.items())[:12]))
            accepted = accepted and not matching_differences
            manifests = a_evidence["calibration"]["manifests"]
            inventories = [row["stable"]["entries"]["f40_matching_edges"] for row in manifests
                if "f40_matching_edges" in row["stable"].get("entries", {})]
            if len(inventories) > 1:
                raise ValueError("signed reference repeats the F40 matching-edge inventory")
            reference_edges = inventories[0] if inventories else {}
            checked_codes = sorted(set(codes) & reference_edges.keys())
            edge_differences = {}
            for code in checked_codes:
                expected = {name: reference_edges[code][name] for name in ("row_count", "logical_fingerprint")}
                if expected != f40_digests[code]:
                    edge_differences[code] = dict(reference=expected, native=f40_digests[code])
            f40_comparison = dict(compared_stocks=len(checked_codes), differing_stocks=len(edge_differences),
                stocks_without_signed_edges=len(codes) - len(checked_codes),
                compared_edges=sum(reference_edges[code]["row_count"] for code in checked_codes),
                discrepancies=dict(list(edge_differences.items())[:12]), artifact_sha256=sha256(f40_path))
            accepted = accepted and not edge_differences
            daily_method_audit, method_comparison = compare_production_audit(mirror, day, payloads)
            atomic_write_json(root / "production-audit.json", daily_method_audit)
            accepted = accepted and not method_comparison["differing_stocks"]
    signed_stock_coverage = complete_signed_stock_audits(
        input_comparison, maxima_comparison, matching_comparison, f40_comparison, method_comparison)
    schema = "szse344-native-four-source-panel-probe-v1" if args.include_old else "szse344-native-auxiliary-day-v1"
    completed_stocks = sorted((payloads[code]["factor_packet_received_seconds"], code) for code in missing)
    final_two = [dict(code=code, factor_packet_received_seconds=seconds) for seconds, code in completed_stocks[-2:]]
    evidence = dict(schema_version=schema,
        date=day, driver=args.driver, accepted=accepted, coverage="sample" if args.sample_codes else "full_pool",
        scientific_audits_checked=signed_stock_coverage,
        signed_input_comparison=input_comparison,
        signed_input_retries=input_retries,
        order_maxima_comparison=maxima_comparison,
        matching_counts_comparison=matching_comparison,
        f40_edge_comparison=f40_comparison,
        production_method_comparison=method_comparison,
        stock_checkpoints=dict(reused=reused, newly_scored=len(missing), identity=checkpoints.identity if checkpoints else None),
        sources=comparisons, revision=manifest["revision"], library_sha256=manifest["library_sha256"],
        reference_receipt_sha256=reference_hash, input_preflight_sha256=sha256(args.input_preflight),
        native_workers=settings.compute_workers, response_budget_mib=args.response_budget_mib, iceberg_budget_mib=args.iceberg_budget_mib,
        native_workers_after_extraction=settings.streaming_compute_workers_after_extraction,
        stock_workspace=workspace_identity,
        runtime_sha256=sha256(args.runtime), universe_sha256=content_hash(codes), queries=query,
        code_range_page_size=args.code_range_page_size,
        page_density_history=str(args.page_density_history) if args.page_density_history else None,
        stock_metrics={code: {**{key: value for key, value in row.items() if key != "sources"},
            **({"matching": row["sources"]["matching"]} if args.include_old else {})}
            for code, row in payloads.items()},
        last_stock_ready_seconds=stocks_ready-started, panel_ready_seconds=ready-started,
        last_stock_packets=final_two,
        final_stock_gap_seconds=(completed_stocks[-1][0] - completed_stocks[-2][0]) if len(completed_stocks) > 1 else None,
        comparison_complete_seconds=perf_counter()-started,
        signed_reference_seconds=signed_reference_seconds,
        signed_reference_wait_seconds=signed_reference_wait_seconds,
        overlap_reference_audits=overlap_reference_audits,
        parallel_iceberg=args.parallel_iceberg,
        arrow_pages=args.arrow_pages, compact_stock_pages=args.compact_stock_pages,
        input_pack_workers=args.input_pack_workers, raw_tables_persisted=False)
    if reference_stock_index:
        evidence["reference_stock_index"] = reference_stock_index
    if prepared_mysql:
        evidence["prepared_mysql"] = prepared_mysql
    atomic_write_json(root / "comparison.json", evidence)
    if args.publish_experiment:
        if not accepted or not signed_stock_coverage:
            raise ValueError("experiment publication requires passing comparisons and signed input, "
                             "maxima, matching count and F40 edge coverage")
        from _szse344_cpp_publication import publish_experiment_panels
        def validate_readback(expected, actual):
            if exact_panel_difference(expected, actual, model_columns):
                raise ValueError("the original result reader returned different native experiment values")
        execution = {key: evidence[key] for key in ("date", "driver", "revision", "library_sha256", "arrow_pages", "compact_stock_pages",
            "overlap_reference_audits", "parallel_iceberg",
            "runtime_sha256", "input_preflight_sha256", "universe_sha256", "panel_ready_seconds",
            "native_workers", "native_workers_after_extraction", "code_range_page_size", "page_density_history")}
        execution["retry_signed_inputs"] = args.retry_signed_inputs
        execution["input_pack_workers"] = args.input_pack_workers
        execution["retry_signed_input_rounds"] = args.retry_signed_input_rounds
        if input_retries:
            execution["signed_input_retry_transport"] = input_retries["transport"]
        if input_retries and "signed_order_permutation" in input_retries:
            execution["signed_order_permutation"] = input_retries["signed_order_permutation"]
        execution["executable_sha256"] = manifest["executable_sha256"]
        if reference_stock_index:
            execution["reference_stock_index"] = reference_stock_index
        if prepared_mysql:
            execution["prepared_mysql"] = prepared_mysql
        published = publish_experiment_panels(args.publish_experiment, root / "publish-stage",
            day=day, manifest=mirror.manifest, scientific_identity=baseline["identity"]["scientific_identity"],
            execution=execution, panels=panels, audits=audits, merged=merged, order_maxima_path=maxima_path,
            f40_audit_path=f40_path, production_audit=daily_method_audit, evidence=evidence, resources=resources,
            validate_readback=validate_readback, started=active_started)
        atomic_write_json(root / "publication.json", published)
    print(json.dumps(dict(date=day, accepted=accepted, rows=len(codes), comparison=str(root / "comparison.json"),
        source_differences={name: row["difference"] for name, row in comparisons.items() if row["difference"]})))
    return 0 if accepted else 1


def run_days(commands, *, overlap_after_stocks=False):
    if not overlap_after_stocks:
        return [main(command) for command in commands]

    def execute(command, ready):
        try:
            return main(command, on_stocks_ready=lambda: ready.set_result(None))
        except BaseException as error:
            if not ready.done():
                ready.set_exception(error)
            raise
        finally:
            if not ready.done():
                ready.set_result(None)

    results = []
    previous = None
    with ThreadPoolExecutor(max_workers=2) as pool:
        for command in commands:
            if previous is not None:
                previous_ready.result()
            ready = Future()
            current = pool.submit(execute, command, ready)
            if previous is not None:
                results.append(previous.result())
            previous, previous_ready = current, ready
        if previous is not None:
            results.append(previous.result())
    return results


if __name__ == "__main__":
    raise SystemExit(main())
