"""Verify T1 structural supports against an accepted v7 stock-day population."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for relative in ("因子/algobench/src", "lv2_snapshot_workspace/src", "scripts"):
    sys.path.insert(0, str(ROOT / relative))

import numpy as np
from algobench import formal_engine, formal_real_data_calibration as consumers
from algobench.artifact_io import ObjectPublication
from algobench.formal_calibration_quantiles import WeightedSupportRun
from algobench.formal_calibration_scope import CORRECTED344_GROUPS
from algobench.formal_pairing import PairCandidateBatchView
import pre_factor_special_lane_checks as historical
import run_open5m_real_data_calibration as runner

BASE_CONSUMER = consumers.StructuralCalibrationConsumer
BASE_MERGE = runner.merge_worker_payloads
DEPENDENT = frozenset(("f31.bottleneck_quality", "lambda42.best_R"))
KERNEL_SHA = "3a34afb0fc9303580e6b1a915539552093c316925e202f90b533b0ebe508dbac"
REFERENCE_PACK = None
REFERENCE_FACTS = {}
AUDIT_ROOT = None


def support_identity(value, coverage=None):
    run = value if isinstance(value, WeightedSupportRun) else WeightedSupportRun.from_artifact(value)
    return dict(array_sha256=runner._support_array_sha256(run.values, run.weights),
                eligible_observations=run.eligible_observations, coverage=coverage)


def compare_stock(current, legacy, positive_gap_edges, reference_facts):
    if set(current["supports"]) != set(legacy["supports"]):
        raise ValueError("Z1 stock support inventory changed")
    identities, changed = {}, []
    for name, value in current["supports"].items():
        new = support_identity(value, current["coverage"].get(name))
        old = support_identity(legacy["supports"][name], legacy["coverage"].get(name))
        identities[name] = dict(current=new, legacy=old)
        if new != old:
            changed.append(name)
            if name not in DEPENDENT or positive_gap_edges == 0:
                raise ValueError("Z1 stock invariant differs: " + name)
    if current["rows"] != legacy["rows"] or current["metadata"] != legacy["metadata"]:
        raise ValueError("Z1 stock input population changed")
    grouped = lambda payload: {name: {group: support_identity(run) for group, run in groups.items()}
                              for name, groups in payload["grouped_supports"].items()}
    if grouped(current) != grouped(legacy):
        raise ValueError("Z1 grouped stock support differs")
    for payload in (current, legacy):
        if payload["f40_source"] != reference_facts:
            raise ValueError("Z1 stock F40 compact facts differ from v7")
    return dict(code=current["code"], date=current["date"], special_positive_gap_edges=positive_gap_edges,
                changed_supports=changed, support_identities=identities, f40_sha256=reference_facts["sha256"])


class SpecialGapCounter:
    def __init__(self):
        self.rows = self.positive = 0

    def begin(self, *, schema, metadata):
        self.metadata = metadata

    def consume(self, batch):
        self.consume_view(PairCandidateBatchView.create(batch, metadata=self.metadata))

    def consume_view(self, view):
        lane = np.asarray(view.array("price_gate_lane"))
        gap = np.asarray(view.array("special_marketability_tick_gap"), dtype=np.float64)
        self.rows += len(gap)
        self.positive += int(np.count_nonzero((lane == "special_or_marketable") & (gap > 0)))

    def finish(self, *, stats):
        if self.rows != stats.candidate_row_count:
            raise ValueError("Z1 positive-gap stream count differs")

    def abort(self, exc):
        pass


@contextmanager
def count_candidates(counter):
    original = formal_engine.build_shared_artifacts

    def build(*args, **kwargs):
        kwargs["pair_candidate_sinks"] = (*kwargs.get("pair_candidate_sinks", ()), counter)
        return original(*args, **kwargs)

    with patch.object(formal_engine, "build_shared_artifacts", build):
        yield


class CheckedConsumer(BASE_CONSUMER):
    def _consume(self, item):
        started, cpu_started = time.perf_counter(), time.process_time()
        counter = SpecialGapCounter()
        with count_candidates(counter):
            current = BASE_CONSUMER._consume(self, item)
        legacy_root = AUDIT_ROOT / "legacy-f40"
        legacy_consumer = replace(self, f40_source_root=legacy_root)
        with historical.historical_prices():
            legacy = BASE_CONSUMER._consume(legacy_consumer, item)
        reference = REFERENCE_FACTS[str(item.code).zfill(6)]
        audit = compare_stock(current.payload, legacy.payload, counter.positive, reference)
        legacy_path = legacy_root / legacy.payload["f40_source"]["file"]
        legacy_path.unlink()
        if legacy_path.exists():
            raise OSError("Z1 consumed legacy hot facts remain")
        audit["legacy_hot_fact_removed"] = True
        audit.update(current_worker_seconds=current.payload["worker_seconds"],
                     legacy_worker_seconds=legacy.payload["worker_seconds"],
                     worker_seconds=time.perf_counter() - started, cpu_seconds=time.process_time() - cpu_started)
        runner.atomic_write_json(AUDIT_ROOT / (str(item.code).zfill(6) + ".json"), audit)
        for field in ("worker_seconds", "normalize_replay_seconds", "collect_seconds"):
            current.payload[field] += legacy.payload[field]
        current.payload["z1_legacy"] = legacy.payload
        return current


def compare_pack(reference, observed):
    for key in ("rows", "stock_day_count", "evidence_stock_day_count", "no_evidence_codes",
                "stock_metadata", "coverage", "parameter_groups"):
        if reference[key] != observed[key]:
            raise ValueError("Z1 v7 day anchor differs: " + key)
    for kind in ("supports", "grouped_supports", "stock_supports"):
        def identities(pack):
            return ({name: support_identity(run) for name, run in pack[kind].items()} if kind == "supports"
                    else {name: {key: support_identity(run) for key, run in groups.items()}
                          for name, groups in pack[kind].items()})
        if identities(reference) != identities(observed):
            raise ValueError("Z1 historical-price reconstruction does not match v7: " + kind)


def checked_merge(payloads, **kwargs):
    legacy = BASE_MERGE([row["z1_legacy"] for row in payloads], **kwargs)
    compare_pack(REFERENCE_PACK, legacy)
    return BASE_MERGE(payloads, **kwargs)


def read_json(path):
    return runner.read_artifact_json(path)


def validate_reference(root, f40_root, day):
    """Read accepted sources only; this entry never rematerializes retired inputs."""
    from algobench.formal_f40_stages import validate_f40_sources
    day_root = root / "daily_supports" / ("date=" + day)
    receipt = read_json(day_root / "receipt.json")
    input_path = day_root / "input_receipt.json"
    inputs = read_json(input_path)
    if runner._sha256_file(input_path) != receipt["input_receipt_sha256"]:
        raise ValueError("Z1 reference input receipt SHA differs")
    if inputs["date"] != day or inputs["universe_hash"] != receipt["universe_hash"]:
        raise ValueError("Z1 reference input identity differs")
    pack = runner.load_reusable_day_pack(day_root / "day_pack.arrow", day_root / "receipt.json",
        expected_identity={key: receipt[key] for key in runner.RESUME_IDENTITY_FIELDS})
    if pack is None or tuple(pack["parameter_groups"]) != CORRECTED344_GROUPS:
        raise ValueError("Z1 complete eight-group reference pack is unavailable")
    facts_path = day_root / "f40_sources.json"
    facts = read_json(facts_path)
    if runner._sha256_file(facts_path) != receipt["f40_sources_sha256"]:
        raise ValueError("Z1 reference F40 manifest SHA differs")
    if facts["date"] != day or facts["universe_hash"] != receipt["universe_hash"]:
        raise ValueError("Z1 reference F40 population differs")
    validate_f40_sources(facts_path, read_only=True, validation_workers=16)
    stages = {}
    for stage in ("episode", "anchor", "cost", "match_1"):
        directory = f40_root / "f40_stages" / stage / ("date=" + day)
        stage_receipt = read_json(directory / "receipt.json")
        if (stage_receipt["stage"] != stage or stage_receipt["completed_stocks"] != len(facts["sources"])
                or not stage_receipt["eligible"]):
            raise ValueError("Z1 F40 stage support population differs")
        for name, field in (("supports.npz", "support_sha256"), ("stock_audit.jsonl", "audit_sha256")):
            if runner._sha256_file(directory / name) != stage_receipt[field]:
                raise ValueError("Z1 F40 accepted stage SHA differs: " + stage)
        stages[stage] = stage_receipt
    return pack, facts, dict(date=day, receipt=receipt, inputs=inputs, f40_stages=stages,
                             status="baseline_verified")


def wangly_storage_admission(output_root):
    from cleanup_wangly_s3 import Objects
    from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
    from algobench.formal_factor_resources import observe_scope_resources
    if os.name != "posix" or Path.home() != Path("/home/wangly"):
        raise ValueError("Z1 real-data checks require the wangly guard")
    resources = observe_scope_resources()
    if resources["cpu_cores"] != 16 or resources["memory_max_bytes"] != 100 * 1024**3:
        raise ValueError("Z1 requires the planned sixteen-core, one-hundred-GiB scope")
    from _storage_reads import storage_read
    account = storage_read(Objects(timeout=20).account)
    conservative_bytes = max(account["size"], 407_181_086_695 + 20_122_985_327)
    if conservative_bytes + 20_000_000_000 + 8_000_000_000 + 20_000_000_000 > account["details"]["quota"]["quota"]:
        raise ValueError("Z1 storage admission failed")
    quota_text = subprocess.check_output(["quota", "-w"], text=True, stderr=subprocess.PIPE)
    quota_row = next((line.split() for line in quota_text.splitlines() if re.match(r"\s*/dev/", line)), None)
    if quota_row is None or (int(quota_row[3]) - int(quota_row[1])) * 1024 < SYSTEM_FREE_RESERVE_BYTES + 50 * 1024**2:
        raise ValueError("Z1 system-disk admission failed")
    runner.atomic_write_json(output_root / "storage_admission.json", dict(
        account=account, conservative_bytes=conservative_bytes, stage_envelope_bytes=20_000_000_000,
        pending_peak_bytes=8_000_000_000, reserve_bytes=20_000_000_000, quota=quota_text, resources=resources))


def run(args):
    global REFERENCE_PACK, REFERENCE_FACTS, AUDIT_ROOT
    actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if actual != args.expected_revision:
        raise ValueError("Z1 execution revision differs")
    if runner._sha256_file(args.kernel_bundle) != KERNEL_SHA:
        raise ValueError("Z1 requires the frozen v7 six kernels")
    wangly_storage_admission(args.output_root)
    started = time.perf_counter()
    REFERENCE_PACK, facts, baseline = validate_reference(args.reference_root, args.f40_root, args.date)
    REFERENCE_FACTS = {row["code"]: row for row in facts["sources"]}
    baseline.update(code_revision=actual, baseline_validation_seconds=time.perf_counter() - started)
    runner.atomic_write_json(args.output_root / "reference_validation.json", baseline)
    if args.baseline_only:
        return 0
    historical.prepare_historical()
    runner_args = runner.parse_args(["--config", str(args.config), "--kernel-bundle", str(args.kernel_bundle),
        "--date", args.date, "--output-root", str(args.output_root), "--scratch-root", str(args.scratch_root),
        "--expected-revision", args.expected_revision, "--mode", "single-day-benchmark"])
    runner_args.progress_path = args.output_root / "progress.json"
    raw = runner._load_raw_config(args.config)
    runner.validate_run_contract(start_date=args.date, end_date=args.date, output_root=args.output_root,
        scratch_root=args.scratch_root, requested_revision=actual, actual_revision=actual, config=raw)
    hot = runner.hot_progress_root(args.output_root, args.scratch_root)
    AUDIT_ROOT = hot.parent / ("z1-audit-" + hot.name)
    AUDIT_ROOT.mkdir(parents=True, exist_ok=False)
    with patch.object(consumers, "StructuralCalibrationConsumer", CheckedConsumer), \
            patch.object(runner, "merge_worker_payloads", checked_merge):
        runner._run(runner_args, raw, time.perf_counter())
    summary = read_json(args.output_root / "run_summary.json")
    for table in ("order", "trade", "cancel"):
        if summary["rows"][table] != baseline["inputs"]["rows"][table]:
            raise ValueError("Z1 input row count differs from v7: " + table)
    audits = [json.loads(path.read_text()) for path in sorted(AUDIT_ROOT.glob("*.json"))]
    if len(audits) != len(REFERENCE_FACTS):
        raise ValueError("Z1 stock audit coverage differs")
    positive = sum(row["special_positive_gap_edges"] > 0 for row in audits)
    result = dict(schema_version="open5m-t1-structural-check-v1", date=args.date, code_revision=actual,
        status="passed", stock_days=len(audits), special_positive_gap_stock_days=positive,
        special_positive_gap_edges=sum(row["special_positive_gap_edges"] for row in audits),
        changed_stock_days={name: sum(name in row["changed_supports"] for row in audits) for name in DEPENDENT},
        historical_price_functions=historical.PROVENANCE, baseline=baseline, stocks=audits,
        business_command_wall_seconds=time.perf_counter() - started)
    encoded = json.dumps(result, sort_keys=True).encode()
    if len(encoded) > 48 * 1024**2:
        raise ValueError("Z1 stock audit exceeds its bounded retention")
    runner.atomic_write_json(args.output_root / "z1-check.json", result)
    persisted = read_json(args.output_root / "z1-check.json")
    if persisted != result:
        raise ValueError("Z1 audit persistent readback differs")
    print(json.dumps({key: value for key, value in result.items() if key not in ("stocks", "baseline")}), flush=True)
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "kernel-bundle", "reference-root", "f40-root", "output-root", "scratch-root"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--expected-revision", required=True)
    p.add_argument("--baseline-only", action="store_true")
    args = p.parse_args()
    for field in ("config", "kernel_bundle", "reference_root", "f40_root", "output_root", "scratch_root"):
        setattr(args, field, getattr(args, field).resolve())
    if args.reference_root in args.output_root.parents or args.output_root == args.reference_root:
        raise ValueError("Z1 must preserve the original reference root")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
