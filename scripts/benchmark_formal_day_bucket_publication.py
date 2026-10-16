"""用已验收订单派生表重建有界日桶发布诊断；不计作完整日成绩。"""
from __future__ import annotations

import argparse
from dataclasses import replace
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import ExitStack
from multiprocessing import get_context
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
import pyarrow.parquet as pq
from algobench.arrow_stocks import stock_tables
from algobench.formal_artifact_commit import resolve_artifact_components
from algobench.formal_day_buckets import DAY_BUCKET_SCHEMA_VERSION, DayBucketPipeline, merge_day_fragments, restore_day_bucket_entry
from algobench.formal_derived_fragments import (
    DerivedFragment, RAW_BANK_AUDIT_SCHEMAS, read_derived_fragment, write_derived_fragment)
from algobench.formal_exactness import identities_sha256, table_exactness_identities
from algobench.ml.artifacts import atomic_write_json
from algobench.prescreen_runtime import ObjectPublication

LIMIT = 8 * 1024**3


def fresh_root(path):
    path = path.resolve()
    if path.exists() or Path("/tmp") not in path.parents:
        raise ValueError("诊断目录必须是新的 /tmp 子目录")
    path.mkdir(parents=True)
    return path


def same_values(left, right):
    import pyarrow as pa
    if not left.schema.equals(right.schema, check_metadata=False) or len(left) != len(right):
        return False
    changed = [field.name for field in left.schema if pa.types.is_floating(field.type)
        or not left[field.name].equals(right[field.name])]
    if not changed:
        return True
    if any(not left[name].is_null().equals(right[name].is_null()) for name in changed):
        return False
    # Arrow equals 将同位置 NaN 判为不同；沿用科学合同的完整数值与空值身份。
    def identity(table):
        return table_exactness_identities(table.select(changed), {"all": tuple(changed)},
            arrow_int64_lists=True, arrow_strings=True)[1]
    return identity(left) == identity(right)


def prepare_component(job):
    root, publisher, kind, name, target, expected, expected_rows, entries, day = job
    local = root / (name + ".parquet")
    publisher.stage_verified(target, local, expected_sha256=expected, maximum_bytes=512*1024**2)
    table = pq.ParquetFile(local).read(use_threads=False)
    if len(table) != expected_rows:
        raise ValueError("来源组件行数不符")
    fragments, seen = [], set()
    def write(code, stock):
        if code in seen or code not in entries or len(stock) != entries[code]["row_count"]:
            raise ValueError("来源股票覆盖或行数不符")
        seen.add(code)
        entry = entries[code]
        fragment = write_derived_fragment(root / "fragments", run_id="fixture", kind=kind,
            date=day, code=code, table=stock, schema_version=entry["schema_version"],
            logical_fingerprint=entry["logical_fingerprint"], metadata=entry["metadata"])
        if not same_values(read_derived_fragment(fragment.path), stock):
            raise ValueError("重建片段未保留来源完整值")
        fragments.append(fragment.as_payload())
    for code, stock in stock_tables(table):
        write(code, stock.cast(RAW_BANK_AUDIT_SCHEMAS[kind]))
    import pyarrow as pa
    for code, entry in entries.items():
        if code not in seen:
            if entry["row_count"]:
                raise ValueError("来源清单存在未交付的非空股票")
            write(code, pa.Table.from_pylist([], schema=RAW_BANK_AUDIT_SCHEMAS[kind]))
    local.unlink()
    return name, fragments, sum(Path(row["path"]).stat().st_size for row in fragments)


