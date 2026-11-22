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
    from .formal_stock_support_native import support_execution_identity
    from .formal_kernel_fit_native import kernel_fit_build, parquet_fit_build
    fit = kernel_fit_build()
    result = dict(schema_version="open5m-calibration-scientific-code-v1", files=sources,
                  weighted_support_execution=support_execution_identity(), kernel_fit=fit[1] if fit else "python")
    parquet = parquet_fit_build()
    from snapshot.native_page_groups import page_group_build
    grouping = page_group_build()
    if grouping:
        result["gateway_page_group"] = grouping[1]
    if parquet:
        result["kernel_parquet_fit"] = parquet[1]
    return {**result, "content_sha256": content_hash(result)}


def observed_replay_lineage(frame, *, replay_options=DEFAULT_REPLAY_OPTIONS, is_sse=False):
    attrs = frame.attrs
    expected = replay_options.resolve(is_sse=is_sse)
    if (attrs.get("replay_options") != expected.metadata()
            or attrs.get("trade_price_source") != "execution-v1"):
        raise ValueError("calibration worker did not execute current replay contract")
    result = dict(replay_options=replay_options.metadata(), resolved_replay_options=dict(attrs["replay_options"]),
                trade_price_source=attrs["trade_price_source"],
                evidence_window="[09:30:00,09:35:00)",
                scientific_code_sha256=scientific_code_identity()["content_sha256"])
    if 'szse_cancel_classification_diagnostics' in attrs:
        result['cancel_classification_diagnostics'] = dict(attrs['szse_cancel_classification_diagnostics'])
    if expected.terminal_closure is not None:
        result['terminal_closure_diagnostics'] = dict(contract=expected.terminal_closure,
            terminal_price_closed=int(attrs.get('szse_closure_diagnostics', {}).get('terminal_price_closed', 0)))
    if expected.cutoff_truncation is not None:
        counts = attrs.get('cutoff_truncation_diagnostics', {})
        if counts.get('contract') != expected.cutoff_truncation:
            raise ValueError('calibration worker is missing cutoff truncation diagnostics')
        result['cutoff_truncation_diagnostics'] = dict(counts)
    return result


def reduce_worker_replay_lineages(rows, *, feature_scope_identity, active_groups=None,
                                 replay_options=DEFAULT_REPLAY_OPTIONS, source_gap_registry=None):
    ordered = sorted(rows, key=lambda row: row["code"])
    codes = [row["code"] for row in ordered]
    if len(set(codes)) != len(codes):
        raise ValueError("calibration worker lineage has duplicate codes")
    science = scientific_code_identity()["content_sha256"]
    observed, absent, gaps = [], [], []
    for row in ordered:
        if row.get("scientific_code_sha256") != science or row.get("feature_scope_identity") != feature_scope_identity:
            raise ValueError("calibration worker scientific code or feature scope differs")
        if row.get('status') == 'data_source_gap':
            from .formal_calibration_source_gaps import match_source_gap, IDENTITY_FIELDS
            gap = row.get('source_gap', {})
            certified = match_source_gap(source_gap_registry, **{k: gap.get(k) for k in IDENTITY_FIELDS})
            if certified != gap or gap.get('code') != row['code']:
                raise ValueError('worker source gap is not registered')
            gaps.append(gap)
            continue
        if row.get("status") == "no_evidence":
            absent.append(row["code"])
            continue
        if (row.get("replay_options") != replay_options.metadata()
                or row.get("resolved_replay_options") != replay_options.resolve(is_sse=False).metadata()
                or row.get("trade_price_source") != "execution-v1"
                or row.get("evidence_window") != "[09:30:00,09:35:00)"
                or (active_groups is not None and row.get("active_groups") != list(active_groups))):
            raise ValueError("worker current replay calibration provenance differs")
        observed.append(row["code"])
    result = dict(worker_count=len(ordered), observed_worker_count=len(observed),
        no_evidence_codes=absent, worker_codes_sha256=content_hash(codes),
        worker_lineage_sha256=content_hash(ordered), scientific_code_sha256=science,
        feature_scope_identity=feature_scope_identity, replay_options=replay_options.metadata(),
        resolved_replay_options=replay_options.resolve(is_sse=False).metadata(),
        trade_price_source="execution-v1", evidence_window="[09:30:00,09:35:00)")
    if active_groups is not None:
        result["active_groups"] = list(active_groups)
    if gaps:
        result.update(data_source_gap_stock_days=len(gaps), data_source_gaps=gaps,
                      source_gap_registry_sha256=source_gap_registry['sha256'])
    evidence_rows = [row for row in ordered if row.get('status') not in ('no_evidence', 'data_source_gap')]
    classifications = [row.get('cancel_classification_diagnostics', {}) for row in evidence_rows]
    if classifications and all(row.get('cancel_classification') == replay_options.cancel_classification for row in classifications):
        result['cancel_classification_contract'] = replay_options.cancel_classification
        for name in ('rule_supported_investor_cancels', 'immediate_residual_orders',
                     'immediate_residual_removed_quantity'):
            if all(name in row for row in classifications):
                result[name] = sum(int(row[name]) for row in classifications)
    closures = [row.get('terminal_closure_diagnostics', {}) for row in evidence_rows]
    if closures and all(row.get('contract') == replay_options.terminal_closure for row in closures):
        result['terminal_price_closure_contract'] = replay_options.terminal_closure
        result['terminal_price_closed'] = sum(int(row['terminal_price_closed']) for row in closures)
    if replay_options.cutoff_truncation is not None:
        truncations = [row.get('cutoff_truncation_diagnostics', {}) for row in evidence_rows]
        if any(row.get('contract') != replay_options.cutoff_truncation for row in truncations):
            raise ValueError('worker cutoff truncation contract differs')
        result['cutoff_truncation_contract'] = replay_options.cutoff_truncation
        result['cutoff_truncated_blocks'] = sum(int(row['blocks']) for row in truncations)
        result['cutoff_unpublished_quantity'] = sum(int(row['quantity']) for row in truncations)
        if result['cutoff_truncated_blocks']:
            result['cutoff_truncations'] = [dict(code=row['code'], **row['cutoff_truncation_diagnostics'])
                for row in evidence_rows if row['cutoff_truncation_diagnostics']['blocks']]
    return result


