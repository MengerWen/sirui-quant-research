"""Shared source identities and observed replay contracts for calibration."""
from functools import lru_cache
from pathlib import Path

from .artifact_io import sha256
from .formal_model328_manifest import content_hash
from .replay_options import DEFAULT_REPLAY_OPTIONS

REPO = Path(__file__).resolve().parents[4]


@lru_cache(maxsize=1)
def scientific_code_identity():
    files = []
    for relative in ("因子/algobench/src/algobench", "因子/lowlat/src/lowlat", "lv2_snapshot_workspace/src/snapshot"):
        root = REPO / relative
        files.extend(path for path in root.rglob("*.py") if "ml" not in path.relative_to(root).parts)
    files.extend(REPO / "scripts" / name for name in (
        "calibrate_kernel_scales.py", "run_open5m_kernel_calibration_szse_history.py",
        "build_open5m_kernel_calibration_result.py", "run_open5m_real_data_calibration.py",
        "run_open5m_selected_date_calibration.py", "build_open5m_selected_date_calibration_result.py",
        "calibrate_open5m_f40_stages.py", "build_open5m_runtime_parameters.py"))
    sources = {path.relative_to(REPO).as_posix(): sha256(path) for path in sorted(set(files))}
    result = dict(schema_version="open5m-calibration-scientific-code-v1", files=sources)
    return {**result, "content_sha256": content_hash(result)}


def observed_replay_lineage(frame, *, source_scenario=None):
    attrs = frame.attrs
    expected = DEFAULT_REPLAY_OPTIONS.resolve(is_sse=False)
    if source_scenario is not None:
        from .replay_options import ReplayOptions, CORRECTED_REPLAY
        expected = ReplayOptions(CORRECTED_REPLAY, True, source_scenario)
    if (attrs.get("replay_options") != expected.metadata()
            or attrs.get("trade_price_source") != "execution-v1"):
        raise ValueError("calibration worker did not execute current replay contract")
    result = dict(replay_options=DEFAULT_REPLAY_OPTIONS.metadata(), resolved_replay_options=dict(attrs["replay_options"]),
                trade_price_source=attrs["trade_price_source"],
                evidence_window="[09:30:00,09:35:00)",
                scientific_code_sha256=scientific_code_identity()["content_sha256"])
    if source_scenario is not None:
        result.update(source_scenario=source_scenario, source_label_status='undetermined')
    if 'szse_cancel_classification_diagnostics' in attrs:
        result['cancel_classification_diagnostics'] = dict(attrs['szse_cancel_classification_diagnostics'])
    if expected.terminal_closure is not None:
        result['terminal_closure_diagnostics'] = dict(contract=expected.terminal_closure,
            terminal_price_closed=int(attrs.get('szse_closure_diagnostics', {}).get('terminal_price_closed', 0)))
    return result


def reduce_worker_replay_lineages(rows, *, feature_scope_identity, active_groups=None):
    ordered = sorted(rows, key=lambda row: row["code"])
    codes = [row["code"] for row in ordered]
    if len(set(codes)) != len(codes):
        raise ValueError("calibration worker lineage has duplicate codes")
    science = scientific_code_identity()["content_sha256"]
    observed, absent = [], []
    for row in ordered:
        if row.get("scientific_code_sha256") != science or row.get("feature_scope_identity") != feature_scope_identity:
            raise ValueError("calibration worker scientific code or feature scope differs")
        if row.get("status") == "no_evidence":
            absent.append(row["code"])
            continue
        if (row.get("replay_options") != DEFAULT_REPLAY_OPTIONS.metadata()
                or row.get("resolved_replay_options") != DEFAULT_REPLAY_OPTIONS.resolve(is_sse=False).metadata()
                or row.get("trade_price_source") != "execution-v1"
                or row.get("evidence_window") != "[09:30:00,09:35:00)"
                or (active_groups is not None and row.get("active_groups") != list(active_groups))):
            raise ValueError("worker current replay calibration provenance differs")
        observed.append(row["code"])
    result = dict(worker_count=len(ordered), observed_worker_count=len(observed),
        no_evidence_codes=absent, worker_codes_sha256=content_hash(codes),
        worker_lineage_sha256=content_hash(ordered), scientific_code_sha256=science,
        feature_scope_identity=feature_scope_identity, replay_options=DEFAULT_REPLAY_OPTIONS.metadata(),
        resolved_replay_options=DEFAULT_REPLAY_OPTIONS.resolve(is_sse=False).metadata(),
        trade_price_source="execution-v1", evidence_window="[09:30:00,09:35:00)")
    if active_groups is not None:
        result["active_groups"] = list(active_groups)
    classifications = [row.get('cancel_classification_diagnostics', {}) for row in ordered if row.get('status') != 'no_evidence']
    if classifications and all(row.get('cancel_classification') == DEFAULT_REPLAY_OPTIONS.cancel_classification for row in classifications):
        result['cancel_classification_contract'] = DEFAULT_REPLAY_OPTIONS.cancel_classification
        result['rule_supported_investor_cancels'] = sum(int(row['rule_supported_investor_cancels']) for row in classifications)
    closures = [row.get('terminal_closure_diagnostics', {}) for row in ordered if row.get('status') != 'no_evidence']
    if closures and all(row.get('contract') == DEFAULT_REPLAY_OPTIONS.terminal_closure for row in closures):
        result['terminal_price_closure_contract'] = DEFAULT_REPLAY_OPTIONS.terminal_closure
        result['terminal_price_closed'] = sum(int(row['terminal_price_closed']) for row in closures)
    return result


def validate_date_replay_lineage(lineage, *, feature_scope_identity, scientific_code_sha256=None):
    if (lineage.get("feature_scope_identity") != feature_scope_identity
            or lineage.get("replay_options") != DEFAULT_REPLAY_OPTIONS.metadata()
            or lineage.get("resolved_replay_options") != DEFAULT_REPLAY_OPTIONS.resolve(is_sse=False).metadata()
            or lineage.get("trade_price_source") != "execution-v1"
            or lineage.get("evidence_window") != "[09:30:00,09:35:00)"
            or lineage.get("worker_count") != lineage.get("observed_worker_count", 0) + len(lineage.get("no_evidence_codes", []))
            or lineage.get("observed_worker_count", 0) <= 0
            or (scientific_code_sha256 is not None and lineage.get("scientific_code_sha256") != scientific_code_sha256)):
        raise ValueError("daily current replay calibration provenance differs")
    return lineage
