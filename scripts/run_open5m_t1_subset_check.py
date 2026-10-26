"""Check two-group collection against accepted T1 stock-day and daily supports."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for name in ("因子/algobench/src", "lv2_snapshot_workspace/src", "scripts"):
    sys.path.insert(0, str(ROOT / name))

from algobench import formal_real_data_calibration as consumers
from algobench.formal_calibration_scope import T1_STRUCTURAL_GROUPS, configured_parameter_groups
import run_open5m_t1_structural_check as z1

runner = z1.runner
BASE_CONSUMER = consumers.StructuralCalibrationConsumer
BASE_MERGE = runner.merge_worker_payloads
SUPPORTS = frozenset(z1.DEPENDENT)
REFERENCE_STOCKS = {}
REFERENCE_PACK = None
STOCK_AUDITS = []
PROFILE_CODES = frozenset()
PROFILE_ROOT = None
ACCEPTED_AUDITS = {
    "2024-10-08": "7cb628de12a3e640d8243d520612758285985819c303f7425d4471e3b3429e8e",
    "2024-10-30": "a26f7b8243d4d74a3bbe3a86c1f57678befeeab39789cfd80663731efc7610f6",
    "2026-03-19": "a9359446fe05a8ba190481982864fb406d1e2b5790352d0e6cab29d60a0998e7",
}


def compare_stock(payload, reference):
    if (set(payload["supports"]) != SUPPORTS or set(payload["coverage"]) != SUPPORTS
            or payload.get("f40_source") is not None or payload["grouped_supports"]
            or payload["code"] != reference["code"] or payload["date"] != reference["date"]):
        raise ValueError("two-group stock population or output inventory differs")
    observed = {name: z1.support_identity(run, payload["coverage"][name])
                for name, run in payload["supports"].items()}
    expected = {name: reference["support_identities"][name]["current"] for name in SUPPORTS}
    if observed != expected:
        raise ValueError("two-group stock supports differ from accepted T1 values, weights or counts")
    return dict(code=payload["code"], date=payload["date"], support_identities=observed)


def compare_pack(observed, reference):
    if tuple(observed["parameter_groups"]) != T1_STRUCTURAL_GROUPS:
        raise ValueError("two-group daily group inventory differs")
    for key in ("rows", "stock_day_count", "evidence_stock_day_count", "no_evidence_codes", "stock_metadata"):
        if observed[key] != reference[key]:
            raise ValueError("two-group daily population differs: " + key)
    for key in ("supports", "coverage"):
        if set(observed[key]) != SUPPORTS:
            raise ValueError("two-group daily support inventory differs")
    for name in SUPPORTS:
        if (z1.support_identity(observed["supports"][name], observed["coverage"][name])
                != z1.support_identity(reference["supports"][name], reference["coverage"][name])):
            raise ValueError("two-group daily exact reduction differs: " + name)


class CheckedConsumer(BASE_CONSUMER):
    def _consume(self, item):
        if str(item.code).zfill(6) in PROFILE_CODES:
            import cProfile
            import pstats
            profile = cProfile.Profile()
            output = profile.runcall(BASE_CONSUMER._consume, self, item)
            rows = [dict(file=key[0], line=key[1], function=key[2], primitive_calls=value[0],
                         calls=value[1], self_seconds=value[2], cumulative_seconds=value[3])
                    for key, value in pstats.Stats(profile).stats.items()]
            runner.atomic_write_json(PROFILE_ROOT / (str(item.code).zfill(6) + '.json'),
                dict(date=str(item.date), code=str(item.code).zfill(6),
                     scope='function timings only; profiled wall time is not a speed benchmark',
                     functions=sorted(rows, key=lambda row: row['cumulative_seconds'], reverse=True)[:160]))
        else:
            output = BASE_CONSUMER._consume(self, item)
        if output.payload.get("status") != "no_evidence":
            output.payload["subset_audit"] = compare_stock(output.payload,
                REFERENCE_STOCKS[str(item.code).zfill(6)])
        return output


def checked_merge(payloads, **kwargs):
    pack = BASE_MERGE(payloads, **kwargs)
    compare_pack(pack, REFERENCE_PACK)
    STOCK_AUDITS.extend(row["subset_audit"] for row in payloads if "subset_audit" in row)
    return pack


def run(args):
    global REFERENCE_STOCKS, REFERENCE_PACK, PROFILE_CODES, PROFILE_ROOT
    actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if actual != args.expected_revision or runner._sha256_file(args.kernel_bundle) != z1.KERNEL_SHA:
        raise ValueError("two-group execution or frozen kernel identity differs")
    raw = runner._load_raw_config(args.config)
    if configured_parameter_groups(raw) != T1_STRUCTURAL_GROUPS:
        raise ValueError("two-group check requires the v8 configuration")
    audit_path = args.reference_root / "z1-check.json"
    if runner._sha256_file(audit_path) != ACCEPTED_AUDITS[args.date]:
        raise ValueError("accepted Z1 audit SHA differs")
    audit = z1.read_json(audit_path)
    if audit["status"] != "passed" or audit["date"] != args.date:
        raise ValueError("accepted Z1 audit is incomplete")
    REFERENCE_STOCKS = {row["code"]: row for row in audit["stocks"]}
    PROFILE_CODES = frozenset(getattr(args, 'profile_code', ()))
    PROFILE_ROOT = getattr(args, 'profile_root', None)
    if bool(PROFILE_CODES) != (PROFILE_ROOT is not None):
        raise ValueError('stock profiling requires both explicit codes and a fresh local profile root')
    if PROFILE_ROOT is not None:
        PROFILE_ROOT = Path(PROFILE_ROOT).absolute()
        if (not PROFILE_CODES.issubset(REFERENCE_STOCKS) or len(PROFILE_CODES) > 4
                or 'hdd-store' in PROFILE_ROOT.parts or PROFILE_ROOT.exists()):
            raise ValueError('stock profiling exceeds its bounded local evidence scope')
        PROFILE_ROOT.mkdir(parents=True, exist_ok=False)
    day_root = args.reference_root / "daily_supports" / ("date=" + args.date)
    receipt = z1.read_json(day_root / "receipt.json")
    REFERENCE_PACK = runner.load_reusable_day_pack(day_root / "day_pack.arrow", day_root / "receipt.json",
        expected_identity={key: receipt[key] for key in runner.RESUME_IDENTITY_FIELDS})
    if REFERENCE_PACK is None or len(REFERENCE_STOCKS) != REFERENCE_PACK["evidence_stock_day_count"]:
        raise ValueError("accepted Z1 daily anchor is incomplete")
    z1.wangly_storage_admission(args.output_root)
    call = runner.parse_args(["--config", str(args.config), "--kernel-bundle", str(args.kernel_bundle),
        "--date", args.date, "--output-root", str(args.output_root), "--scratch-root", str(args.scratch_root),
        "--expected-revision", actual, "--mode", "single-day-benchmark"])
    call.progress_path = args.output_root / "progress.json"
    runner.validate_run_contract(start_date=args.date, end_date=args.date, output_root=args.output_root,
        scratch_root=args.scratch_root, requested_revision=actual, actual_revision=actual, config=raw)
    started = time.perf_counter()
    STOCK_AUDITS.clear()
    with patch.object(consumers, "StructuralCalibrationConsumer", CheckedConsumer), \
            patch.object(runner, "merge_worker_payloads", checked_merge):
        runner._run(call, raw, started)
    if {row["code"] for row in STOCK_AUDITS} != set(REFERENCE_STOCKS):
        raise ValueError("two-group stock audit coverage differs")
    result = dict(schema_version="open5m-t1-subset-check-v1", status="passed", date=args.date,
        revision=actual, reference_root=str(args.reference_root), reference_audit_sha256=ACCEPTED_AUDITS[args.date],
        stock_days=len(STOCK_AUDITS), supports=sorted(SUPPORTS), daily_anchor_equal=True,
        business_command_wall_seconds=time.perf_counter() - started, stocks=sorted(STOCK_AUDITS, key=lambda row: row["code"]))
    if PROFILE_CODES:
        result['profiled_codes'] = sorted(PROFILE_CODES)
    runner.atomic_write_json(args.output_root / "subset-check.json", result)
    if z1.read_json(args.output_root / "subset-check.json") != result:
        raise ValueError("two-group audit persistent readback differs")
    print(json.dumps({key: value for key, value in result.items() if key != "stocks"}), flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "kernel-bundle", "reference-root", "output-root", "scratch-root"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--date", choices=sorted(ACCEPTED_AUDITS), required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--profile-code", action="append", default=[])
    parser.add_argument("--profile-root", type=Path)
    args = parser.parse_args()
    for name in ("config", "kernel_bundle", "reference_root", "output_root", "scratch_root"):
        setattr(args, name, getattr(args, name).resolve())
    if args.reference_root == args.output_root or args.reference_root in args.output_root.parents:
        parser.error("two-group output must be separate from its accepted reference")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
