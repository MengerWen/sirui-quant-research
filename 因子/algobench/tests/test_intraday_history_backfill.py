from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys

import pandas as pd
import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

BUSINESS_REVISION = "a429f9f99b2e5a1475ea39d9529f64003461b423"
SOURCE_START = "2026-01-05"
SOURCE_END = "2026-07-31"
SOURCE_DATES = tuple(
    [
        *(day.strftime("%Y-%m-%d") for day in pd.bdate_range(SOURCE_START, periods=130)),
        SOURCE_END,
    ]
)
PURPOSE = "report_only_not_factor_selection_or_parameter_tuning"


def _load_script(name: str):
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _reference_source(tmp_path: Path) -> dict[str, Path | str]:
    run = tmp_path / "source-run"
    output = run / "algobench"
    continuation = run / "continuations" / run.name
    reference = output / "anchors" / "raw" / "reference"
    adjusted = output / "attention" / "prices" / "adjusted_daily"
    raw_file = reference / "trading_calendar" / "calendar.parquet"
    adjusted_file = adjusted / "year=2026" / "month=07" / "adjusted.parquet"
    raw_file.parent.mkdir(parents=True)
    adjusted_file.parent.mkdir(parents=True)
    raw_files: dict[str, Path] = {}
    for dataset in ("trading_calendar", "instruments", "daily_price", "st_status"):
        path = reference / dataset / f"{dataset}.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(
            {
                "date": ["2025-01-02", SOURCE_END],
                "provider": ["DorisL1", "DorisL1"],
                "fetched_at": ["2026-08-03T03:25:21Z"] * 2,
                "schema_version": ["l1-v1"] * 2,
            }
        ).to_parquet(path, index=False)
        raw_files[dataset] = path
    raw_file = raw_files["trading_calendar"]
    pd.DataFrame(
        {
            "date": ["2025-01-02", SOURCE_END],
            "provider": ["DorisL1", "DorisL1"],
            "fetched_at": ["2026-08-03T03:25:21Z"] * 2,
            "schema_version": ["attention-price-v1"] * 2,
        }
    ).to_parquet(adjusted_file, index=False)
    raw_manifest = reference / "batch_manifest.jsonl"
    adjusted_manifest = output / "attention" / "prices" / "adjusted_price_manifest.jsonl"
    raw_manifest.write_text(
        "".join(
            json.dumps(
                {
                    "dataset": dataset,
                    "batch_key": dataset,
                    "path": str(path.resolve()),
                    "content_sha256": _sha256(path),
                    "rows": 2,
                    "status": "fetched",
                    "provider": "DorisL1",
                    "schema_version": "l1-v1",
                    "duplicate_primary_keys": 0,
                    "abnormal_values": 0,
                    "date_min": "2025-01-02",
                    "date_max": SOURCE_END,
                },
                sort_keys=True,
            )
            + "\n"
            for dataset, path in raw_files.items()
        ),
        encoding="utf-8",
    )
    adjusted_manifest.parent.mkdir(parents=True, exist_ok=True)
    adjusted_manifest.write_text(
        json.dumps(
            {
                "dataset": "daily_price_adjusted",
                "batch_key": "adjusted",
                "path": str(adjusted_file.resolve()),
                "content_sha256": _sha256(adjusted_file),
                "rows": 2,
                "status": "fetched",
                "provider": "DorisL1",
                "schema_version": "attention-price-v1",
                "duplicate_primary_keys": 0,
                "abnormal_values": 0,
                "date_min": "2025-01-02",
                "date_max": SOURCE_END,
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    (reference / "manifest.md").write_text("immutable\n", encoding="utf-8")
    pd.DataFrame({"ok": [True]}).to_parquet(reference / "preflight.parquet")
    validation = _write_json(
        continuation / "evidence" / "L1_REFERENCE_VALIDATION.json",
        {
            "passed": True,
            "output_root": str(output.resolve()),
            "reference_root": str(reference.resolve()),
            "adjusted_root": str(adjusted.resolve()),
            "raw_manifest": str(raw_manifest.resolve()),
            "adjusted_manifest": str(adjusted_manifest.resolve()),
            "formal_batches": 5,
            "providers": ["DorisL1"],
            "generation_count": 1,
            "generation": "2026-08-03T03:25:21+00:00",
            "issues": [],
            "datasets": {
                "trading_calendar": {
                    "batches": 1,
                    "rows": 2,
                    "date_min": "2025-01-02",
                    "date_max": SOURCE_END,
                },
                "daily_price": {
                    "batches": 1,
                    "rows": 2,
                    "date_min": "2025-01-02",
                    "date_max": SOURCE_END,
                },
                "st_status": {
                    "batches": 1,
                    "rows": 2,
                    "date_min": "2025-01-02",
                    "date_max": SOURCE_END,
                },
                "daily_price_adjusted": {
                    "batches": 1,
                    "rows": 2,
                    "date_min": "2025-01-02",
                    "date_max": SOURCE_END,
                },
            },
        },
    )
    guard_manifest = _write_json(
        output / "reports" / "guard" / "l1.json",
        {
            "git_revision": "38d654851299190be3fb487e5017d74d1598ebeb",
            "argv": ["python", "scripts/run_l1_fetch.py", "--force"],
            "exit_code": 0,
            "termination_reason": None,
            "guard_error": None,
            "watchdog": {"triggered": False},
        },
    )
    guard_pointer = continuation / "guards" / "l1_reference.manifest_path"
    guard_pointer.parent.mkdir(parents=True)
    guard_pointer.write_text(str(guard_manifest.resolve()) + "\n", encoding="utf-8")
    stage = _write_json(
        continuation / "INTERVAL_STAGE_EVIDENCE.json",
        {
            "schema_version": "formal-intraday-interval-stage-evidence-v1",
            "status": "complete",
            "business_revision": BUSINESS_REVISION,
            "execution_revision": "38d654851299190be3fb487e5017d74d1598ebeb",
            "continuation_root": str(continuation.resolve()),
            "output_root": str(output.resolve()),
            "stages": {
                "l1_reference": {
                    "guard_pointer": str(guard_pointer.resolve()),
                    "guard_pointer_sha256": _sha256(guard_pointer),
                    "guard_manifest": str(guard_manifest.resolve()),
                    "guard_manifest_sha256": _sha256(guard_manifest),
                    "output_manifest": {
                        "path": str(validation.resolve()),
                        "sha256": _sha256(validation),
                        "bytes": validation.stat().st_size,
                    },
                }
            },
        },
    )
    formal = _write_json(
        output / "FORMAL_STUDY_RESULT.json",
        {
            "status": "complete",
            "business_revision": BUSINESS_REVISION,
            "revision_provenance": {
                "execution_revision": "38d654851299190be3fb487e5017d74d1598ebeb"
            },
            "execution_observability": {
                "path": str(stage.resolve()),
                "sha256": _sha256(stage),
            },
        },
    )
    final = _write_json(
        continuation / "INTRADAY_INTERVAL_RESUME_RESULT.json",
        {
            "status": "complete",
            "business_revision": BUSINESS_REVISION,
            "execution_revision": "38d654851299190be3fb487e5017d74d1598ebeb",
            "output_root": str(output.resolve()),
            "continuation_root": str(continuation.resolve()),
            "formal_result": {"path": str(formal.resolve()), "sha256": _sha256(formal)},
        },
    )
    return {
        "run": run,
        "output": output,
        "continuation": continuation,
        "raw_file": raw_file,
        "raw_manifest": raw_manifest,
        "formal": formal,
        "final": final,
    }


def test_reference_seed_verifies_source_chain_and_imports_absolute_links(tmp_path):
    module = _load_script("import_intraday_reference_seed")
    source = _reference_source(tmp_path)
    target = tmp_path / "target" / "algobench"

    verified = module.verify_reference_seed(
        source_output_root=source["output"],
        source_continuation_root=source["continuation"],
        target_output_root=target,
        expected_source_final_sha256=_sha256(source["final"]),
        expected_source_formal_sha256=_sha256(source["formal"]),
        requested_start="2025-01-02",
        requested_end=SOURCE_END,
    )
    assert verified["generation_count"] == 1
    assert verified["providers"] == ["DorisL1"]
    assert not target.exists()
    if os.name == "nt":
        pytest.skip("Windows test process lacks symlink privilege; Linux server validates links")

    imported = module.import_reference_seed(**verified["arguments"])
    assert imported["status"] == "complete"
    assert imported["publication_mode"] == "absolute_symlink_no_clobber"
    assert (target / "anchors" / "raw" / "reference").is_symlink()
    assert (target / "attention" / "prices" / "adjusted_daily").is_symlink()
    assert all(Path(row["target"]).is_absolute() for row in imported["artifacts"])


@pytest.mark.parametrize("mutation", ["missing", "hash", "escape"])
def test_reference_seed_rejects_missing_changed_or_escaped_shards(tmp_path, mutation):
    module = _load_script("import_intraday_reference_seed")
    source = _reference_source(tmp_path)
    if mutation == "missing":
        source["raw_file"].unlink()
    elif mutation == "hash":
        source["raw_file"].write_bytes(b"changed")
    else:
        lines = source["raw_manifest"].read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[0])
        record["path"] = str((tmp_path / "escaped.parquet").resolve())
        lines[0] = json.dumps(record)
        source["raw_manifest"].write_text("\n".join(lines) + "\n", encoding="utf-8")

    with pytest.raises((ValueError, FileNotFoundError), match="shard|manifest|root|missing"):
        module.verify_reference_seed(
            source_output_root=source["output"],
            source_continuation_root=source["continuation"],
            target_output_root=tmp_path / "target" / "algobench",
            expected_source_final_sha256=_sha256(source["final"]),
            expected_source_formal_sha256=_sha256(source["formal"]),
            requested_start="2025-01-02",
            requested_end=SOURCE_END,
        )


def test_reference_seed_rejects_existing_or_overlapping_target(tmp_path):
    module = _load_script("import_intraday_reference_seed")
    source = _reference_source(tmp_path)
    common = dict(
        source_output_root=source["output"],
        source_continuation_root=source["continuation"],
        expected_source_final_sha256=_sha256(source["final"]),
        expected_source_formal_sha256=_sha256(source["formal"]),
        requested_start="2025-01-02",
        requested_end=SOURCE_END,
    )
    with pytest.raises(ValueError, match="overlap"):
        module.verify_reference_seed(target_output_root=source["output"] / "child", **common)
    target = tmp_path / "target" / "algobench"
    (target / "anchors" / "raw" / "reference").mkdir(parents=True)
    with pytest.raises(FileExistsError, match="target"):
        module.verify_reference_seed(target_output_root=target, **common)


def _absence(day: str, code: str = "002898") -> dict[str, object]:
    return {
        "date": day,
        "code": code,
        "reason": "suspended_no_l1_events",
        "raw_l2": {
            table: {"row_count": 0, "query_sha256": hashlib.sha256(table.encode()).hexdigest()}
            for table in ("order", "trade", "cancel")
        },
    }


def test_compose_uses_explicit_disjoint_date_sets_and_keeps_source_absences(tmp_path):
    module = _load_script("compose_intraday_history_backfill_evidence")
    prefix_calendar = ["2025-01-02", "2025-01-03"]
    prefix_accepted = ["2025-01-02", "2025-01-03"]
    source_calendar = list(SOURCE_DATES)
    source_absences = [_absence(day) for day in SOURCE_DATES[-11:]]
    result = module.compose_history_backfill(
        prefix_calendar_dates=prefix_calendar,
        prefix_accepted_dates=prefix_accepted,
        prefix_exclusions=[],
        prefix_absences=[],
        source_calendar_dates=source_calendar,
        source_accepted_dates=source_calendar,
        source_exclusions=[],
        source_absences=source_absences,
        requested_start="2025-01-02",
        requested_end=SOURCE_END,
        source_seed_start=SOURCE_START,
        expected_source_date_count=131,
        business_revision=BUSINESS_REVISION,
        execution_revision="e" * 40,
        source_contract_sha256="a" * 64,
        expected_source_contract_sha256="a" * 64,
        source_final_sha256="b" * 64,
        expected_source_final_sha256="b" * 64,
        output_root=tmp_path / "evidence",
    )
    assert result["history_backfill"]["prefix"]["accepted_date_count"] == 2
    assert result["history_backfill"]["source_suffix"]["reused_date_count"] == 131
    assert result["history_backfill"]["unified"]["accepted_date_count"] == 133
    assert result["stock_day_absence"]["identity_count"] == 11
    assert result["panel_readiness"]["accepted_trading_dates"][:2] == prefix_accepted


def test_compose_queries_and_merges_only_new_absence_identities(tmp_path):
    module = _load_script("compose_intraday_history_backfill_evidence")
    source_absence = _absence(SOURCE_DATES[-1])
    prefix_absence = _absence("2025-01-03", "000001")
    result = module.compose_history_backfill(
        prefix_calendar_dates=["2025-01-02", "2025-01-03"],
        prefix_accepted_dates=["2025-01-02", "2025-01-03"],
        prefix_exclusions=[],
        prefix_absences=[prefix_absence],
        source_calendar_dates=list(SOURCE_DATES),
        source_accepted_dates=list(SOURCE_DATES),
        source_exclusions=[],
        source_absences=[source_absence],
        requested_start="2025-01-02",
        requested_end=SOURCE_END,
        source_seed_start=SOURCE_START,
        expected_source_date_count=131,
        business_revision=BUSINESS_REVISION,
        execution_revision="e" * 40,
        source_contract_sha256="a" * 64,
        expected_source_contract_sha256="a" * 64,
        source_final_sha256="b" * 64,
        expected_source_final_sha256="b" * 64,
        output_root=tmp_path / "evidence",
    )
    identities = result["stock_day_absence"]["identities"]
    assert [(x["date"], x["code"]) for x in identities] == [
        ("2025-01-03", "000001"),
        (SOURCE_DATES[-1], "002898"),
    ]
    assert result["stock_day_absence"]["identities_sha256"] == module.identities_sha256(identities)


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ("overlap", "overlap"),
        ("gap", "gap"),
        ("count", "131"),
        ("source_exclusion", "source exclusions"),
        ("prefix_2026", "2025"),
    ],
)
def test_compose_fails_closed_on_invalid_date_or_source_contract(tmp_path, change, match):
    module = _load_script("compose_intraday_history_backfill_evidence")
    prefix_calendar = ["2025-01-02", "2025-01-03"]
    source_calendar = list(SOURCE_DATES)
    source_accepted = list(SOURCE_DATES)
    expected_count = 131
    source_exclusions: list[dict[str, object]] = []
    expected_source_exclusions: list[dict[str, object]] = []
    if change == "overlap":
        prefix_calendar.append(SOURCE_START)
    elif change == "gap":
        source_calendar = source_calendar[1:]
    elif change == "count":
        expected_count = 130
    elif change == "source_exclusion":
        expected_source_exclusions = [{"date": SOURCE_DATES[1], "reason": "fixed"}]
    elif change == "prefix_2026":
        prefix_calendar[-1] = "2026-01-02"
    with pytest.raises(ValueError, match=match):
        module.compose_history_backfill(
            prefix_calendar_dates=prefix_calendar,
            prefix_accepted_dates=prefix_calendar,
            prefix_exclusions=[],
            prefix_absences=[],
            source_calendar_dates=source_calendar,
            source_accepted_dates=source_accepted,
            source_exclusions=source_exclusions,
            expected_source_exclusions=expected_source_exclusions,
            source_absences=[],
            requested_start="2025-01-02",
            requested_end=SOURCE_END,
            source_seed_start=SOURCE_START,
            expected_source_date_count=expected_count,
            business_revision=BUSINESS_REVISION,
            execution_revision="e" * 40,
            source_contract_sha256="a" * 64,
            expected_source_contract_sha256="a" * 64,
            source_final_sha256="b" * 64,
            expected_source_final_sha256="b" * 64,
            output_root=tmp_path / "evidence",
        )