def prepare(args):
    root = fresh_root(args.fixture)
    publisher = ObjectPublication(args.object_publication_mount, args.object_publication_prefix)
    manifest, digest = publisher.read_json(args.source_manifest, with_sha256=True)
    if digest != args.source_sha256 or manifest.get("artifact_schema_version") != DAY_BUCKET_SCHEMA_VERSION:
        raise ValueError("来源清单身份不符")
    metadata = manifest["metadata"]
    if metadata.get("contains_raw_l2_rows") is not False or set(metadata["kinds"]) != set(RAW_BANK_AUDIT_SCHEMAS):
        raise ValueError("诊断仅消费四类已派生订单证据")
    components = resolve_artifact_components(args.source_manifest.parent,
        expected_artifact_schema=DAY_BUCKET_SCHEMA_VERSION, object_publication=publisher, manifest_snapshot=manifest)
    fragments, identities, total, jobs = [], {}, 0, []
    source_rows = {row["name"]: row for row in manifest["components"]}
    for name, target in components.items():
        kind = name.split("__", 1)[0]
        if kind not in RAW_BANK_AUDIT_SCHEMAS:
            raise ValueError("来源包含非订单组件")
        expected = metadata["component_file_sha256"][name]
        bucket = int(name.split("__", 1)[1])
        entries = {code: restore_day_bucket_entry(metadata, row)
            for code, row in metadata["entries"][kind].items() if row["bucket"] == bucket}
        jobs.append((root, publisher, kind, name, target, expected, source_rows[name]["row_count"],
            entries, metadata["date"]))
        identities[name] = expected
    from algobench.formal_factor_resources import HotStagingMonitor
    monitor = HotStagingMonitor(root, LIMIT).start()
    try:
        with ProcessPoolExecutor(max_workers=16,
                mp_context=get_context("forkserver" if sys.platform == "linux" else "spawn")) as pool:
            for name, rows, size in pool.map(prepare_component, jobs):
                fragments.extend(rows)
                total += size
                print(json.dumps(dict(component=name, fragments=len(fragments), fragment_bytes=total)), flush=True)
    finally:
        history = monitor.close()
    if publisher.readback_sha256(args.source_manifest) != digest:
        raise ValueError("重建期间来源清单改变")
    atomic_write_json(root / "fixture.json", dict(schema_version="formal-publication-fixture-v1",
        diagnostic_only=True, source_manifest=str(args.source_manifest), source_sha256=digest,
        source_component_sha256=identities, source_component_identities_sha256=identities_sha256(identities),
        date=metadata["date"], window_token=metadata["factor_window_token"], fragments=fragments, bytes=total,
        resource_history=history))


