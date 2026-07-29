#!/usr/bin/env python3
"""Fail-closed Task 16 comparison for the fixed-candidate-policy runtime."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence
import uuid

SCRIPT_ROOT = Path(__file__).resolve().parent
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

import compare_intraday_frozen_single_day_runs as legacy  # noqa: E402


SCHEMA_VERSION = "intraday_frozen_single_day_comparison_v2"
PAIR_SCHEMA = "pair_candidates_v5"
POLICY_SCHEMA = "fixed_candidate_policy_v1"
PRICE_SEMANTICS = "continuous_price_no_hard_gate_v1"
FROZEN_SCHEMA = "formal_kernel_params_intraday_fixed_policy_v1"
FUNNEL_FIELDS = (
    "raw_enumerated_pair_count",
    "basic_rejected_count",
    "segment_rejected_count",
    "missing_segment_rejected_count",
    "quantity_unobservable_rejected_count",
    "quantity_distance_rejected_count",
    "ordinary_price_unobservable_rejected_count",
    "ordinary_price_distance_rejected_count",
    "special_price_unobservable_rejected_count",
    "gate_accepted_count",
    "overlap_checked_count",
    "overlap_rejected_count",
    "candidate_accepted_count",
    "candidate_rows",
    "upstream_conserved",
    "candidate_conserved",
    "all_sink_rows_conserved",
)
SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _fixed_snapshot(result: Mapping[str, Any]) -> dict[str, Any]:
    policy = result.get("candidate_policy")
    frozen = result.get("frozen_parameter_identity")
    funnel = result.get("funnel_reconciliation")
    if not isinstance(policy, Mapping):
        raise ValueError("candidate_policy evidence is missing")
    if not isinstance(frozen, Mapping):
        raise ValueError("frozen parameter identity is missing")
    if not isinstance(funnel, Mapping):
        raise ValueError("fixed-policy funnel evidence is missing")
    policy_hash = str(policy.get("policy_hash", ""))
    candidate_hash = str(frozen.get("candidate_hash", ""))
    bundle_hash = str(frozen.get("bundle_content_sha256", ""))
    expected = {
        "pair_schema": PAIR_SCHEMA,
        "policy_schema": POLICY_SCHEMA,
        "quantity_gate_fraction": 0.10,
        "ordinary_price_hard_gate": False,
        "price_semantics_version": PRICE_SEMANTICS,
        "frozen_schema": FROZEN_SCHEMA,
        "ordinary_price_distance_rejected_count": 0,
    }
    observed = {
        "pair_schema": result.get("pair_schema"),
        "policy_schema": policy.get("schema_version"),
        "quantity_gate_fraction": policy.get("quantity_gate_fraction"),
        "ordinary_price_hard_gate": policy.get(
            "ordinary_price_hard_gate"
        ),
        "price_semantics_version": policy.get("price_semantics_version"),
        "frozen_schema": frozen.get("schema_version"),
        "ordinary_price_distance_rejected_count": funnel.get(
            "ordinary_price_distance_rejected_count"
        ),
    }
    failures = [
        f"{name}_mismatch"
        for name, value in expected.items()
        if observed.get(name) != value
    ]
    for name, value in (
        ("candidate_policy_hash", policy_hash),
        ("candidate_hash", candidate_hash),
        ("bundle_content_sha256", bundle_hash),
    ):
        if SHA256.fullmatch(value) is None:
            failures.append(f"{name}_invalid")
    missing_funnel = [name for name in FUNNEL_FIELDS if name not in funnel]
    if missing_funnel:
        failures.append("fixed_policy_funnel_incomplete")
    argv = result.get("actual_argv")
    if (
        not isinstance(argv, list)
        or "--no-resume" not in argv
        or "--resume" in argv
    ):
        failures.append("resume_contract_failed")
    return {
        "contract": observed,
        "candidate_policy_hash": policy_hash,
        "candidate_hash": candidate_hash,
        "bundle_content_sha256": bundle_hash,
        "funnel": {name: funnel.get(name) for name in FUNNEL_FIELDS},
        "sink_reconciliation": result.get("sink_reconciliation"),
        "candidate_hash_from_result": result.get("candidate_hash"),
        "replacement_ids_hash": result.get("replacement_ids_hash"),
        "pair_fingerprint": result.get("pair_fingerprint"),
        "fixed_policy_contract_failures": sorted(failures),
    }


def compare_runs(
    left_root: str | Path,
    right_root: str | Path,
    *,
    date: str = "2026-03-25",
) -> dict[str, Any]:
    left_path = Path(left_root).expanduser().resolve()
    right_path = Path(right_root).expanduser().resolve()
    base = legacy.compare_runs(left_path, right_path, date=date)
    left = _fixed_snapshot(
        _json(left_path / "INTRADAY_FEASIBILITY_RESULT.json")
    )
    right = _fixed_snapshot(
        _json(right_path / "INTRADAY_FEASIBILITY_RESULT.json")
    )
    comparisons = dict(base["comparisons"])
    comparisons["fixed_policy_identity"] = {
        "left": left,
        "right": right,
        "exact": left == right,
    }
    mismatches = set(base["mismatches"])
    if left["fixed_policy_contract_failures"]:
        mismatches.add("left_fixed_policy_contract")
    if right["fixed_policy_contract_failures"]:
        mismatches.add("right_fixed_policy_contract")
    if left != right:
        mismatches.add("fixed_policy_identity")
    return {
        **base,
        "schema_version": SCHEMA_VERSION,
        "status": "passed" if not mismatches else "failed",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "mismatches": sorted(mismatches),
        "comparisons": comparisons,
        "fixed_policy": {"left": left, "right": right},
    }


def _atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _report(payload: Mapping[str, Any]) -> str:
    return "\n".join(
        [
            "# Task 16 Fixed-Policy Comparison",
            "",
            f"- Status: **{payload['status']}**",
            f"- Date: `{payload['date']}`",
            f"- Left: `{payload['left_root']}`",
            f"- Right: `{payload['right_root']}`",
            "",
            "## Exact business comparisons",
            "",
            *[
                f"- {'PASS' if value['exact'] else 'FAIL'} — `{name}`"
                for name, value in sorted(payload["comparisons"].items())
            ],
            "",
            "Resource and wall-clock observations are reported independently "
            "and are not required to be identical.",
            "",
        ]
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--left-root", type=Path, required=True)
    parser.add_argument("--right-root", type=Path, required=True)
    parser.add_argument("--date", default="2026-03-25")
    parser.add_argument("--json-output", type=Path, required=True)
    parser.add_argument("--report-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = compare_runs(
        args.left_root,
        args.right_root,
        date=args.date,
    )
    _atomic_text(
        args.json_output.expanduser().resolve(),
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
    )
    _atomic_text(args.report_output.expanduser().resolve(), _report(payload))
    print(json.dumps(payload, ensure_ascii=True, sort_keys=True))
    return 0 if payload["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