def test_prior_end_never_skips_prefix_audit():
    module = _load_script("compose_intraday_history_backfill_evidence")
    assert module.prefix_dates_requiring_audit(
        ["2025-01-02", "2025-01-03"],
        source_dates=list(SOURCE_DATES),
        prior_end=SOURCE_END,
    ) == ["2025-01-02", "2025-01-03"]


def test_history_contract_allows_2025_start_only_with_source_completed_end(tmp_path):
    module = _load_script("intraday_interval_contract")
    payload = {
        "schema_version": module.HISTORY_BACKFILL_SCHEMA_VERSION,
        "status": "accepted",
        "evaluation_mode": "fixed_parameter_historical",
        "requested_start": "2025-01-02",
        "requested_end": SOURCE_END,
        "actual_start": "2025-01-02",
        "actual_end": SOURCE_END,
        "trading_dates": ["2025-01-02", *SOURCE_DATES],
        "source_seed_start": SOURCE_START,
        "source_seed_end": SOURCE_END,
        "source_seed_date_count": 131,
        "requested_end_mode": "source_completed_interval_end",
    }
    module.validate_history_backfill_identity(payload)
    payload["requested_end"] = "2026-08-03"
    with pytest.raises(ValueError, match="source completed end"):
        module.validate_history_backfill_identity(payload)


