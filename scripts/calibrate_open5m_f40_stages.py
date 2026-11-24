#!/usr/bin/env python3
"""从已核验紧凑事实按依赖顺序冻结F40参数。"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, wait, FIRST_COMPLETED
from dataclasses import asdict, replace
from functools import partial
import hashlib
import json
import math
import multiprocessing
import os
from pathlib import Path
import sys
import time
import tempfile
from contextlib import ExitStack, contextmanager

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "因子/algobench/src"))
from algobench.formal_f40_stages import STAGE_SCHEMA, collect_f40_stage, file_sha256, local_f40_sources, _archive_reader, ValidatedF40SourceCache
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from algobench.formal_calibration_quantiles import WeightedSupportRun, merge_equal_stock_days, equal_date_quantiles
from algobench.ml.artifacts import atomic_write_json as _atomic_write_json
from algobench.artifact_io import ObjectPublication, publish_file

F40_GRAPH_MEMORY_BYTES = 48 * 1024**3
F40_CANDIDATE_CACHE_BYTES = 512 * 1024**2


def atomic_write_json(path,payload,**kwargs):
    if kwargs or not str(path).startswith('/home/wenjie/hdd-store/'):
        return _atomic_write_json(path,payload,**kwargs)
    publication=ObjectPublication.for_path(path)
    with tempfile.TemporaryDirectory(prefix='sse-f40-control-',dir=os.environ.get('SIRUI_F40_TEMP_ROOT')) as local:
        return _atomic_write_json(path,payload,object_publication=publication,staging_root=local)


def _artifact_exists(path):
    from algobench.formal_large_artifact_retention import record, require_full
    migrated = record(path)
    if migrated is not None:
        if migrated['status'] in ('compressed', 'summarized'):
            return True
        require_full(path)
    if not str(path).startswith('/home/wenjie/hdd-store/'):
        return path.is_file()
    from cleanup_s3_retired_trials import client
    from cleanup_wangly_s3 import StorageError
    try:
        client('wenjie').head(Path(path).relative_to('/home/wenjie/hdd-store').as_posix())
    except StorageError as error:
        if error.status==404:
            return False
        raise
    return True


def _audit_matches(path, expected):
    from algobench.formal_large_artifact_retention import audit_matches
    migrated = audit_matches(path, expected)
    if migrated is False:
        raise ValueError('审计摘要与原阶段签收不符')
    return file_sha256(path) == expected if migrated is None else migrated


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


_WORKER_ASSIGNMENT_BUILD = None
_WORKER_GROUPED_COST = False
_WORKER_GROUPED_OBSERVATION = False
_WORKER_CERTIFIED_REVERSE = False


def _initialize_f40_worker(matching_lock, component_workers=1, matching_memory_bytes=F40_GRAPH_MEMORY_BYTES,
                           candidate_memory_bytes=F40_CANDIDATE_CACHE_BYTES,compute_ledger_path=None,
                           assignment_build=None, grouped_cost=False, grouped_observation=False, certified_reverse=False):
    # forkserver 可跨阶段存活；worker 必须使用当前阶段的锁路径。
    os.environ["SIRUI_F40_MATCH_LOCK"] = matching_lock
    os.environ["SIRUI_F40_COMPONENT_WORKERS"] = str(component_workers)
    os.environ["SIRUI_F40_MATCH_MEMORY_BYTES"] = str(matching_memory_bytes)
    os.environ["SIRUI_F40_CANDIDATE_MEMORY_BYTES"] = str(candidate_memory_bytes)
    if compute_ledger_path is None:
        os.environ.pop('SIRUI_F40_COMPUTE_LEDGER',None)
    else:
        os.environ['SIRUI_F40_COMPUTE_LEDGER']=compute_ledger_path
    global _WORKER_ASSIGNMENT_BUILD, _WORKER_GROUPED_COST, _WORKER_GROUPED_OBSERVATION, _WORKER_CERTIFIED_REVERSE
    _WORKER_ASSIGNMENT_BUILD = assignment_build
    _WORKER_GROUPED_COST = grouped_cost
    _WORKER_GROUPED_OBSERVATION = grouped_observation
    _WORKER_CERTIFIED_REVERSE = certified_reverse
    import pyarrow as pa
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)


def _f40_worker_ready():
    return os.getpid()


@contextmanager
def _matching_pool(workers, component_workers=1, *, process_context=None, startup_measurements=None,
                   resource_sample=None,borrow_sides=False,assignment_build=None,grouped_cost=False,
                   grouped_observation=False,certified_reverse=False):
    with tempfile.TemporaryDirectory(prefix="sirui-f40-memory-", dir=os.environ.get("SIRUI_F40_TEMP_ROOT")) as local:
        previous = os.environ.get("SIRUI_F40_MATCH_LOCK")
        os.environ["SIRUI_F40_MATCH_LOCK"] = str(Path(local) / "matching.lock")
        try:
            if borrow_sides and component_workers!=1:
                raise ValueError('side borrowing requires single-threaded component solvers')
            ledger=None
            if borrow_sides:
                from snapshot.resource_ledger import ResourceLedger
                ledger=ResourceLedger(str(Path(local)/'compute-ledger'),16,64*1024**3)
            initializer_args=(os.environ['SIRUI_F40_MATCH_LOCK'],component_workers,
                F40_GRAPH_MEMORY_BYTES,F40_CANDIDATE_CACHE_BYTES,ledger.path if ledger else None,
                assignment_build,grouped_cost,grouped_observation,certified_reverse)
            started=time.perf_counter()
            cpu=resource_sample()['cpu_seconds'] if resource_sample is not None else None
            options={} if process_context is None else {'mp_context':multiprocessing.get_context(process_context)}
            with ProcessPoolExecutor(max_workers=workers, initializer=_initialize_f40_worker,
                    initargs=initializer_args,**options) as pool:
                if process_context is not None:
                    ready=[pool.submit(_f40_worker_ready) for _ in range(workers)]
                    for future in ready:
                        future.result()
                if startup_measurements is not None:
                    startup_measurements.update(startup_wall_seconds=time.perf_counter()-started,
                        startup_cpu_seconds=resource_sample()['cpu_seconds']-cpu if cpu is not None else None)
                yield pool
            if ledger is not None and startup_measurements is not None:
                startup_measurements['compute_ledger']=ledger.snapshot()
                if startup_measurements['compute_ledger']['active_slots']:
                    raise ValueError('F40 workers left active CPU reservations after shutdown')
        finally:
            if previous is None:
                os.environ.pop("SIRUI_F40_MATCH_LOCK", None)
            else:
                os.environ["SIRUI_F40_MATCH_LOCK"] = previous


def _collect_f40_stage_with_resources(task):
    started = time.perf_counter()
    os.environ["SIRUI_F40_CURRENT_STOCK"] = f"{task[1]['date']}/{task[1]['code']}"
    ledger_path=os.environ.get('SIRUI_F40_COMPUTE_LEDGER')
    if ledger_path is None:
        return _stage_worker_resources(_collect_f40_with_assignment(task),started)
    from dataclasses import replace
    from snapshot.resource_ledger import ResourceLedger
    from algobench.formal_f40_execution import current_f40_execution,f40_execution
    ledger=ResourceLedger(ledger_path,16,64*1024**3)
    lease=None
    while lease is None:
        lease=ledger.acquire(1,label='f40-stock')
        if lease is None:time.sleep(.005)
    with lease,f40_execution(replace(current_f40_execution(),matching_compute_ledger=ledger,matching_max_side_workers=2)):
        result=_collect_f40_with_assignment(task)
    return _stage_worker_resources(result,started)


def _collect_f40_with_assignment(task):
    with ExitStack() as stack:
        if _WORKER_ASSIGNMENT_BUILD is not None:
            from algobench.formal_calibration_assignment_native import calibration_assignment_execution
            stack.enter_context(calibration_assignment_execution(_WORKER_ASSIGNMENT_BUILD))
        if _WORKER_GROUPED_COST or _WORKER_GROUPED_OBSERVATION or _WORKER_CERTIFIED_REVERSE:
            from algobench.formal_f40_execution import current_f40_execution, f40_execution
            stack.enter_context(f40_execution(replace(current_f40_execution(),
                grouped_cost=_WORKER_GROUPED_COST, grouped_observation=_WORKER_GROUPED_OBSERVATION,
                certified_reverse=_WORKER_CERTIFIED_REVERSE)))
        return collect_f40_stage(task)


def _prepare_f40_anchor_with_resources(task, *, use_dictionary=True):
    from algobench.formal_f40_stages import prepare_f40_source_and_anchor
    started = time.perf_counter()
    row, result = prepare_f40_source_and_anchor(task,use_dictionary=use_dictionary)
    return row, _stage_worker_resources(result, started)


def _stage_worker_resources(result, started):
    day, code, supports, telemetry = result
    peak = None
    if sys.platform == "linux":
        import resource
        peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024
    telemetry = {**telemetry, "worker_pid": os.getpid(),
        "worker_process_peak_rss_bytes": peak, "worker_wall_seconds": time.perf_counter() - started}
    return day, code, supports, telemetry


def _bounded_map(pool, tasks, worker=collect_f40_stage):
    pending = set()
    iterator = iter(tasks)
    for _ in range(32):
        try:
            pending.add(pool.submit(worker, next(iterator)))
        except StopIteration:
            break
    while pending:
        completed, pending = wait(pending, return_when=FIRST_COMPLETED)
        for future in completed:
            result = future.result()
            try:
                pending.add(pool.submit(worker, next(iterator)))
            except StopIteration:
                pass
            yield result


def _load_sources(root, dates, revision):
    manifests = {}
    for day in dates:
        day_root = root / "daily_supports" / f"date={day}"
        path = day_root / "f40_sources.json"
        publication=ObjectPublication.for_path(path)
        source = publication.read_json(path) if publication is not None else json.loads(path.read_text(encoding="utf-8"))
        receipt_path=day_root/'receipt.json'
        receipt = publication.read_json(receipt_path) if publication is not None else json.loads(receipt_path.read_text(encoding="utf-8"))
        if receipt.get("f40_sources_sha256") != file_sha256(path):
            raise ValueError(f"F40 source manifest is not bound to day receipt: {day}")
        if source["business_revision"] != receipt.get("business_revision", revision) or source["date"] != day or source["universe_hash"] != receipt["universe_hash"]:
            raise ValueError(f"F40 source date/revision/universe mismatch: {day}")
        codes = [row["code"] for row in source["sources"]]
        absent = source["no_evidence_codes"]
        gaps = source.get('data_source_gaps', [])
        if gaps:
            from algobench.formal_calibration_source_gaps import load_source_gap_registry, match_source_gap, IDENTITY_FIELDS
            reference = source['source_gap_registry']
            registry = load_source_gap_registry(reference['path'], reference['sha256'])
            if any(row.get('date') != day or match_source_gap(registry,
                    **{key: row.get(key) for key in IDENTITY_FIELDS}) != row for row in gaps):
                raise ValueError(f'F40 source gap is not registered: {day}')
        all_codes = codes + list(absent) + [row['code'] for row in gaps]
        if len(all_codes) != len(set(all_codes)) or len(all_codes) != source["expected_stock_days"]:
            raise ValueError(f"F40 source universe is incomplete: {day}")
        manifests[day] = (path, source)
    return manifests


def _reuse_sources(reuse_root=None, reuse_roots=()):
    return tuple(dict.fromkeys((*reuse_roots, *((reuse_root,) if reuse_root is not None else ()))))


def _prepared_day(root, day, source_path, source, parameters, pool, progress_path, reuse_root=None, reuse_roots=(), input_cache=None, defer_archive_validation=False, collect_anchor_out=None,use_dictionary=True):
    from algobench.formal_f40_stages import (prepare_f40_source, archive_f40_sources, PREPARED_SCHEMA,
                                             StreamingF40Archive, _archive_object_identity)
    identity = {"schema": PREPARED_SCHEMA, "facts": source["sources"], "episode_wall_seconds": parameters.f40_episode_wall_seconds,
        "episode_event_gap": parameters.f40_episode_event_gap, "universe_hash": source["universe_hash"]}
    if source.get("calibration_identity") is not None:
        identity["calibration_identity"] = source["calibration_identity"]
    if not use_dictionary:identity['use_dictionary']=False
    key = hashlib.sha256(_canonical(identity)).hexdigest()
    cache = root / "f40_episode_cache" / f"date={day}" / key
    manifest_path = cache / "manifest.json"
    current_manifest = _read_stage_record(manifest_path, optional=True)
    for prior_root in _reuse_sources(reuse_root, reuse_roots) if current_manifest is None else ():
        prior = prior_root / "f40_episode_cache" / f"date={day}" / key / "manifest.json"
        manifest = _read_stage_record(prior, optional=True)
        if manifest is not None:
            archive = prior.parent / manifest["archive"]["file"]
            if manifest.get("identity_sha256") != key or not _artifact_exists(archive) or (not defer_archive_validation and file_sha256(archive, release_cache=True) != manifest["archive"]["sha256"]):
                raise ValueError(f"immutable F40 episode cache failed validation: {day}")
            atomic_write_json(root / "f40_reuse" / f"episodes-{day}.json", {"manifest": str(prior), "manifest_sha256": file_sha256(prior), "archive_sha256": manifest["archive"]["sha256"]})
            return prior, manifest
    if current_manifest is not None:
        manifest = current_manifest
        archive = cache / manifest["archive"]["file"]
        if manifest.get("identity_sha256") == key and _artifact_exists(archive) and (defer_archive_validation or file_sha256(archive, release_cache=True) == manifest["archive"]["sha256"]):
            return manifest_path, manifest
    if ObjectPublication.for_path(cache/'episodes.tar') is None:
        cache.mkdir(parents=True, exist_ok=True)
    preparation_started = time.perf_counter()
    with local_f40_sources(source_path, source, cache=input_cache) as local, tempfile.TemporaryDirectory(
            prefix="sirui-f40-prepared-", dir=os.environ.get("SIRUI_F40_TEMP_ROOT")) as prepared_root:
        input_seconds = time.perf_counter() - preparation_started
        prepared = Path(prepared_root)/"prepared"
        prepared.mkdir()
        tasks = [(str(local / row["file"]), row, parameters, str(prepared / row["file"])) for row in source["sources"]]
        rows = []
        publication = ObjectPublication.for_path(cache / "episodes.tar")
        capture = (StreamingF40Archive(prepared, Path(prepared_root) / "episodes.tar",
                   publication=publication, target=cache / "episodes.tar", prepared_sources=True)
                   if publication is not None else None)
        workers_started = time.perf_counter()
        try:
            worker = prepare_f40_source if collect_anchor_out is None else _prepare_f40_anchor_with_resources
            if not use_dictionary:worker=partial(worker,use_dictionary=False)
            for result in _bounded_map(pool, tasks, worker):
                if collect_anchor_out is None:
                    row = result
                else:
                    row, anchor = result
                    collect_anchor_out[anchor[1]] = anchor
                rows.append(row)
                if capture is not None and capture._future.done():
                    capture._future.result()
                if len(rows) % 16 == 0:
                    atomic_write_json(progress_path, {"phase": "f40_prepare_episodes", "date": day, "completed_stocks": len(rows), "total_stocks": len(tasks), "updated_unix": time.time()})
            rows.sort(key=lambda row: row["code"])
            worker_seconds = time.perf_counter() - workers_started
            archive_started = time.perf_counter()
            if capture is None:
                archive = archive_f40_sources(prepared, cache / "episodes.tar", rows)
            else:
                archive = capture.finish(rows)
                archive_manifest = {'archive': archive, 'sources': rows}
                object_identity = (_archive_object_identity(manifest_path, archive_manifest)
                                   if input_cache is not None else None)
                if publication.readback_sha256(cache / "episodes.tar") != archive["sha256"]:
                    raise ValueError("persisted F40 prepared archive hash mismatch")
                if object_identity is not None and _archive_object_identity(manifest_path, archive_manifest) != object_identity:
                    raise ValueError('F40 prepared archive changed during complete readback')
                if object_identity is None or not input_cache.adopt_verified_members(prepared, archive_manifest, object_identity):
                    capture.cleanup_sources()
            archive_seconds = time.perf_counter() - archive_started
        finally:
            if capture is not None:
                capture.stop()
                capture._executor.shutdown(wait=True)
    manifest = {"identity_sha256": key, "sources": rows, "archive": archive,
        "source_business_revision": source["business_revision"], "universe_hash": source["universe_hash"],
        "preparation_wall_seconds": {"source_validation_and_extraction": input_seconds,
            "stock_episode_preparation": worker_seconds, "archive_publication_and_readback": archive_seconds,
            "streamed_archive": capture.telemetry if capture is not None else None}}
    _publish_stage_record(manifest_path, manifest)
    return manifest_path, manifest


def _publish_stage_record(path, record):
    publication = ObjectPublication.for_path(path)
    with tempfile.TemporaryDirectory(prefix="sirui-f40-record-", dir=os.environ.get("SIRUI_F40_TEMP_ROOT")) as local:
        return atomic_write_json(path, record, object_publication=publication, staging_root=local)


def _read_stage_record(path, *, optional=False):
    publication = ObjectPublication.for_path(path)
    if publication is not None:
        return publication.read_json(path, optional=optional)
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        if optional:
            return None
        raise


def _publish_stage_outputs(directory, combined, audits):
    """本地编码两项独立结果，完整持久回读后才返回可签收哈希。"""
    arrays = {name + suffix: getattr(run, field) for name, run in combined.items()
              for suffix, field in (("_values", "values"), ("_weights", "weights"))}
    publication = ObjectPublication.for_path(directory / "supports.npz")
    with tempfile.TemporaryDirectory(prefix="sirui-f40-publish-", dir=os.environ.get("SIRUI_F40_TEMP_ROOT")) as local:
        staging = Path(local)
        with (staging / "supports.npz").open("wb") as handle:
            np.savez(handle, **arrays)
        with (staging / "stock_audit.jsonl").open("w", encoding="utf-8") as handle:
            for code in sorted(audits):
                handle.write(json.dumps(audits[code], sort_keys=True) + "\n")

        def publish(name):
            if publication is None:
                pending = directory / (name + ".pending")
                publish_file(staging / name, pending)
                pending.replace(directory / name)
                return file_sha256(directory / name)
            return publish_file(staging / name, directory / name,
                                object_publication=publication, prepare_parent=False)

        with ThreadPoolExecutor(max_workers=2 if publication is not None else 1) as publishers:
            supports_sha, audit_sha = publishers.map(publish, ("supports.npz", "stock_audit.jsonl"))
    return supports_sha, audit_sha


def _collect_day_results(results, *, day, stage, total, progress_path):
    runs, audits, counts = {}, {}, {}
    for completed, (_, code, supports, telemetry) in enumerate(results, start=1):
        for name, support in supports.items():
            runs.setdefault(name, {})[code] = support
        for key in ("episodes", "candidates", "matches", "simple_path_edges", "nonzero_orders"):
            counts[key] = counts.get(key, 0) + int(telemetry.get(key, 0))
        audits[code] = {"date": day, "code": code, **telemetry}
        if completed % 16 == 0:
            atomic_write_json(progress_path, {"phase": "f40_staged_calibration", "stage": stage, "date": day,
                "completed_stocks": completed, "total_stocks": total, "updated_unix": time.time()})
    return runs, audits, counts


def _day_stage(*, root, day, source_path, source, stage, parameters, theta_length, pool, progress_path, reuse_root=None, reuse_roots=(), input_cache=None,prepared_use_dictionary=True):
    from algobench.formal_artifact_retirement import require_historical_artifact
    stage_root = root / "f40_stages" / stage / f"date={day}"
    if ObjectPublication.for_path(stage_root/'receipt.json') is None:
        stage_root.mkdir(parents=True, exist_ok=True)
    dependencies = stage_parameters(stage, parameters)
    facts = {key: source[key] for key in ("date", "universe_hash", "sources", "no_evidence_codes")}
    if source.get('data_source_gaps'):
        facts['data_source_gaps'] = source['data_source_gaps']
    if source.get("calibration_identity") is not None:
        facts["calibration_identity"] = source["calibration_identity"]
    identity = {"schema_version": STAGE_SCHEMA, "stage": stage, "facts_sha256": hashlib.sha256(_canonical(facts)).hexdigest(),
                "parameters": dependencies}
    identity_sha = hashlib.sha256(_canonical(identity)).hexdigest()
    receipt_path, support_path = stage_root / "receipt.json", stage_root / "supports.npz"
    for prior_root in _reuse_sources(reuse_root, reuse_roots) if not _artifact_exists(receipt_path) else ():
        prior = prior_root / "f40_stages" / stage / f"date={day}"
        prior_receipt, prior_support, prior_audit = prior / "receipt.json", prior / "supports.npz", prior / "stock_audit.jsonl"
        receipt = _read_stage_record(prior_receipt, optional=True)
        if receipt is not None:
            if receipt.get("identity_sha256") != identity_sha or receipt.get("support_sha256") != file_sha256(prior_support) or not _audit_matches(prior_audit, receipt.get("audit_sha256")):
                raise ValueError(f"immutable F40 stage failed validation: {stage}/{day}")
            atomic_write_json(root / "f40_reuse" / f"{stage}-{day}.json", {"receipt": str(prior_receipt), "receipt_sha256": file_sha256(prior_receipt),
                "support_sha256": receipt["support_sha256"], "audit_sha256": receipt["audit_sha256"]})
            with _archive_reader(prior_support) as handle, np.load(handle, allow_pickle=False) as arrays:
                return {name: WeightedSupportRun(arrays[name+"_values"], arrays[name+"_weights"], receipt["eligible"][name]) for name in receipt["eligible"]}, receipt
    current_receipt = _read_stage_record(receipt_path, optional=True)
    if current_receipt is not None and _artifact_exists(support_path) and _artifact_exists(stage_root / "stock_audit.jsonl"):
        receipt = current_receipt
        if receipt.get("identity_sha256") == identity_sha and receipt.get("support_sha256") == file_sha256(support_path) and _audit_matches(stage_root / "stock_audit.jsonl", receipt.get("audit_sha256")):
            with _archive_reader(support_path) as handle, np.load(handle, allow_pickle=False) as arrays:
                return {name: WeightedSupportRun(arrays[name+"_values"], arrays[name+"_weights"], receipt["eligible"][name]) for name in receipt["eligible"]}, receipt
    require_historical_artifact(Path(source_path).parent / "f40_sources.tar")
    if stage == "episode" and _artifact_exists(source_path.parent / "day_pack.arrow"):
        from build_open5m_selected_date_calibration_result import _selected_runs
        pack_path = source_path.parent / "day_pack.arrow"
        day_receipt = _read_stage_record(source_path.parent / 'receipt.json')
        if file_sha256(pack_path) != day_receipt["pack_sha256"]:
            raise ValueError("F40 raw-gap day pack hash mismatch")
        combined = {}
        started = time.perf_counter()
        for name, support in (("episode_wall_seconds", "f40.episode_gap_seconds"), ("episode_event_gate", "f40.episode_gap_events")):
            _, runs = _selected_runs(pack_path, support, kinds=("support",))
            if len(runs) == 1:
                combined[name] = runs[0][2]
        if len(combined) == 2:
            daily_audit = {"date": day, "source_day_pack_sha256": day_receipt["pack_sha256"],
                "raw_gap_stock_weighting": "preserved_from_day_collection", "completed_stocks": len(source["sources"])}
            support_sha, audit_sha = _publish_stage_outputs(stage_root, combined, {"daily": daily_audit})
            receipt = {**identity, "identity_sha256": identity_sha, "support_sha256": support_sha,
                "audit_sha256": audit_sha, "eligible": {name: run.eligible_observations for name, run in combined.items()},
                "completed_stocks": len(source["sources"]), "counts": {}, "source_day_pack_sha256": day_receipt["pack_sha256"],
                "wall_seconds": time.perf_counter() - started}
            _publish_stage_record(receipt_path, receipt)
            return combined, receipt
    business_stage = "match" if stage.startswith("match_") else stage
    preparation_started = time.perf_counter()
    anchors = {} if stage == 'anchor' else None
    input_path, inputs = (source_path, source) if stage == "episode" else _prepared_day(root, day, source_path, source, parameters, pool, progress_path, reuse_root=reuse_root, reuse_roots=reuse_roots, input_cache=input_cache, defer_archive_validation=True, collect_anchor_out=anchors,use_dictionary=prepared_use_dictionary)
    preparation_seconds = time.perf_counter() - preparation_started
    input_started = time.perf_counter()
    total = len(inputs["sources"])
    if anchors:
        input_seconds = 0.
        start = time.perf_counter()
        runs, audits, counts = _collect_day_results(anchors.values(), day=day, stage=stage, total=total, progress_path=progress_path)
    else:
        with local_f40_sources(input_path, inputs, cache=input_cache, verify_archive_on_hit=stage != "episode") as local_root:
            input_seconds = time.perf_counter() - input_started
            tasks = [(str(local_root / row["file"]), row, business_stage, asdict(parameters), theta_length) for row in inputs["sources"]]
            if stage in {"cost", "match_1"}:
                tasks.sort(key=lambda task: (-int(task[1].get("episodes", 0)) * int(task[1].get("orders", 0)), task[1]["code"]))
            start = time.perf_counter()
            runs, audits, counts = _collect_day_results(_bounded_map(pool, tasks, _collect_f40_stage_with_resources),
                day=day, stage=stage, total=total, progress_path=progress_path)
    reduction_started = time.perf_counter()
    combined = {name: merge_equal_stock_days([values[code] for code in sorted(values)]) for name, values in runs.items()}
    reduction_seconds = time.perf_counter() - reduction_started
    publication_started = time.perf_counter()
    support_sha, audit_sha = _publish_stage_outputs(stage_root, combined, audits)
    receipt = {**identity, "identity_sha256": identity_sha, "support_sha256": support_sha,
               "audit_sha256": audit_sha, "eligible": {name: run.eligible_observations for name, run in combined.items()},
                "counts": counts, "completed_stocks": total, "wall_seconds": time.perf_counter()-start,
                "phase_wall_seconds": {"prepared_manifest": preparation_seconds, "input_validation_and_extraction": input_seconds,
                    "stock_support_reduction": reduction_seconds, "support_publication": time.perf_counter()-publication_started}}
    _publish_stage_record(receipt_path, receipt)
    return combined, receipt


def stage_parameters(stage, parameters):
    names = []
    if stage != "episode":
        names += ["f40_episode_wall_seconds", "f40_episode_event_gap"]
    if stage in {"cost", "match_1"}:
        names += ["f40_search_wall_seconds", "f40_search_event_gap", "f40_price_upper_ticks",
                  "theta_wall_seconds", "theta_events", "theta_qty", "theta_price_ticks", "p"]
    if stage == "match_1":
        names += ["lambda40"]
    return {name: getattr(parameters, name) for name in names}


def _bounded_days(items, worker, concurrency):
    iterator = iter(items)
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        pending = {}
        def submit_next():
            try:
                day, inputs = next(iterator)
            except StopIteration:
                return
            pending[executor.submit(worker, day, inputs)] = day
        for _ in range(concurrency):
            submit_next()
        while pending:
            completed, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in completed:
                day = pending.pop(future)
                yield day, future.result()
                submit_next()


def stage_concurrency(stage, day_concurrency, overrides=None):
    requested = (overrides or {}).get(stage, 1 if stage == "anchor" else day_concurrency)
    if not isinstance(requested, int) or requested < 1 or requested > day_concurrency:
        raise ValueError("F40 stage date concurrency must fit its date budget")
    return requested


def stage_workers(stage, workers, date_concurrency=1):
    if not 1<=date_concurrency<=15:
        raise ValueError('F40 date concurrency must leave a compute slot')
    return min(workers,16-date_concurrency) if stage == 'anchor' else workers


def fixed_interval_stage_inputs(stages, dates):
    body = {k:v for k,v in stages.items() if k != "content_sha256"}
    dates = list(dates)
    upstream_dates = stages["dates"]
    if (stages.get("schema_version") != STAGE_SCHEMA
            or hashlib.sha256(_canonical(body)).hexdigest() != stages.get("content_sha256")
            or not 1 <= len(dates) <= 5 or dates[0] not in upstream_dates
            or [s["stage"] for s in stages["stages"]] != ["episode","anchor","cost","match_1"]):
        raise ValueError("invalid fixed F40 stage reference")
    first = upstream_dates.index(dates[0])
    if dates != upstream_dates[first:first + len(dates)]:
        raise ValueError("fixed F40 stages require consecutive reference dates")
    result = {}
    for row in stages["stages"]:
        if not set(dates).issubset(row["daily_receipt_hashes"]) or not (0 < row["theta40_L_input"] < math.inf):
            raise ValueError("fixed F40 stage lacks interval receipts or length scale")
        result[row["stage"]] = (StructuralCalibrationParameters(**row["input_parameters"]), row["theta40_L_input"])
    return result


def _calibrate_f40_stages(*, output_root: Path, dates, revision: str, dates_sha256: str, workers: int = 2, progress_path: Path | None = None, source_root: Path | None = None, source_revision: str | None = None, initial_parameters=None, day_concurrency: int = 1, reuse_root: Path | None = None, reuse_roots=(), component_workers: int = 1, stage_day_concurrency=None, input_cache=None, stage_admission=None, process_context=None, stage_measurements=None, resource_sample=None, borrow_sides=False,prepared_use_dictionary=True, fixed_stages=None, assignment_build=None, grouped_cost=False, grouped_observation=False, certified_reverse=False):
    if workers < 1 or day_concurrency < 1:
        raise ValueError("F40 workers and day concurrency must be positive")
    if component_workers < 1 or workers * component_workers > 16:
        raise ValueError("F40 workers times component workers must be between 1 and 16")
    root = (Path(os.path.abspath(output_root)) if str(output_root).startswith('/home/wenjie/hdd-store/') else output_root.resolve())
    immutable_roots = tuple(dict.fromkeys(Path(path).resolve(strict=True) for path in _reuse_sources(reuse_root, reuse_roots)))
    for immutable_root in immutable_roots:
        if not immutable_root.is_dir():
            raise ValueError("F40 immutable source must be a directory")
        if root == immutable_root or immutable_root in root.parents or root in immutable_root.parents:
            raise ValueError("F40 output must be outside its immutable source")
    progress = progress_path or root / "progress.json"
    source_root = source_root or root
    source_root = Path(os.path.abspath(source_root)) if str(source_root).startswith('/home/wenjie/hdd-store/') else source_root.resolve()
    source_revision = source_revision or revision
    manifests = _load_sources(source_root, dates, source_revision)
    parameters = initial_parameters or StructuralCalibrationParameters()
    fixed = fixed_interval_stage_inputs(fixed_stages, dates) if fixed_stages is not None else {}
    assignment_identity = None
    if assignment_build is not None:
        from algobench.formal_calibration_assignment_native import load_calibration_assignment
        assignment_build = str(Path(assignment_build).resolve(strict=True))
        assignment_identity = load_calibration_assignment(assignment_build).identity
    rounds = []
    stages = []
    stage_timings = {}
    date_resources = {stage: stage_concurrency(stage, day_concurrency, stage_day_concurrency)
        for stage in ("episode", "anchor", "cost", "match_1")}
    timing_path = root / "f40_stage_timings" / f"run-{time.monotonic_ns()}.json"
    theta_length = 1/math.log(2)
    for stage, probability in (("episode", .99), ("anchor", .999), ("cost", .05), ("match_1", .5)):
        stage_parameters, stage_theta = fixed.get(stage, (parameters, theta_length))
        if stage_admission is not None:
            admitted_root = stage_admission(stage, stage_parameters, stage_theta, manifests)
            if admitted_root is not None:
                immutable_roots = tuple(dict.fromkeys((*immutable_roots, Path(admitted_root))))
        stage_started = time.perf_counter()
        stage_cpu=resource_sample()['cpu_seconds'] if resource_sample is not None else None
        measurement={}
        by_name = {}
        receipts = {}
        # 阶段结束即关闭worker，归约前释放其堆与数值库临时内存。
        pool_options=({} if process_context is None and stage_measurements is None else dict(
            process_context=process_context,startup_measurements=measurement,resource_sample=resource_sample))
        if assignment_build is not None:
            pool_options['assignment_build'] = assignment_build
        if grouped_cost and stage == 'cost':
            pool_options['grouped_cost'] = True
        if grouped_observation and stage == 'match_1':
            pool_options['grouped_observation'] = True
        if certified_reverse and stage == 'match_1':
            pool_options['certified_reverse'] = True
        with _matching_pool(stage_workers(stage, workers,min(date_resources[stage],len(dates))), component_workers,**pool_options,borrow_sides=borrow_sides and stage=='match_1') as pool:
            def run_day(day, inputs):
                from sirui_trading_window import active_monotonic
                path, source = inputs
                started=active_monotonic()
                result=_day_stage(root=root, day=day, source_path=path, source=source, stage=stage,
                    parameters=stage_parameters, theta_length=stage_theta, pool=pool, progress_path=progress, reuse_roots=immutable_roots, input_cache=input_cache,prepared_use_dictionary=prepared_use_dictionary)
                measurement.setdefault('days',{})[day]=dict(compute_started_active_seconds=started,
                    ended_active_seconds=active_monotonic())
                return result
            for day, (combined, receipt) in _bounded_days(manifests.items(), run_day, min(date_resources[stage], len(dates))):
                for name, run in combined.items():
                    by_name.setdefault(name, {})[day] = run
                receipts[day] = hashlib.sha256(_canonical(receipt)).hexdigest()
        if not by_name:
            raise ValueError(f"F40 {stage} has no support groups")
        quantiles = {}
        if input_cache is not None:
            largest_capacity = max(sum(len(run.values) for run in runs.values()) for runs in by_name.values())
            input_cache.trim_to(max(0, 72*1024**3-largest_capacity*48))
        for name, runs in by_name.items():
            selected_runs = [runs[day] for day in dates]
            if not any(run.eligible_observations > 0 for run in selected_runs):
                raise ValueError(f"F40 {stage}/{name} has no positive observations")
            def reduction_progress(fields):
                atomic_write_json(progress, {"phase": "f40_staged_calibration", "stage": stage,
                    "operation": "exact_date_quantile_reduction", "support": name,
                    "date_count": len(dates), "probability": probability,
                    "updated_unix": time.time(), **fields})
            quantiles[name] = equal_date_quantiles(selected_runs, [probability],
                progress_callback=reduction_progress)[probability]
            del selected_runs
        # 下一阶段只依赖标量参数；不让循环局部变量继续持有上一阶段支持数组。
        del runs, combined, by_name
        stages.append({"stage": stage, "input_parameters": asdict(stage_parameters), "theta40_L_input": stage_theta, "quantiles": quantiles, "daily_receipt_hashes": receipts})
        stage_timings[stage] = time.perf_counter() - stage_started
        if stage_measurements is not None:
            measurement.update(wall_seconds=stage_timings[stage],
                cpu_seconds=resource_sample()['cpu_seconds']-stage_cpu if stage_cpu is not None else None)
            stage_measurements[stage]=measurement
        atomic_write_json(timing_path, {"business_revision": revision, "stage_wall_seconds": stage_timings,
            "workers": workers, "day_concurrency": day_concurrency, "component_workers": component_workers,
            "matching_memory_bytes": F40_GRAPH_MEMORY_BYTES,
            "candidate_memory_bytes_per_worker": F40_CANDIDATE_CACHE_BYTES,
            "stage_day_concurrency": date_resources,
            "stage_workers": {name:stage_workers(name, workers,min(date_resources[name],len(dates))) for name in date_resources},
            "input_cache": input_cache.telemetry() if input_cache is not None else None,
            "boundary": "stage entry through all date tasks, pool shutdown, cache preparation, reduction and quantiles"})
        if stage == "episode":
            parameters = replace(parameters, f40_episode_wall_seconds=math.ceil(quantiles["episode_wall_seconds"]*1e9)/1e9, f40_episode_event_gap=math.ceil(quantiles["episode_event_gate"]))
        elif stage == "anchor":
            parameters = replace(parameters, f40_search_wall_seconds=math.ceil(quantiles["search_wall_seconds"]*1e9)/1e9,
                f40_search_event_gap=math.ceil(quantiles["search_event_gate"]), f40_price_upper_ticks=math.ceil(quantiles["price_upper_ticks"]))
        elif stage == "cost":
            parameters = replace(parameters, lambda40=quantiles["lambda40"])
        else:
            rounds.append({"round": len(rounds)+1, "theta40_L_input": stage_theta, "theta40_L_output": quantiles["theta40_L"], "parameters": asdict(stage_parameters), "daily_receipt_hashes": receipts})
            theta_length = quantiles["theta40_L"]
    result = {"schema_version": STAGE_SCHEMA, "business_revision": revision, "dates": list(dates), "selected_dates_sha256": dates_sha256,
              "source_root": str(source_root), "immutable_reuse_roots": [str(path) for path in immutable_roots],
              "source_business_revisions_by_date": {day: source["business_revision"] for day, (_, source) in manifests.items()},
              "parameters": asdict(parameters), "theta40_L": theta_length, "rounds": rounds, "stages": stages,
              "source_manifest_sha256_by_date": {day: file_sha256(path) for day, (path, _) in manifests.items()}}
    lineages = [source.get('calibration_lineage', {}) for _, source in manifests.values()]
    if any(row.get('cutoff_truncation_contract') for row in lineages):
        result['replay_options'] = lineages[0]['replay_options']
        if any(row.get('replay_options') != result['replay_options'] for row in lineages):
            raise ValueError('F40 dates used different replay versions')
        for name in ('cutoff_truncated_blocks', 'cutoff_unpublished_quantity', 'data_source_gap_stock_days'):
            result[name] = sum(row.get(name, 0) for row in lineages)
        registries = {source['source_gap_registry']['sha256'] for _, source in manifests.values() if source.get('data_source_gaps')}
        if len(registries) > 1:
            raise ValueError('F40 affected dates require one source gap registry')
        audit_registries = {source['source_gap_registry']['sha256'] for _, source in manifests.values() if source.get('source_gap_registry')}
        if registries or len(audit_registries) == 1:
            result['source_gap_registry_sha256'] = next(iter(registries or audit_registries))
    if fixed_stages is not None:
        result["fixed_stage_inputs_sha256"] = fixed_stages["content_sha256"]
    if assignment_identity is not None:
        result["native_assignment"] = assignment_identity
    result["content_sha256"] = hashlib.sha256(_canonical(result)).hexdigest()
    atomic_write_json(root / "f40_stages.json", result)
    return result


def calibrate_f40_stages(*, input_cache_bytes=8*1024**3, **kwargs):
    if input_cache_bytes < 0:
        raise ValueError("F40 input cache budget must be nonnegative")
    if not input_cache_bytes:
        return _calibrate_f40_stages(**kwargs)
    with tempfile.TemporaryDirectory(prefix="sirui-f40-inputs-", dir=os.environ.get("SIRUI_F40_TEMP_ROOT")) as root:
        cache = ValidatedF40SourceCache(Path(root)/"inputs", input_cache_bytes)
        return _calibrate_f40_stages(input_cache=cache, **kwargs)
