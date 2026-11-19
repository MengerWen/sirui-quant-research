"""Validate SZSE raw page decoding and canonical event order without writing raw L2."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import time

import _bootstrap
import pandas as pd
import pyarrow as pa

from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_exactness import frame_exactness_identity
from algobench.formal_pair_native import FROZEN_FLAGS
from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE, _dated_query_intervals
from algobench.ml.artifacts import atomic_write_json
from benchmark_production_pair_stock import read_matching_stock_input
from probe_szse344_cpp_score import dependencies, revision, sha256
from snapshot.events import EVENT_COLUMNS, build_event_stream
from snapshot.page_processing import arrow_column_types
from snapshot.query_plan import QueryPlan

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "因子/algobench/experiments/szse344_cpp/page_cli.cpp"
EXE = "szse344_page_probe"
TABLES = ("order", "trade", "cancel")
MAX_BYTES = 256 * 1024**2
EVENT_SCHEMA = pa.schema([
    (name, pa.timestamp("ns") if name == "ts"
     else pa.string() if name in ("evtype", "code", "side", "ord_type") else pa.int64())
    for name in EVENT_COLUMNS
])


def build(output, compiler):
    output.mkdir(parents=True, exist_ok=False)
    directory = Path(pa.get_library_dirs()[0]).resolve()
    libraries = sorted(directory.glob("libarrow.so.*"))
    if len(libraries) != 1:
        raise ValueError("the installed Arrow development files must include one versioned libarrow")
    library = libraries[0]
    exe = output / EXE
    argv = [compiler, *(flag for flag in FROZEN_FLAGS if flag != "-shared"), str(SOURCE),
            "-isystem", pa.get_include(), str(library), f"-Wl,-rpath,{directory}", "-o", str(exe)]
    started = time.perf_counter()
    subprocess.run(argv, check=True)
    atomic_write_json(output / "BUILD.json", dict(
        command=argv, compile_wall_seconds=time.perf_counter()-started,
        revision=revision(), source_sha256=sha256(SOURCE), executable_sha256=sha256(exe),
        compiler=subprocess.check_output([compiler, "--version"], text=True).splitlines()[0],
        arrow=dict(version=pa.__version__, path=str(library), sha256=sha256(library)),
        dependencies=dependencies(exe),
    ))


def typed_raw_table(frame, label):
    schema = pa.schema(arrow_column_types(FORMAL_L2_COLUMNS_BY_TABLE[label]).items())
    return pa.Table.from_pandas(frame, schema=schema, preserve_index=False, nthreads=1)


def envelope(data, day, code, page_rows):
    header = struct.pack("<8s6sq", b"SZPAGES1", code.encode("ascii"), pd.Timestamp(day).value)
    pieces = [header]
    payload_bytes = 0
    pages = {}
    identities = {}
    for kind in TABLES:
        frame = data[kind]
        table = typed_raw_table(frame, kind)
        batches = table.to_batches(max_chunksize=page_rows)
        sink = pa.BufferOutputStream()
        with pa.ipc.new_stream(sink, table.schema) as writer:
            for batch in batches:
                writer.write_batch(batch)
        stream = sink.getvalue()
        payload_bytes += stream.size
        if payload_bytes > MAX_BYTES:
            raise MemoryError("raw page probe exceeds the 256 MiB serialized limit")
        pieces.extend((struct.pack("<q", stream.size), stream))
        pages[kind] = len(batches)
        identities[kind] = frame_exactness_identity(frame)
    payload = b"".join(pieces)
    return payload, pages, identities


def check_frames(expected, actual):
    if not expected.schema.equals(actual.schema) or expected.num_rows != actual.num_rows:
        raise ValueError("native output schema or row count differs")
    for name in expected.column_names:
        left, right = expected[name].combine_chunks(), actual[name].combine_chunks()
        if not left.equals(right):
            first = next(index for index, (lhs, rhs) in enumerate(zip(left, right, strict=True))
                         if not lhs.equals(rhs))
            raise ValueError(f"first different canonical field: row {first}, field {name}")


def compare(exe, day, code, tables, page_rows):
    started = time.perf_counter()
    expected = pa.Table.from_pandas(
        build_event_stream(*(tables[name] for name in TABLES)), schema=EVENT_SCHEMA,
        preserve_index=False, nthreads=1,
    )
    reference_seconds = time.perf_counter()-started

    started = time.perf_counter()
    data, pages, identities = envelope(tables, day, code, page_rows)
    encode_seconds = time.perf_counter()-started

    started = time.perf_counter()
    process = subprocess.run([str(exe)], input=data, check=True, stdout=subprocess.PIPE, timeout=60)
    process_seconds = time.perf_counter()-started
    with pa.ipc.open_stream(process.stdout) as readback:
        actual = readback.read_all()
    check_frames(expected, actual)
    return dict(rows=actual.num_rows, pages=pages, ordered_schema_exact=True, input_tables=identities,
                payload_bytes=len(data), payload_sha256=hashlib.sha256(data).hexdigest(),
                output_sha256=hashlib.sha256(process.stdout).hexdigest(),
                reference_wall_seconds=reference_seconds, python_page_packing_seconds=encode_seconds,
                standalone_wall_seconds=process_seconds, raw_tables_persisted=False)


def synthetic(day, code):
    a = 2**53 + 17
    first = pd.Timestamp(day + " 09:30:00")
    last = pd.Timestamp(day + " 09:35:00")
    order = pd.DataFrame(
        [(a+1, 3, code, 100, 2.00105, first, "B", a+2, "L"),
         (a, 2, code, 10, 2.00115, first, None, a, None),
         (a, 2, code, 10, 2.00115, first, None, a, None),
         (a, 3, code, 100, 2.00105, last, "S", a+1, "L")],
        columns=FORMAL_L2_COLUMNS_BY_TABLE["order"],
    )
    trade = pd.DataFrame([(a, 2, code, 5, 2.00105, first, "S", a, a+1)],
                         columns=FORMAL_L2_COLUMNS_BY_TABLE["trade"])
    cancel = pd.DataFrame([(a, 2, code, 5, first, "B", a)],
                          columns=FORMAL_L2_COLUMNS_BY_TABLE["cancel"])
    return dict(order=order, trade=trade, cancel=cancel)


def stock_day(day, code):
    from algobench.formal_factor_resources import observe_scope_resources
    resources = observe_scope_resources()
    if resources["cpu_cores"] != 16 or resources["memory_max_bytes"] != 100*1024**3:
        raise ValueError("real page reads require the account's 16-core/100 GiB guard")
    specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
    )
    intervals = specs.consumer_required_time_intervals(["intraday_open5m_vwap0944_0945_v1"], build_labels=False)
    plan = QueryPlan.for_research(day, [code], tables=TABLES, columns_by_table=FORMAL_L2_COLUMNS_BY_TABLE,
                                data_time_intervals_by_table=_dated_query_intervals(day, intervals))
    queries = []
    frames = read_matching_stock_input(plan, code=code, telemetry_sink=lambda row: queries.append(asdict(row)))
    return {name: getattr(frames, name) for name in TABLES}, queries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    compiler = modes.add_parser("build")
    compiler.add_argument("--build", type=Path, required=True)
    compiler.add_argument("--compiler", default="g++")
    run = modes.add_parser("compare")
    run.add_argument("--build", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--date")
    run.add_argument("--code")
    args = parser.parse_args()
    args.build = args.build.resolve()
    if args.action == "build":
        build(args.build, args.compiler)
        return 0
    if args.output.exists():
        raise FileExistsError("probe receipt already exists")
    manifest_path = args.build / "BUILD.json"
    manifest = json.loads(manifest_path.read_bytes())
    exe = args.build / EXE
    if (manifest["revision"] != revision() or manifest["executable_sha256"] != sha256(exe)
            or manifest["arrow"]["sha256"] != sha256(manifest["arrow"]["path"])):
        raise ValueError("page decoder build inputs or executable changed")
    if bool(args.date) != bool(args.code):
        parser.error("--date and --code are required together")
    if args.date:
        day, code = args.date, args.code
        data, queries = stock_day(day, code)
        cases = {"raw_page_batches": compare(exe, day, code, data, 65536)}
    else:
        day, code = "2026-03-19", "000001"
        data = synthetic(day, code)
        queries = []
        cases = {"one_row_pages": compare(exe, day, code, data, 1),
                 "batched_pages": compare(exe, day, code, data, 8192),
                 "empty": compare(exe, day, code, {k: v.iloc[:0] for k, v in data.items()}, 1)}
        assert cases["one_row_pages"]["output_sha256"] == cases["batched_pages"]["output_sha256"]
        payload, _, _ = envelope(data, day, code, 1)
        failure_cases = (payload[:-1], b"badmagic" + payload[8:], payload + b"\0")
        for bad in failure_cases:
            rejected = subprocess.run([str(exe)], input=bad, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, timeout=10)
            if rejected.returncode == 0 or rejected.stdout:
                raise ValueError("native raw page decoder accepted a damaged stream")
    atomic_write_json(args.output, dict(
        schema_version="szse344-standalone-page-probe-v1", date=day, code=code,
        real_stock=args.date is not None, cases=cases, queries=queries,
        build_sha256=sha256(manifest_path), cpplib_dependencies=dependencies(exe),
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