def test_completed_panel_suffix_contract_requires_exact_131_day_ordered_suffix():
    module = _load_script("import_intraday_interval_panel_seed")
    prefix = ["2025-12-30", "2025-12-31"]
    result = module.validate_completed_suffix_dates(
        source_dates=SOURCE_DATES,
        unified_dates=tuple([*prefix, *SOURCE_DATES]),
        source_seed_start=SOURCE_START,
        source_seed_end=SOURCE_END,
        expected_source_date_count=131,
    )
    assert result["source_position"] == "suffix"
    assert result["reused_date_count"] == 131
    with pytest.raises(ValueError, match="suffix"):
        module.validate_completed_suffix_dates(
            source_dates=SOURCE_DATES,
            unified_dates=tuple([SOURCE_DATES[0], *prefix, *SOURCE_DATES[1:]]),
            source_seed_start=SOURCE_START,
            source_seed_end=SOURCE_END,
            expected_source_date_count=131,
        )


def test_panel_summary_requires_exact_recovery_counts_and_honest_resume():
    module = _load_script("import_intraday_interval_panel_seed")
    prefix = tuple(
        [f"2025-prefix-{value:03d}" for value in range(232)]
        + ["2025-11-26"]
    )
    prefix = tuple(sorted(prefix))
    recovery = tuple(day for day in prefix if day != "2025-11-26")
    payload = module.validate_panel_resume_summary(
        summary=(
            "formal-fixed-history dates=364 segments=2 windows=1 "
            "processed=1 skipped=363 failed=0"
        ),
        prefix_dates=prefix,
        source_dates=SOURCE_DATES,
        recovery_dates=recovery,
        newly_processed_dates=("2025-11-26",),
        processed_dates=("2025-11-26",),
        skipped_dates=tuple(sorted((*recovery, *SOURCE_DATES))),
    )
    assert payload == {
        "processed": 1,
        "skipped": 363,
        "failed": 0,
        "segments": 2,
        "source_seed_date_count": 131,
        "recovery_seed_date_count": 232,
        "newly_processed_prefix_date_count": 1,
        "prefix_total_date_count": 233,
        "unified_total_date_count": 364,
    }
    with pytest.raises(ValueError, match="processed dates"):
        module.validate_panel_resume_summary(
            summary=(
                "formal-fixed-history dates=364 segments=2 windows=1 "
                "processed=1 skipped=363 failed=0"
            ),
            prefix_dates=prefix,
            source_dates=SOURCE_DATES,
            recovery_dates=recovery,
            newly_processed_dates=("2025-11-26",),
            processed_dates=(next(day for day in prefix if day != "2025-11-26"),),
            skipped_dates=tuple(sorted((*recovery, *SOURCE_DATES))),
        )