def run(args):
    source_root, target_root = args.fixture.resolve(), args.output_root.resolve()
    if source_root in target_root.parents or target_root in source_root.parents:
        raise ValueError("诊断输入和输出必须分离")
    root = fresh_root(args.output_root)
    fixture = json.loads((args.fixture / "fixture.json").read_bytes())
    if fixture.get("diagnostic_only") is not True or fixture.get("schema_version") != "formal-publication-fixture-v1":
        raise ValueError("必须使用有来源 SHA 的派生诊断片段")
    scratch = root / "scratch"
    fragments = []
    for item in fixture["fragments"]:
        original = DerivedFragment.from_payload(item)
        source = Path(original.path).resolve()
        if args.fixture.resolve() not in source.parents:
            raise ValueError("片段越出诊断来源目录")
        target = scratch / "fixture" / source.relative_to(args.fixture.resolve() / "fragments/fixture")
        target.parent.mkdir(parents=True, exist_ok=True)
        os.link(source, target)
        fragments.append(replace(original, path=str(target)))
    from algobench.formal_factor_resources import observe_scope_resources
    scope = Path(observe_scope_resources()["scope"])
    # forkserver 工作进程是孙进程，资源必须取整个 guard scope。
    def cpu_stat():
        return {k: int(v)/1e6 for k,v in (row.split() for row in (scope / "cpu.stat").read_text().splitlines())
            if k in ("usage_usec", "user_usec", "system_usec")}
    before = cpu_stat()
    started = perf_counter()
    target_bytes = getattr(args, "streaming_target_bytes", 0)
    with ExitStack() as stack:
        pipeline = None
        if target_bytes:
            pool = stack.enter_context(ProcessPoolExecutor(max_workers=args.workers,
                mp_context=get_context("forkserver" if sys.platform == "linux" else "spawn"))
                if args.executor == "process" else ThreadPoolExecutor(max_workers=args.workers))
            pipeline = DayBucketPipeline(output_root=root / "published", scratch_root=scratch,
                date=fixture["date"], window_token=fixture["window_token"], bucket_count=args.bucket_count,
                target_bytes=target_bytes, scratch_hard_limit_bytes=LIMIT)
            stocks = {}
            for fragment in fragments:
                stocks.setdefault(fragment.code, []).append(fragment)
            for code, values in sorted(stocks.items()):
                pipeline.observe(values, pool, extraction_finished=True)
        committed = merge_day_fragments(fragments, output_root=root / "published", scratch_root=scratch,
            date=fixture["date"], window_token=fixture["window_token"], bucket_count=args.bucket_count,
            publication_workers=args.workers, publication_executor=args.executor, scratch_hard_limit_bytes=LIMIT,
            publication_pipeline=pipeline)
    seconds = perf_counter()-started
    after = cpu_stat()
    cpu = after["usage_usec"] - before["usage_usec"]
    manifest = json.loads(committed.manifest_path.read_bytes())
    hashes = manifest["metadata"]["component_file_sha256"]
    output_bytes = sum(row["byte_size"] for row in manifest["components"])
    published = (root / "published").resolve()
    if published.parent != root:
        raise ValueError("诊断清理越出本次新建目录")
    shutil.rmtree(published)
    import pyarrow as pa
    result = dict(schema_version="formal-publication-diagnostic-v1", diagnostic_only=True,
        business_revision=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        allocation_environment={name: os.environ.get(name) for name in
            ("NUMPY_MADVISE_HUGEPAGE", "MIMALLOC_ALLOW_THP", "ARROW_DEFAULT_MEMORY_POOL")},
        arrow_memory_pool=pa.default_memory_pool().backend_name,
        source_sha256=fixture["source_sha256"], executor=args.executor, workers=args.workers,
        bucket_count=args.bucket_count, wall_seconds=seconds, cpu_seconds=cpu, average_effective_cores=cpu/seconds,
        streaming_target_bytes=target_bytes, occupied_buckets=manifest["metadata"].get("occupied_buckets"),
        cpu_user_seconds=after["user_usec"]-before["user_usec"],
        cpu_system_seconds=after["system_usec"]-before["system_usec"],
        rows=committed.row_count, rows_per_second=committed.row_count/seconds,
        input_fragment_bytes=fixture["bytes"], output_bytes=output_bytes,
        output_components_released=True,
        component_file_sha256=hashes, components_sha256=identities_sha256(hashes),
        publication_component_timings=manifest["metadata"]["publication_component_timings"])
    atomic_write_json(root / "result.json", result)
    print(json.dumps({k:v for k,v in result.items() if k not in ("publication_component_timings", "component_file_sha256")} ), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare_parser = commands.add_parser("prepare")
    prepare_parser.add_argument("--source-manifest", type=Path, required=True)
    prepare_parser.add_argument("--source-sha256", required=True)
    prepare_parser.add_argument("--object-publication-mount", default="/home/wangly/hdd-store")
    prepare_parser.add_argument("--object-publication-prefix", default="sirui-wangly/wangly")
    run_parser = commands.add_parser("run")
    run_parser.add_argument("--output-root", type=Path, required=True)
    run_parser.add_argument("--workers", type=int, choices=(4,8,16), required=True)
    run_parser.add_argument("--executor", choices=("thread", "process"), required=True)
    run_parser.add_argument("--bucket-count", type=int, default=8)
    run_parser.add_argument("--streaming-target-bytes", type=int, default=0)
    for command in (prepare_parser, run_parser):
        command.add_argument("--fixture", type=Path, required=True)
    args = parser.parse_args()
    return prepare(args) if args.command == "prepare" else run(args)


if __name__ == "__main__": main()
