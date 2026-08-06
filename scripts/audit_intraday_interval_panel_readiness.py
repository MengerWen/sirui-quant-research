#!/usr/bin/env python3
"""Bind the latest prefix accepted by the frozen formal panel preflight."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Callable, Mapping, Sequence

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.anchors import l1_io  # noqa: E402
from algobench.config import load_config  # noqa: E402
from algobench.formal_evaluation_specs import (  # noqa: E402
    IntradayLabelSpec,
    load_formal_evaluation_specs,
)
from algobench.formal_reference import (  # noqa: E402
    load_formal_dates,
    load_formal_universe,
)
from intraday_interval_contract import (  # noqa: E402
    CALIBRATION_EXCLUSION_END,
    CALIBRATION_EXCLUSION_START,
    FIXED_HISTORY_EVALUATION_MODE,
    dates_sha256,
)


SCHEMA_VERSION = "intraday-interval-panel-readiness-v3"
QUOTE_AUDIT_SCHEMA_VERSION = "intraday-interval-quote-tick-audit-v1"
STOCK_DAY_ABSENCE_SCHEMA_VERSION = (
    "intraday-stock-day-absence-evidence-v1"
)
HIST_BASELINE_SCHEMA_VERSION = "hist_baseline_v1"
EVALUATION_ID = "intraday_open3m_vwap0944_0945_v1"
LABEL_FAMILY_ID = "intraday_vwap_0944_0945_from_0933_v1"
PANEL_FAILURE_SUMMARY_RE = re.compile(
    r"^formal-multiwindow dates=(\d+) windows=1 "
    r"processed=(\d+) skipped=(\d+) failed=(\d+)$"
)
PANEL_FAILED_DATE_RE = re.compile(r"^FAILED (\d{4}-\d{2}-\d{2})$")
LabelTradeQueryRunner = Callable[
    [str, str, tuple[tuple[str | None, str], ...]],
    int,
]

ALLOWED_FIXED_HISTORY_DATA_FAILURES = {
    "formal_panel_quote_tick_exemption_unresolved",
    "formal_panel_quote_tick_validation_failure",
    "intraday_label_trade_input_absent",
    "formal_panel_target_daily_bar_universe_mismatch",
    "latest_data_incomplete",
}
CALIBRATION_EXCLUSION_REASON = (
    "calibration_period_excluded_from_fixed_parameter_historical_evaluation"
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_object(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _load_stock_day_absences(
    path: Path,
    *,
    quote_path: Path,
    requested_start: str,
    requested_end: str,
    business_revision: str,
    execution_revision: str,
) -> tuple[dict[tuple[str, str], dict[str, object]], dict[str, object]]:
    payload = _load_object(path)
    quote = payload.get("quote_audit")
    identities = payload.get("identities")
    if (
        payload.get("schema_version")
        != STOCK_DAY_ABSENCE_SCHEMA_VERSION
        or payload.get("status") != "complete"
        or payload.get("requested_start") != requested_start
        or payload.get("requested_end") != requested_end
        or payload.get("business_revision") != business_revision
        or payload.get("execution_revision") != execution_revision
        or not isinstance(quote, Mapping)
        or Path(str(quote.get("path", ""))).resolve() != quote_path
        or quote.get("sha256") != _sha256(quote_path)
        or not isinstance(identities, list)
        or payload.get("identity_count") != len(identities)
    ):
        raise ValueError("stock-day absence evidence identity mismatch")
    normalized = []
    records: dict[tuple[str, str], dict[str, object]] = {}
    for value in identities:
        if not isinstance(value, Mapping):
            raise ValueError("stock-day absence record is invalid")
        day = str(value.get("date", ""))
        code = str(value.get("code", ""))
        raw_l2 = value.get("raw_l2")
        if (
            not requested_start <= day <= requested_end
            or not re.fullmatch(r"\d{6}", code)
            or value.get("reason") != "suspended_no_l1_events"
            or not isinstance(raw_l2, Mapping)
            or set(raw_l2) != {"order", "trade", "cancel"}
            or any(
                not isinstance(raw_l2[table], Mapping)
                or raw_l2[table].get("row_count") != 0
                or not re.fullmatch(
                    r"[0-9a-f]{64}",
                    str(raw_l2[table].get("query_sha256", "")),
                )
                for table in ("order", "trade", "cancel")
            )
        ):
            raise ValueError("stock-day absence record is not proven empty")
        identity = (day, code)
        if identity in records:
            raise ValueError("duplicate stock-day absence record")
        records[identity] = dict(value)
        normalized.append(
            {"date": day, "code": code, "reason": value["reason"]}
        )
    observed_sha256 = hashlib.sha256(
        json.dumps(
            normalized,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    if payload.get("identities_sha256") != observed_sha256:
        raise ValueError("stock-day absence identity hash mismatch")
    return records, {
        "path": str(path),
        "sha256": _sha256(path),
        "schema_version": STOCK_DAY_ABSENCE_SCHEMA_VERSION,
        "identity_count": len(records),
        "identities_sha256": observed_sha256,
    }


def _canonical_code(values: pd.Series) -> pd.Series:
    return values.astype(str).str.split(".", n=1).str[0].str.zfill(6)


def _load_frozen_historical_baseline(
    manifest_path: Path,
) -> dict[str, object]:
    manifest = _load_object(manifest_path)
    tables = manifest.get("tables")
    activity = tables.get("activity") if isinstance(tables, Mapping) else None
    version_dates = (
        activity.get("version_dates")
        if isinstance(activity, Mapping)
        else None
    )
    if (
        manifest.get("schema_version") != HIST_BASELINE_SCHEMA_VERSION
        or manifest.get("status") != "complete"
        or manifest.get("strict_prior_day") is not True
        or manifest.get("lookup_mode") != "calibration_frozen_lookup_v1"
        or not isinstance(version_dates, list)
        or not version_dates
        or any(
            not isinstance(value, str)
            or len(value) != 10
            or datetime.strptime(value, "%Y-%m-%d").date().isoformat()
            != value
            for value in version_dates
        )
        or int(activity.get("baseline_rows", -1)) <= 0
    ):
        raise ValueError("frozen historical-baseline identity mismatch")
    baseline_name = str(activity.get("baseline_file", ""))
    baseline_path = (manifest_path.parent / baseline_name).resolve()
    if (
        not baseline_name
        or baseline_path.parent != manifest_path.parent
        or not baseline_path.is_file()
        or activity.get("baseline_sha256") != _sha256(baseline_path)
    ):
        raise ValueError("frozen historical-baseline activity file changed")
    cutoff = max(version_dates)
    return {
        "manifest": {
            "path": str(manifest_path),
            "sha256": _sha256(manifest_path),
        },
        "activity": {
            "path": str(baseline_path),
            "sha256": _sha256(baseline_path),
            "rows": int(activity.get("baseline_rows", -1)),
            "version_dates": sorted(set(version_dates)),
            "strict_prior_cutoff": cutoff,
        },
        "bundle_hash": str(manifest.get("bundle_hash", "")),
        "lookup_mode": "calibration_frozen_lookup_v1",
        "strict_prior_day": True,
    }


def _merge_failures(
    failures: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    merged: dict[str, dict[str, object]] = {}
    for declaration in failures:
        day = str(declaration.get("date", ""))
        if not day:
            raise ValueError("panel-readiness failure date is missing")
        incoming = dict(declaration)
        existing = merged.get(day)
        if existing is None:
            merged[day] = incoming
            continue
        if incoming == existing or (
            incoming.get("reason") == existing.get("reason")
            and all(
                existing.get(key) == value
                for key, value in incoming.items()
            )
        ):
            continue
        additional = existing.setdefault("additional_failures", [])
        if not isinstance(additional, list):
            raise ValueError("panel-readiness additional failures are invalid")
        additional.append(
            {
                key: value
                for key, value in incoming.items()
                if key != "date"
            }
        )
    return [merged[day] for day in sorted(merged)]


def _load_prior_readiness(
    path: Path,
    *,
    current_dates: Sequence[str],
    requested_end: str,
) -> tuple[list[dict[str, object]], dict[str, object], str]:
    payload = _load_object(path)
    accepted = tuple(
        str(value) for value in payload.get("accepted_trading_dates", [])
    )
    exclusions = payload.get("excluded_trading_dates")
    prior_end = str(payload.get("requested_end", ""))
    if (
        payload.get("schema_version") != SCHEMA_VERSION
        or payload.get("status") != "accepted_dates_with_rejections"
        or not accepted
        or accepted != tuple(sorted(set(accepted)))
        or int(payload.get("accepted_trading_date_count", -1))
        != len(accepted)
        or payload.get("accepted_trading_dates_sha256")
        != dates_sha256(accepted)
        or not isinstance(exclusions, list)
        or payload.get("formal_gate_modified") is not False
        or payload.get("business_semantics_changed") is not False
        or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", prior_end)
        or prior_end > requested_end
    ):
        raise ValueError("prior panel-readiness evidence identity mismatch")
    current = set(str(value) for value in current_dates)
    inherited: list[dict[str, object]] = []
    for declaration in exclusions:
        if not isinstance(declaration, Mapping):
            raise ValueError("prior panel-readiness exclusion is invalid")
        day = str(declaration.get("date", ""))
        candidates = [dict(declaration)]
        additional = declaration.get("additional_failures", [])
        if not isinstance(additional, list):
            raise ValueError("prior panel-readiness additional failures are invalid")
        candidates.extend(
            {"date": day, **dict(value)}
            for value in additional
            if isinstance(value, Mapping)
        )
        for candidate in candidates:
            reason = str(candidate.get("reason", ""))
            if day in current and reason in ALLOWED_FIXED_HISTORY_DATA_FAILURES:
                candidate.pop("additional_failures", None)
                inherited.append(candidate)
    evidence = {
        "path": str(path),
        "sha256": _sha256(path),
        "requested_start": str(payload.get("requested_start", "")),
        "requested_end": prior_end,
        "accepted_trading_date_count": len(accepted),
        "inherited_failure_count": len(inherited),
        "ignored_failure_reasons": sorted(
            {
                str(value.get("reason", ""))
                for value in exclusions
                if isinstance(value, Mapping)
                and str(value.get("reason", ""))
                not in ALLOWED_FIXED_HISTORY_DATA_FAILURES
            }
        ),
    }
    return inherited, evidence, prior_end


def _argv_value(argv: Sequence[object], flag: str) -> str:
    values = [
        str(argv[index + 1])
        for index, token in enumerate(argv[:-1])
        if str(token) == flag
    ]
    if len(values) != 1:
        raise ValueError(f"prior panel guard requires one {flag} value")
    return values[0]


def _guard_has_no_resource_failure(guard: Mapping[str, object]) -> bool:
    watchdog = guard.get("watchdog")
    scope = guard.get("scope")
    parent = guard.get("parent_slice")
    scope_events = (
        scope.get("events_delta") if isinstance(scope, Mapping) else None
    )
    parent_events = (
        parent.get("events_delta") if isinstance(parent, Mapping) else None
    )
    resource_usage = guard.get("resource_usage")
    return (
        isinstance(resource_usage, Mapping)
        and int(resource_usage.get("swap_peak_bytes", -1)) == 0
        and guard.get("exit_code") == 1
        and guard.get("termination_reason") == "command_nonzero_exit"
        and guard.get("guard_error") is None
        and guard.get("killed_by_guard") in {None, False}
        and guard.get("memory_max") == "100G"
        and isinstance(watchdog, Mapping)
        and watchdog.get("triggered") is False
        and isinstance(scope_events, Mapping)
        and int(scope_events.get("oom", -1)) == 0
        and int(scope_events.get("oom_kill", -1)) == 0
        and isinstance(parent_events, Mapping)
        and int(parent_events.get("oom", -1)) == 0
        and int(parent_events.get("oom_kill", -1)) == 0
    )


def _default_label_trade_query(
    day: str,
    code: str,
    intervals: tuple[tuple[str | None, str], ...],
) -> int:
    from snapshot.io import (  # noqa: PLC0415 - server-only gateway.
        DataTimeInterval,
        iter_table_by_code,
        make_query_spec,
    )

    spec = make_query_spec(
        day,
        "trade",
        (code,),
        columns=("code", "data_time"),
        data_time_intervals=tuple(
            DataTimeInterval(start, end) for start, end in intervals
        ),
    )
    return sum(len(frame) for _, frame in iter_table_by_code(spec))


def _prior_failed_panel_evidence(
    *,
    prior_run_root: Path,
    evaluation_config: Path,
    label_trade_query_runner: LabelTradeQueryRunner | None,
) -> tuple[dict[str, object], dict[str, object]]:
    specs = load_formal_evaluation_specs(evaluation_config)
    if len(specs.evaluations) != 1:
        raise ValueError("intraday-only evaluation binding mismatch")
    binding = specs.evaluations[0]
    evaluation_id = binding.evaluation_id
    label_family_id = binding.label_family_id
    if set(specs.label_families) != {label_family_id}:
        raise ValueError("intraday-only label binding mismatch")
    label_failure_re = re.compile(
        r"^\[scheduler\]\[consumer_failed\] "
        r"date=(\d{4}-\d{2}-\d{2}) code=(\d{6}) "
        rf"consumer=intraday_label_{re.escape(label_family_id)} "
        r"pid=\d+ exception=AttributeError: "
        r"Can only use \.dt accessor with datetimelike values$"
    )
    run_root = prior_run_root.expanduser().resolve()
    run_id = run_root.name
    output_root = run_root / "algobench"
    continuation_root = run_root / "continuations" / run_id
    ownership = continuation_root / ".interval-run-owned"
    failed_result_path = (
        continuation_root / "INTRADAY_INTERVAL_RESUME_RESULT.json"
    )
    prior_contract_path = continuation_root / "INTERVAL_CONTRACT.json"
    log_path = continuation_root / "logs" / "panel_labels.log"
    pointer_path = (
        continuation_root / "guards" / "panel_labels.manifest_path"
    )
    if (
        not run_root.is_dir()
        or not output_root.is_dir()
        or not continuation_root.is_dir()
        or not ownership.is_file()
        or ownership.read_text(encoding="utf-8").strip() != run_id
        or not failed_result_path.is_file()
        or not prior_contract_path.is_file()
        or not log_path.is_file()
        or not pointer_path.is_file()
    ):
        raise ValueError("prior failed panel run identity mismatch")
    failed_result = _load_object(failed_result_path)
    if (
        failed_result.get("schema_version")
        != "intraday-formal-interval-resume-result-v1"
        or failed_result.get("status") != "failed"
        or failed_result.get("partial_artifacts_preserved") is not True
    ):
        raise ValueError("prior failed panel result identity mismatch")
    guard_path = Path(
        pointer_path.read_text(encoding="utf-8").strip()
    ).expanduser().resolve()
    guard_root = (output_root / "reports" / "guard").resolve()
    if (
        not guard_path.is_file()
        or guard_path.parent != guard_root
        or guard_path.name.startswith("interval_panel_labels_") is False
    ):
        raise ValueError("prior panel guard path identity mismatch")
    guard = _load_object(guard_path)
    argv = guard.get("argv")
    if (
        not isinstance(argv, list)
        or "scripts/run_formal_panel.py" not in argv
        or "--build-labels" not in argv
        or "--resume" not in argv
        or _argv_value(argv, "--output-root") != str(output_root)
        or _argv_value(argv, "--interval-contract")
        != str(continuation_root / "INTERVAL_CONTRACT.json")
        or _argv_value(argv, "--evaluation-id") != evaluation_id
        or not _guard_has_no_resource_failure(guard)
    ):
        raise ValueError("prior panel guard command/resource identity mismatch")

    log_lines = log_path.read_text(
        encoding="utf-8", errors="strict"
    ).splitlines()
    summaries = [
        match
        for line in log_lines
        if (match := PANEL_FAILURE_SUMMARY_RE.fullmatch(line))
    ]
    failed_dates = [
        match.group(1)
        for line in log_lines
        if (match := PANEL_FAILED_DATE_RE.fullmatch(line))
    ]
    label_failures = [
        match
        for line in log_lines
        if (match := label_failure_re.fullmatch(line))
    ]
    if (
        len(summaries) != 1
        or len(failed_dates) != 1
        or len(label_failures) != 1
    ):
        raise ValueError("prior panel failure log is not uniquely attributable")
    summary = summaries[0]
    date_count, processed, skipped, failed = (
        int(summary.group(index)) for index in range(1, 5)
    )
    failure_day = label_failures[0].group(1)
    failure_code = label_failures[0].group(2)
    if (
        failed != 1
        or processed + skipped + failed != date_count
        or failed_dates != [failure_day]
        or _argv_value(argv, "--start") > failure_day
        or _argv_value(argv, "--end") < failure_day
    ):
        raise ValueError("prior panel failure summary identity mismatch")

    scheduler_failure_path = (
        output_root
        / "formal_multiwindow"
        / "formal_multiwindow_runner_v2"
        / "scheduler"
        / (
            f"scheduler_{_argv_value(argv, '--start')}_"
            f"{_argv_value(argv, '--end')}.failures.jsonl"
        )
    )
    if not scheduler_failure_path.is_file():
        raise ValueError("prior panel scheduler failure evidence is missing")
    scheduler_failures = [
        json.loads(line)
        for line in scheduler_failure_path.read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    ]
    if (
        len(scheduler_failures) != 1
        or scheduler_failures[0].get("schema_version")
        != "consumer-failure-event-v1"
        or scheduler_failures[0].get("date") != failure_day
        or scheduler_failures[0].get("code") != failure_code
        or scheduler_failures[0].get("consumer")
        != f"intraday_label_{label_family_id}"
        or scheduler_failures[0].get("exception_type") != "AttributeError"
        or scheduler_failures[0].get("exception_message")
        != "Can only use .dt accessor with datetimelike values"
    ):
        raise ValueError("prior panel scheduler failure identity mismatch")

    label_spec = specs.label_families[label_family_id]
    if not isinstance(label_spec, IntradayLabelSpec):
        raise ValueError("intraday label spec identity mismatch")
    intervals = (
        (None, f"{failure_day} {label_spec.anchor_time.isoformat()}"),
        (
            f"{failure_day} "
            f"{label_spec.target_start_inclusive.isoformat()}",
            f"{failure_day} "
            f"{label_spec.target_end_exclusive.isoformat()}",
        ),
    )
    trade_rows = int(
        (label_trade_query_runner or _default_label_trade_query)(
            failure_day,
            failure_code,
            intervals,
        )
    )
    if trade_rows != 0:
        raise ValueError(
            "prior panel label failure is not explained by absent trade input"
        )
    failure_declaration = {
        "date": failure_day,
        "reason": "intraday_label_trade_input_absent",
        "code": failure_code,
        "label_family_id": label_family_id,
        "trade_rows": 0,
        "query_data_time_intervals": [
            {
                "start_inclusive": start,
                "end_exclusive": end,
            }
            for start, end in intervals
        ],
        "business_label_code_modified": False,
    }
    evidence = {
        "run_id": run_id,
        "run_root": str(run_root),
        "output_root": str(output_root),
        "continuation_root": str(continuation_root),
        "failed_result": {
            "path": str(failed_result_path),
            "sha256": _sha256(failed_result_path),
        },
        "interval_contract": {
            "path": str(prior_contract_path),
            "sha256": _sha256(prior_contract_path),
        },
        "panel_log": {
            "path": str(log_path),
            "sha256": _sha256(log_path),
        },
        "guard_pointer": {
            "path": str(pointer_path),
            "sha256": _sha256(pointer_path),
        },
        "guard_manifest": {
            "path": str(guard_path),
            "sha256": _sha256(guard_path),
            "git_revision": str(guard.get("git_revision", "")),
        },
        "scheduler_failures": {
            "path": str(scheduler_failure_path),
            "sha256": _sha256(scheduler_failure_path),
        },
        "summary": {
            "dates": date_count,
            "processed": processed,
            "skipped": skipped,
            "failed": failed,
            "failed_date": failure_day,
            "failed_code": failure_code,
        },
        "label_input_audit": failure_declaration,
        "resource_failure": False,
        "watchdog_triggered": False,
    }
    return failure_declaration, evidence


def audit(
    *,
    config: str | Path,
    requested_start: str,
    requested_end: str,
    accepted_end: str,
    accepted_quote_audit: str | Path,
    stock_day_absence_evidence: str | Path | None = None,
    business_revision: str = "",
    execution_revision: str = "",
    frozen_historical_baseline_manifest: str | Path,
    evaluation_mode: str = "strict_prior_day",
    calibration_exclude_start: str = CALIBRATION_EXCLUSION_START,
    calibration_exclude_end: str = CALIBRATION_EXCLUSION_END,
    prior_readiness_evidence: str | Path | None = None,
    evaluation_config: str | Path | None = None,
    prior_failed_panel_run_root: str | Path | None = None,
    query_runner=None,
    label_trade_query_runner: LabelTradeQueryRunner | None = None,
) -> dict[str, object]:
    config_path = Path(config).expanduser().resolve()
    quote_path = Path(accepted_quote_audit).expanduser().resolve()
    baseline_manifest_path = (
        Path(frozen_historical_baseline_manifest).expanduser().resolve()
    )
    evaluation_path = (
        None
        if evaluation_config is None
        else Path(evaluation_config).expanduser().resolve()
    )
    evaluation_identity: dict[str, str] | None = None
    if evaluation_path is not None:
        specs = load_formal_evaluation_specs(evaluation_path)
        if len(specs.evaluations) != 1:
            raise ValueError("panel readiness requires one intraday evaluation")
        binding = specs.evaluations[0]
        window = specs.factor_windows[binding.factor_window_id]
        evaluation_identity = {
            "evaluation_id": binding.evaluation_id,
            "window_id": window.window_id,
            "window_token": window.output_token,
            "label_family_id": binding.label_family_id,
        }
    quote = _load_object(quote_path)
    absence_records: dict[tuple[str, str], dict[str, object]] = {}
    absence_evidence: dict[str, object] | None = None
    if stock_day_absence_evidence is not None:
        absence_path = Path(
            stock_day_absence_evidence
        ).expanduser().resolve()
        absence_records, absence_evidence = _load_stock_day_absences(
            absence_path,
            quote_path=quote_path,
            requested_start=requested_start,
            requested_end=requested_end,
            business_revision=business_revision,
            execution_revision=execution_revision,
        )
    frozen_baseline = _load_frozen_historical_baseline(
        baseline_manifest_path
    )
    cfg = load_config(config_path)
    dates = tuple(
        load_formal_dates(
            cfg,
            start_date=requested_start,
            end_date=requested_end,
        )
    )
    fixed_history = evaluation_mode == FIXED_HISTORY_EVALUATION_MODE
    if evaluation_mode not in {"strict_prior_day", FIXED_HISTORY_EVALUATION_MODE}:
        raise ValueError("unsupported panel-readiness evaluation mode")
    if fixed_history and (
        calibration_exclude_start != CALIBRATION_EXCLUSION_START
        or calibration_exclude_end != CALIBRATION_EXCLUSION_END
    ):
        raise ValueError("fixed-history calibration exclusion mismatch")
    if not dates or accepted_end not in dates:
        raise ValueError("accepted panel cutoff is absent from the trading calendar")
    data_complete_prefix = tuple(day for day in dates if day <= accepted_end)
    rejected_tail = tuple(day for day in dates if day > accepted_end)
    if not fixed_history and not rejected_tail:
        raise ValueError("panel readiness evidence requires a rejected trading tail")
    if (
        quote.get("schema_version") != QUOTE_AUDIT_SCHEMA_VERSION
        or quote.get("status")
        not in {"passed", "diagnostic_failures_observed"}
        or quote.get("start") != data_complete_prefix[0]
        or quote.get("end") != data_complete_prefix[-1]
        or int(quote.get("date_count", -1)) != len(data_complete_prefix)
        or quote.get("formal_gate_modified") is not False
        or quote.get("catalog_modified") is not False
    ):
        raise ValueError("accepted quote-tick audit identity mismatch")
    quote_failures = quote.get("failed_dates", {})
    if not isinstance(quote_failures, Mapping) or int(
        quote.get("failed_date_count", -1)
    ) != len(quote_failures):
        raise ValueError("quote-tick audit failure inventory mismatch")
    prefix_failures: list[dict[str, object]] = []
    for day, declaration in sorted(quote_failures.items()):
        if day not in data_complete_prefix or not isinstance(
            declaration, Mapping
        ):
            raise ValueError("quote-tick failure date is outside accepted prefix")
        failures = declaration.get("failures")
        unresolved = declaration.get("unresolved_identities")
        unresolved_count = int(
            declaration.get("exemption_unresolved_count", -1)
        )
        if (
            not isinstance(failures, list)
            or not failures
            or any(not isinstance(value, str) or not value for value in failures)
            or len(set(failures)) != len(failures)
            or not isinstance(unresolved, list)
            or unresolved_count != len(unresolved)
            or ("exemption_unresolved" in failures) != bool(unresolved)
        ):
            raise ValueError("quote-tick failure declaration is invalid")
        if failures == ["exemption_unresolved"]:
            prefix_failures.append(
                {
                    "date": day,
                    "reason": "formal_panel_quote_tick_exemption_unresolved",
                    "unresolved_identities": unresolved,
                }
            )
        else:
            prefix_failures.append(
                {
                    "date": day,
                    "reason": "formal_panel_quote_tick_validation_failure",
                    "failures": failures,
                    "exemption_unresolved_count": unresolved_count,
                    "unresolved_identities": unresolved,
                }
            )
    prior_readiness: dict[str, object] | None = None
    inherited_failures: list[dict[str, object]] = []
    prior_readiness_end = ""
    if prior_readiness_evidence is not None:
        if not fixed_history:
            raise ValueError(
                "prior readiness evidence is only valid for fixed history"
            )
        prior_readiness_path = Path(
            prior_readiness_evidence
        ).expanduser().resolve()
        (
            inherited_failures,
            prior_readiness,
            prior_readiness_end,
        ) = _load_prior_readiness(
            prior_readiness_path,
            current_dates=dates,
            requested_end=requested_end,
        )
    baseline_cutoff = str(
        frozen_baseline["activity"]["strict_prior_cutoff"]
    )
    baseline_failures = (
        []
        if fixed_history
        else [
            {
                "date": day,
                "reason": "frozen_historical_baseline_not_strictly_prior",
                "strict_prior_cutoff": baseline_cutoff,
                "constraint": "version_date < current_date",
            }
            for day in data_complete_prefix
            if day <= baseline_cutoff
        ]
    )
    calibration_failures = (
        [
            {
                "date": day,
                "reason": CALIBRATION_EXCLUSION_REASON,
            }
            for day in dates
            if calibration_exclude_start <= day <= calibration_exclude_end
        ]
        if fixed_history
        else []
    )
    prior_panel_failure: dict[str, object] | None = None
    label_input_failures: list[dict[str, object]] = []
    if prior_failed_panel_run_root is not None:
        if evaluation_path is None or not evaluation_path.is_file():
            raise ValueError(
                "evaluation config is required for prior panel failure audit"
            )
        failure, prior_panel_failure = _prior_failed_panel_evidence(
            prior_run_root=Path(prior_failed_panel_run_root),
            evaluation_config=evaluation_path,
            label_trade_query_runner=label_trade_query_runner,
        )
        if str(failure["date"]) not in data_complete_prefix:
            raise ValueError(
                "prior panel label failure is outside accepted data prefix"
            )
        label_input_failures.append(failure)

    absence_dates = {day for day, _code in absence_records}
    daily_bar_check_dates = (
        tuple(
            day
            for day in data_complete_prefix
            if (
                not prior_readiness_end
                or day > prior_readiness_end
                or day in absence_dates
            )
        )
        if fixed_history
        else rejected_tail
    )
    days = pd.DataFrame(columns=["date", "code"])
    bars = pd.DataFrame(columns=["code", "date"])
    sql = ""
    if daily_bar_check_dates:
        days = load_formal_universe(cfg, daily_bar_check_dates).copy()
        days["date"] = pd.to_datetime(
            days["date"], errors="raise"
        ).dt.date.astype(str)
        days["code"] = _canonical_code(days["code"])
        if days.duplicated(["date", "code"]).any():
            raise ValueError("duplicate panel-readiness universe identity")

        sql = l1_io.sql_daily_bar(
            start=daily_bar_check_dates[0],
            end=daily_bar_check_dates[-1],
        )
        bars = (query_runner or l1_io.run_l1_query)(sql).copy()
        required = {"order_book_id", "date"}
        if not required.issubset(bars.columns):
            raise ValueError("panel-readiness daily_bar schema mismatch")
        bars = bars.rename(columns={"order_book_id": "code"})
        bars["date"] = pd.to_datetime(
            bars["date"], errors="raise"
        ).dt.date.astype(str)
        bars["code"] = _canonical_code(bars["code"])
        if bars.duplicated(["date", "code"]).any():
            raise ValueError("duplicate panel-readiness daily_bar identity")

        requested_codes = set(days["code"])
        bars = bars.loc[
            bars["code"].isin(requested_codes)
            & bars["date"].between(
                daily_bar_check_dates[0], daily_bar_check_dates[-1]
            )
        ].copy()
    tail_failures: list[dict[str, object]] = []
    used_absence_identities: set[tuple[str, str]] = set()
    accepted_absences: list[dict[str, str]] = []
    for target in daily_bar_check_dates:
        target_universe = days.loc[days["date"].eq(target)].copy()
        expected_codes = set(target_universe["code"])
        observed_codes = set(
            bars.loc[bars["date"].eq(target), "code"].astype(str)
        )
        missing = sorted(expected_codes - observed_codes)
        extra = sorted(observed_codes - expected_codes)
        if "de_listed_date" not in target_universe.columns:
            target_universe["de_listed_date"] = pd.NaT
        target_universe["de_listed_date"] = pd.to_datetime(
            target_universe["de_listed_date"],
            errors="coerce",
        ).dt.date.astype("string")
        resolved_missing = sorted(
            str(row.code)
            for row in target_universe.itertuples(index=False)
            if str(row.code) in missing
            and str(row.de_listed_date) == target
        )
        evidence_resolved = sorted(
            code
            for code in missing
            if (target, code) in absence_records
        )
        for code in evidence_resolved:
            used_absence_identities.add((target, code))
            accepted_absences.append(
                {
                    "date": target,
                    "code": code,
                    "reason": "suspended_no_l1_events",
                }
            )
        resolved_missing = sorted(
            set(resolved_missing).union(evidence_resolved)
        )
        unresolved_missing = sorted(set(missing) - set(resolved_missing))
        if not unresolved_missing and not extra and not fixed_history:
            raise ValueError(
                f"accepted panel cutoff is not latest: {target} passes "
                "the target daily-bar universe check"
            )
        if unresolved_missing or extra or not fixed_history:
            tail_failures.append(
                {
                    "date": target,
                    "reason": (
                        "formal_panel_target_daily_bar_universe_mismatch"
                    ),
                    "missing": missing,
                    "resolved_missing": resolved_missing,
                    "unresolved_missing": unresolved_missing,
                    "extra": extra,
                }
            )
    if set(absence_records) != used_absence_identities:
        unused = sorted(set(absence_records) - used_absence_identities)
        raise ValueError(
            f"stock-day absence evidence was not required: {unused}"
        )
    inherited_failures = [
        failure
        for failure in inherited_failures
        if not (
            failure.get("reason")
            == "formal_panel_target_daily_bar_universe_mismatch"
            and not failure.get("extra")
            and bool(failure.get("unresolved_missing"))
            and all(
                (str(failure.get("date", "")), str(code))
                in used_absence_identities
                for code in failure.get("unresolved_missing", [])
            )
        )
    ]
    incomplete_failures = (
        [
            {"date": day, "reason": "latest_data_incomplete"}
            for day in rejected_tail
        ]
        if fixed_history
        else []
    )
    failures = _merge_failures(
        [
            *prefix_failures,
            *baseline_failures,
            *calibration_failures,
            *inherited_failures,
            *label_input_failures,
            *tail_failures,
            *incomplete_failures,
        ]
    )
    excluded_dates = {str(value["date"]) for value in failures}
    accepted = tuple(day for day in dates if day not in excluded_dates)
    if not accepted or (not fixed_history and accepted[0] <= baseline_cutoff):
        raise ValueError("no causally valid interval remains after baseline gate")

    payload: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "status": "accepted_dates_with_rejections",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "evaluation_mode": evaluation_mode,
        "requested_start": requested_start,
        "requested_end": requested_end,
        "actual_start": accepted[0],
        "latest_panel_ready_date": accepted[-1],
        "accepted_trading_dates": list(accepted),
        "accepted_trading_dates_sha256": dates_sha256(accepted),
        "accepted_trading_date_count": len(accepted),
        "data_complete_prefix_date_count": len(data_complete_prefix),
        "data_complete_prefix_dates_sha256": dates_sha256(
            data_complete_prefix
        ),
        "excluded_trading_date_count": len(failures),
        "excluded_trading_dates": failures,
        "accepted_quote_tick_audit": {
            "path": str(quote_path),
            "sha256": _sha256(quote_path),
        },
        "frozen_historical_baseline": frozen_baseline,
        "config": {
            "path": str(config_path),
            "sha256": _sha256(config_path),
        },
        "daily_bar_query": {
            "source": "DorisL1.daily_bar",
            "sql_sha256": hashlib.sha256(sql.encode("utf-8")).hexdigest(),
            "row_count": int(len(bars)),
            "start": (
                daily_bar_check_dates[0] if daily_bar_check_dates else None
            ),
            "end": (
                daily_bar_check_dates[-1] if daily_bar_check_dates else None
            ),
        },
        "formal_gate_modified": False,
        "business_semantics_changed": False,
    }
    if evaluation_identity is not None:
        payload["evaluation_identity"] = evaluation_identity
        payload["evaluation_config"] = {
            "path": str(evaluation_path),
            "sha256": _sha256(evaluation_path),
        }
    if prior_panel_failure is not None:
        payload["prior_failed_panel_retry"] = prior_panel_failure
    if fixed_history:
        payload["calibration_exclusion"] = {
            "start": calibration_exclude_start,
            "end": calibration_exclude_end,
            "reason": CALIBRATION_EXCLUSION_REASON,
        }
        if prior_readiness is not None:
            payload["prior_readiness_evidence"] = prior_readiness
        if absence_evidence is not None:
            payload["accepted_stock_day_absences"] = {
                **absence_evidence,
                "identities": sorted(
                    accepted_absences,
                    key=lambda value: (value["date"], value["code"]),
                ),
            }
    return payload


def _write(payload: Mapping[str, object], path: Path) -> None:
    target = path.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--requested-start", default="2026-01-01")
    parser.add_argument("--requested-end", required=True)
    parser.add_argument("--accepted-end", required=True)
    parser.add_argument(
        "--evaluation-mode",
        choices=("strict_prior_day", FIXED_HISTORY_EVALUATION_MODE),
        default="strict_prior_day",
    )
    parser.add_argument(
        "--calibration-exclude-start",
        default=CALIBRATION_EXCLUSION_START,
    )
    parser.add_argument(
        "--calibration-exclude-end",
        default=CALIBRATION_EXCLUSION_END,
    )
    parser.add_argument("--prior-readiness-evidence", type=Path)
    parser.add_argument("--accepted-quote-audit", type=Path, required=True)
    parser.add_argument("--stock-day-absence-evidence", type=Path)
    parser.add_argument("--business-revision", default="")
    parser.add_argument("--execution-revision", default="")
    parser.add_argument(
        "--frozen-historical-baseline-manifest",
        type=Path,
        required=True,
    )
    parser.add_argument("--evaluation-config", type=Path, required=True)
    parser.add_argument("--prior-failed-panel-run-root", type=Path)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = audit(
        config=args.config,
        requested_start=args.requested_start,
        requested_end=args.requested_end,
        accepted_end=args.accepted_end,
        accepted_quote_audit=args.accepted_quote_audit,
        stock_day_absence_evidence=args.stock_day_absence_evidence,
        business_revision=args.business_revision,
        execution_revision=args.execution_revision,
        frozen_historical_baseline_manifest=(
            args.frozen_historical_baseline_manifest
        ),
        evaluation_mode=args.evaluation_mode,
        calibration_exclude_start=args.calibration_exclude_start,
        calibration_exclude_end=args.calibration_exclude_end,
        prior_readiness_evidence=args.prior_readiness_evidence,
        evaluation_config=args.evaluation_config,
        prior_failed_panel_run_root=args.prior_failed_panel_run_root,
    )
    _write(payload, args.json_output)
    print(
        json.dumps(
            {
                "path": str(args.json_output.expanduser().resolve()),
                "latest_panel_ready_date": payload[
                    "latest_panel_ready_date"
                ],
                "excluded_trading_date_count": payload[
                    "excluded_trading_date_count"
                ],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