def test_report_period_metrics_keep_rank_and_pearson_separate_and_inventory_nan():
    module = _load_script("build_intraday_interval_report")
    daily = pd.DataFrame(
        {
            "date": ["2025-01-02", "2025-01-03", SOURCE_START],
            "n": [10, 10, 1],
            "rank_ic": [0.1, float("nan"), float("nan")],
            "pearson_ic": [0.2, 0.4, float("nan")],
        }
    )
    rows, inventory = module._period_factor_rows(
        record_id="factor_001",
        daily=daily,
        periods={
            "2025": ("2025-01-01", "2025-12-31"),
            "2026_through_2026-07-31": ("2026-01-01", SOURCE_END),
            "full_2025_to_2026-07-31": ("2025-01-01", SOURCE_END),
        },
        factor_non_null_by_date={
            "2025-01-02": (10, 10),
            "2025-01-03": (10, 10),
            SOURCE_START: (1, 10),
        },
        full_group_metrics={"top_minus_bottom_bps": 3.0, "bin_count": 100},
        full_period="full_2025_to_2026-07-31",
    )
    by_period = {row["period"]: row for row in rows}
    assert by_period["2025"]["mean_rank_ic"] == pytest.approx(0.1)
    assert by_period["2025"]["mean_pearson_ic"] == pytest.approx(0.3)
    assert by_period["2025"]["undefined_rank_ic_days"] == 1
    assert by_period["2026_through_2026-07-31"]["group_metric_state"] == "not_computed_for_slice"
    assert by_period["full_2025_to_2026-07-31"]["bin_count"] == 100
    undefined = [row for row in inventory if row["validity_state"] == "undefined"]
    assert {(row["correlation_type"], row["reason"]) for row in undefined} == {
        ("rank_ic", "constant_input_or_zero_variance"),
        ("rank_ic", "insufficient_observations"),
        ("pearson_ic", "insufficient_observations"),
    }


