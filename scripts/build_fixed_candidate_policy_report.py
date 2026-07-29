#!/usr/bin/env python3
"""Build the fail-closed evidence report for the immutable candidate policy."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
import uuid


SCHEMA_VERSION = "fixed_candidate_policy_report_v1"
POLICY_SCHEMA_VERSION = "fixed_candidate_policy_v1"
PAIR_SCHEMA_VERSION = "pair_candidates_v5"
PRICE_SEMANTICS_VERSION = "continuous_price_no_hard_gate_v1"
QUANTITY_GATE_FRACTION = 0.10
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
    "overlap_checked_count",
    "overlap_rejected_count",
    "candidate_accepted_count",
    "candidate_rows",
)


def _json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON document must contain an object: {path}")
    return value


def _sha256_payload(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _atomic_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def discover_telemetry(output_root: str | Path) -> tuple[dict[str, Any], ...]:
    root = Path(output_root).expanduser().resolve()
    paths = sorted(
        (root / "algobench").glob("panel_win*/shards/date=*.telemetry.json")
    )
    if not paths:
        paths = sorted(root.rglob("date=*.telemetry.json"))
    if not paths:
        raise FileNotFoundError("formal day telemetry is missing")
    return tuple(_json(path) for path in paths)


def build_fixed_candidate_policy_report(
    telemetry: Iterable[Mapping[str, object]],
    *,
    resource_evidence: Mapping[str, object] | None = None,
) -> dict[str, object]:
    days = tuple(dict(day) for day in telemetry)
    if not days:
        raise ValueError("fixed-policy report requires day telemetry")
    failures: list[str] = []
    funnel = {name: 0 for name in FUNNEL_FIELDS}
    sink_rows: dict[str, int] = {}
    expected = available = no_evidence = progress = 0
    quote_contracts: list[Mapping[str, object]] = []
    fingerprints: dict[str, object] = {}
    histograms: dict[str, object] = {}
    policy_hashes: set[str] = set()
    for day in days:
        day_id = str(day.get("date", ""))
        raw_funnel = day.get("pair_candidate_funnel")
        if not isinstance(raw_funnel, Mapping):
            failures.append(f"{day_id}:funnel_missing")
            continue
        for name in FUNNEL_FIELDS:
            value = raw_funnel.get(name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                failures.append(f"{day_id}:funnel_{name}_missing")
                continue
            funnel[name] += int(value)
        if raw_funnel.get("upstream_conserved") is not True:
            failures.append(f"{day_id}:funnel_upstream_not_conserved")
        if raw_funnel.get("candidate_conserved") is not True:
            failures.append(f"{day_id}:funnel_candidate_not_conserved")
        if raw_funnel.get("all_sink_rows_conserved") is not True:
            failures.append(f"{day_id}:sink_rows_not_conserved")
        if int(raw_funnel.get("ordinary_price_distance_rejected_count", -1)) != 0:
            failures.append(f"{day_id}:ordinary_price_distance_rejection_nonzero")
        if raw_funnel.get("price_hard_gate_applied") is not False:
            failures.append(f"{day_id}:price_hard_gate_applied")
        raw_sinks = day.get("pair_sink_telemetry")
        if not isinstance(raw_sinks, Mapping) or not raw_sinks:
            failures.append(f"{day_id}:sink_telemetry_missing")
        else:
            for name, raw_metrics in raw_sinks.items():
                if isinstance(raw_metrics, Mapping):
                    sink_rows[str(name)] = sink_rows.get(str(name), 0) + int(
                        raw_metrics.get("consume_rows", 0)
                    )
        expected_codes = tuple(day.get("expected_codes", ()))
        available_codes = tuple(day.get("available_codes", ()))
        no_evidence_codes = tuple(day.get("no_evidence_codes", ()))
        progress_rows = tuple(day.get("stock_day_phase_rows", ()))
        expected += len(expected_codes)
        available += len(available_codes)
        no_evidence += len(no_evidence_codes)
        progress += len(progress_rows)
        if (
            len(expected_codes) != len(available_codes) + len(no_evidence_codes)
            or len(progress_rows) != len(expected_codes)
        ):
            failures.append(f"{day_id}:universe_not_conserved")
        quote = day.get("quote_tick_contract")
        if not isinstance(quote, Mapping):
            failures.append(f"{day_id}:quote_tick_contract_missing")
        else:
            quote_contracts.append(quote)
            if quote.get("status") != "passed":
                failures.append(f"{day_id}:quote_tick_contract_failed")
        day_fingerprints = day.get("pair_candidate_logical_fingerprints")
        if not isinstance(day_fingerprints, Mapping):
            failures.append(f"{day_id}:candidate_fingerprint_missing")
        else:
            fingerprints[day_id] = dict(day_fingerprints)
        raw_histograms = day.get("price_distance_histograms")
        if not isinstance(raw_histograms, Mapping):
            failures.append(f"{day_id}:distance_histograms_missing")
        else:
            _merge_numeric_tree(histograms, raw_histograms)
        if day.get("pair_candidate_schema_version") != PAIR_SCHEMA_VERSION:
            failures.append(f"{day_id}:pair_schema_mismatch")
        if day.get("candidate_policy_schema_version") != POLICY_SCHEMA_VERSION:
            failures.append(f"{day_id}:candidate_policy_schema_mismatch")
        policy_hash = str(day.get("candidate_policy_hash", ""))
        if policy_hash:
            policy_hashes.add(policy_hash)
        else:
            failures.append(f"{day_id}:candidate_policy_hash_missing")
        if float(day.get("quantity_gate_fraction", -1.0)) != QUANTITY_GATE_FRACTION:
            failures.append(f"{day_id}:quantity_gate_mismatch")
        if day.get("ordinary_price_hard_gate") is not False:
            failures.append(f"{day_id}:ordinary_price_hard_gate_enabled")
        if day.get("price_semantics_version") != PRICE_SEMANTICS_VERSION:
            failures.append(f"{day_id}:price_semantics_mismatch")
    if len(policy_hashes) != 1:
        failures.append("candidate_policy_hash_not_unique")
    required_sink_rows = {
        name: rows
        for name, rows in sink_rows.items()
        if name in {"calibration", "gate_calibration", "summary", "score"}
    }
    if not required_sink_rows or any(
        rows != funnel["candidate_rows"] for rows in required_sink_rows.values()
    ):
        failures.append("sink_reconciliation_failed")
    ordinary_histogram = (
        histograms.get("ordinary", {})
        if isinstance(histograms.get("ordinary"), Mapping)
        else {}
    )
    normalized_histogram = (
        ordinary_histogram.get("normalized_tick_distance_histogram", {})
        if isinstance(ordinary_histogram, Mapping)
        else {}
    )
    retained_over_10 = (
        int(normalized_histogram.get("11+", 0))
        if isinstance(normalized_histogram, Mapping)
        else 0
    )
    if not isinstance(normalized_histogram, Mapping) or not normalized_histogram:
        failures.append("ordinary_price_distance_histogram_missing")
    resources = dict(resource_evidence or {})
    if not resources:
        failures.append("resource_evidence_missing")
    acceptance_failures = tuple(sorted(set(failures)))
    return {
        "schema_version": SCHEMA_VERSION,
        "candidate_policy_schema_version": POLICY_SCHEMA_VERSION,
        "candidate_policy_hash": (
            next(iter(policy_hashes)) if len(policy_hashes) == 1 else None
        ),
        "quantity_gate_fraction": QUANTITY_GATE_FRACTION,
        "ordinary_price_hard_gate": False,
        "price_semantics_version": PRICE_SEMANTICS_VERSION,
        "policy_provenance": "user_approved_fixed_policy",
        "pair_schema_version": PAIR_SCHEMA_VERSION,
        "funnel": funnel,
        "distance_histograms": histograms,
        "ordinary_price_distance_over_10_retained_count": retained_over_10,
        "candidate_fingerprint": {
            "by_day": fingerprints,
            "sha256": _sha256_payload(fingerprints),
        },
        "sink_reconciliation": {
            "candidate_rows": funnel["candidate_rows"],
            "sink_consume_rows": dict(sorted(sink_rows.items())),
            "required_sink_consume_rows": dict(sorted(required_sink_rows.items())),
            "conserved": bool(required_sink_rows)
            and all(
                rows == funnel["candidate_rows"]
                for rows in required_sink_rows.values()
            ),
        },
        "universe_reconciliation": {
            "expected_stock_days": expected,
            "available_stock_days": available,
            "no_evidence_stock_days": no_evidence,
            "unique_terminal_progress_stock_days": progress,
            "conserved": expected == available + no_evidence == progress,
        },
        "quote_tick_evidence": {
            "contracts": [dict(value) for value in quote_contracts],
            "sha256": _sha256_payload(quote_contracts),
        },
        "resource_evidence": resources,
        "return_labels_read": False,
        "placebo_read": False,
        "randomness_used": False,
        "acceptance_status": "passed" if not acceptance_failures else "failed",
        "acceptance_failures": list(acceptance_failures),
    }


def _merge_numeric_tree(
    target: dict[str, object],
    source: Mapping[str, object],
) -> None:
    for raw_name, raw_value in source.items():
        name = str(raw_name)
        if isinstance(raw_value, Mapping):
            child = target.setdefault(name, {})
            if not isinstance(child, dict):
                raise ValueError(f"histogram node changes type: {name}")
            _merge_numeric_tree(child, raw_value)
        elif isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
            target[name] = int(target.get(name, 0)) + int(raw_value)


def render_report(report: Mapping[str, object]) -> str:
    funnel = report["funnel"]
    assert isinstance(funnel, Mapping)
    return "\n".join(
        (
            "# Fixed Candidate Policy Report",
            "",
            f"- Schema: `{report['schema_version']}`",
            f"- Policy: `{report['candidate_policy_schema_version']}`",
            f"- Policy hash: `{report['candidate_policy_hash']}`",
            "- Quantity hard gate: `0.10`",
            "- Ordinary price hard gate: **disabled**",
            f"- Candidate rows: {funnel['candidate_rows']}",
            "- Ordinary price-distance rejections: "
            f"{funnel['ordinary_price_distance_rejected_count']}",
            "- Ordinary candidates retained above 10 ticks: "
            f"{report['ordinary_price_distance_over_10_retained_count']}",
            f"- Acceptance: **{report['acceptance_status']}**",
            "",
        )
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--result")
    parser.add_argument("--guard-pointer")
    parser.add_argument("--json-output", required=True)
    parser.add_argument("--report-output", required=True)
    args = parser.parse_args(argv)
    try:
        resources: Mapping[str, object] | None = None
        if args.result:
            result = _json(Path(args.result).expanduser().resolve())
            raw_resources = result.get("resource_evidence")
            if not isinstance(raw_resources, Mapping):
                raw_resources = result.get("guard")
            if isinstance(raw_resources, Mapping):
                resources = raw_resources
        elif args.guard_pointer:
            pointer = Path(args.guard_pointer).expanduser().resolve()
            manifest_path = Path(
                pointer.read_text(encoding="utf-8").strip()
            ).expanduser().resolve()
            guard = _json(manifest_path)
            raw_resources = guard.get("resource_evidence")
            if isinstance(raw_resources, Mapping):
                resources = raw_resources
        report = build_fixed_candidate_policy_report(
            discover_telemetry(args.output_root),
            resource_evidence=resources,
        )
        _atomic_json(Path(args.json_output).expanduser().resolve(), report)
        report_path = Path(args.report_output).expanduser().resolve()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(render_report(report), encoding="utf-8")
    except (OSError, TypeError, ValueError, KeyError) as exc:
        print(f"fixed candidate policy report failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0 if report["acceptance_status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