def validate_date_replay_lineage(lineage, *, feature_scope_identity, scientific_code_sha256=None,
                                 replay_options=DEFAULT_REPLAY_OPTIONS, source_gap_registry=None):
    if (lineage.get("feature_scope_identity") != feature_scope_identity
            or lineage.get("replay_options") != replay_options.metadata()
            or lineage.get("resolved_replay_options") != replay_options.resolve(is_sse=False).metadata()
            or lineage.get("trade_price_source") != "execution-v1"
            or lineage.get("evidence_window") != "[09:30:00,09:35:00)"
            or lineage.get("worker_count") != (lineage.get("observed_worker_count", 0)
                + len(lineage.get("no_evidence_codes", [])) + lineage.get('data_source_gap_stock_days', 0))
            or lineage.get("observed_worker_count", 0) <= 0
            or (scientific_code_sha256 is not None and lineage.get("scientific_code_sha256") != scientific_code_sha256)):
        raise ValueError("daily current replay calibration provenance differs")
    gaps = lineage.get('data_source_gaps', [])
    if len(gaps) != lineage.get('data_source_gap_stock_days', 0):
        raise ValueError('daily source gap coverage differs')
    if gaps:
        from .formal_calibration_source_gaps import match_source_gap, IDENTITY_FIELDS
        if source_gap_registry is None or lineage.get('source_gap_registry_sha256') != source_gap_registry['sha256']:
            raise ValueError('daily source gap registry differs')
        if any(match_source_gap(source_gap_registry, **{k: row.get(k) for k in IDENTITY_FIELDS}) != row for row in gaps):
            raise ValueError('daily source gap is not registered')
        codes = [row['code'] for row in gaps] + list(lineage.get('no_evidence_codes', []))
        if len(set(codes)) != len(codes):
            raise ValueError('daily unavailable codes overlap')
    if replay_options.cutoff_truncation is not None and (
            lineage.get('cutoff_truncation_contract') != replay_options.cutoff_truncation
            or type(lineage.get('cutoff_truncated_blocks')) is not int
            or type(lineage.get('cutoff_unpublished_quantity')) is not int
            or lineage['cutoff_truncated_blocks'] < 0 or lineage['cutoff_unpublished_quantity'] < 0):
        raise ValueError('daily cutoff truncation accounting differs')
    return lineage