def test_open5m_report_identity_and_periods_stop_before_july():
    module = _load_script("build_intraday_interval_report")
    contract = {
        "study_id": module.OPEN5M_STUDY_ID,
        "evaluation_ids": [module.OPEN5M_EVALUATION_ID],
        "factor_window": {
            "window_id": module.OPEN5M_WINDOW_ID,
            "window_token": module.OPEN5M_WINDOW_TOKEN,
        },
        "label_family_id": module.OPEN5M_LABEL_FAMILY_ID,
        "requested_start": "2025-01-02",
        "requested_end": "2026-06-30",
        "actual_start": "2025-01-02",
        "actual_end": "2026-06-30",
        "trading_dates": ["2025-01-02", "2026-06-30"],
        "excluded_trading_dates": [],
    }

    assert module._report_identity(contract) == (
        module.OPEN5M_EVALUATION_ID,
        module.OPEN5M_WINDOW_TOKEN,
    )
    periods, full_period = module._report_periods(
        contract,
        evaluation_id=module.OPEN5M_EVALUATION_ID,
    )
    assert full_period == "full_2025-01-02_to_2026-06-30"
    assert periods[full_period] == ("2025-01-02", "2026-06-30")
    assert all(end <= "2026-06-30" for _, end in periods.values())
    assert not any("2026-07" in value for value in periods)

    contract["requested_end"] = "2026-07-01"
    with pytest.raises(ValueError, match="date ceiling"):
        module._report_identity(contract)


def test_launcher_renderer_quotes_argv_and_keeps_validate_only_passthrough(tmp_path):
    module = _load_script("render_intraday_history_backfill_launcher")
    launcher = tmp_path / "launchers" / "run.sh"
    argv_json = tmp_path / "launchers" / "run.argv.json"
    run_id = "open3m_fixed_history_20250102_20260731_20260803T120000Z_a429f9f9_eeeeeeee"
    values = module.HistoryBackfillLauncherContract(
        business_revision=BUSINESS_REVISION,
        execution_revision="e" * 40,
        server_repo_path="/repo with space",
        run_id=run_id,
        run_root=f"/output/{run_id}",
        continuation_root=f"/output/{run_id}/continuations/{run_id}",
        local_root="/scratch/run",
        source_output_root="/source/run/algobench",
        source_continuation_root="/source/run/continuations/source-run",
        recovery_run_root=(
            "/archive/open3m_fixed_history_20250102_20260731_"
            "20260803T093900Z_a429f9f9_405cfc8c"
        ),
        recovery_source_execution_revision=(
            "405cfc8c08a96b544e43badf3b5aec1ea1237bf3"
        ),
        source_runtime_handoff_root="/runtime/algobench",
        source_calibration_output_root="/calibration",
        source_calibration_run_id="open3m_five_day_kernel_calibration_20260729T192958Z_41036155",
        source_calibration_revision="41036155bc06506b37aee16f12fe21bb0b04277d",
        requested_start="2025-01-02",
        requested_end=SOURCE_END,
        source_seed_start=SOURCE_START,
        expected_source_date_count=131,
        expected_recovery_date_count=232,
    )
    payload = module.render_launcher(
        contract=values,
        launcher_script=launcher,
        launcher_argv=argv_json,
    )
    text = launcher.read_text(encoding="utf-8")
    assert text.rstrip().endswith('"$@"')
    assert "'/repo with space/scripts/run_intraday_history_backfill_server_task.sh'" in text
    for flag in module.REQUIRED_TASK_FLAGS:
        assert text.count(flag) == 1
    argv = json.loads(argv_json.read_text(encoding="utf-8"))
    assert argv["argv_sha256"] == payload["argv_sha256"]
    assert argv["argv"][-2:] == ["--expected-recovery-date-count", "232"]


def test_server_task_has_fourteen_guards_and_never_force_fetches_l1():
    text = (SCRIPTS / "run_intraday_history_backfill_server_task.sh").read_text(encoding="utf-8")
    expected = [
        "reference_seed_import",
        "reference_validation",
        "prefix_data_completeness",
        "prefix_quote_tick_audit",
        "prefix_stock_day_absence_audit",
        "prefix_panel_readiness",
        "unified_evidence",
        "runtime_handoff",
        "panel_seed_import",
        "panel_labels",
        "factor_evaluation",
        "interval_report",
        "output_validation",
        "notebooks",
    ]
    observed = [
        line.split()[1]
        for line in text.splitlines()
        if line.startswith("guarded ")
    ]
    assert observed == expected
    assert "run_l1_fetch.py --force" not in text
    assert "--source-runtime-handoff-root" in text
    assert "--validate-only" in text
