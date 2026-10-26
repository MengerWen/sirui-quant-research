"""D4: retain the registered unavailable stock-day with explicit NaN outputs."""
from functools import lru_cache

import numpy as np
import pandas as pd

from .formal_calibration_source_gaps import (
    IDENTITY_FIELDS, bundle_source_registry, classify_source_failure,
    load_source_gap_registry, match_source_gap, registered_source_candidate,
)

REASON = "registered_source_gap"


def production_source_registry(runtime):
    from .formal_runtime_corrected344 import T1_RUNTIME_SCHEMA, scope_identity
    if runtime.get("schema_version") != T1_RUNTIME_SCHEMA:
        return None
    if runtime.get("feature_scope_identity") != scope_identity(method_version=3):
        raise ValueError("registered production gaps require the frozen v3 runtime scope")
    return bundle_source_registry(runtime["structural_calibration"])


def registered_input_gap(item, registry, replay_options):
    """Reproduce the exact failure only for a registered candidate, entirely in RAM."""
    if not registered_source_candidate(registry, item.date, item.code):
        return None
    from snapshot.events import build_event_stream
    from snapshot.replay.szse import ReplayPlan
    from snapshot.replay.options import validate_replay_events, validate_replay_plan
    from .event_windows import canonicalize_event_block
    from .formal_evaluation_specs import load_formal_evaluation_specs
    from .formal_calibration_lineage import REPO
    window = load_formal_evaluation_specs(REPO / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml").factor_windows["open5m_v1"]
    options = replay_options.resolve(is_sse=False)
    block = canonicalize_event_block(build_event_stream(item.order, item.trade, item.cancel), window_spec=window)
    try:
        validate_replay_events(options, block.frame)
        plan = ReplayPlan.from_events(block.frame, cutoff=pd.Timestamp(item.date + " 09:35:00"),
            cancel_classification=options.cancel_classification, terminal_closure=options.terminal_closure)
        validate_replay_plan(options, plan, events=block.frame)
    except ValueError as error:
        return classify_source_failure(item, error, registry)
    raise ValueError("registered source-gap candidate no longer reproduces its source failure")


@lru_cache(maxsize=4)
def _registry(digest):
    from .formal_calibration_lineage import REPO
    return load_source_gap_registry(REPO / "因子/algobench/configs/open5m_calibration_source_gaps_v1.json", digest)


def validate_gap_proofs(gaps, day):
    codes = set()
    for row in gaps:
        if row.get("date") != day or row.get("code") in codes:
            raise ValueError("registered source-gap date or unique stock identity differs")
        registry = _registry(row.get("registry_sha256"))
        if match_source_gap(registry, **{key: row.get(key) for key in IDENTITY_FIELDS}) != row:
            raise ValueError("registered source-gap proof differs from its frozen source registry")
        codes.add(row["code"])
    return codes


def validate_gap_rows(frame, columns, gaps, day):
    codes = validate_gap_proofs(gaps, day)
    selected = frame["code"].isin(codes)
    rows = frame.loc[selected]
    if (set(rows.code) != codes or len(rows) != len(codes) or not rows.date.eq(day).all()
            or not np.isnan(rows[list(columns)].to_numpy(float)).all()):
        raise ValueError("registered source-gap factors must be complete NaN stock-day rows")
    return codes


def validate_gap_audit(audit, codes):
    if not codes:
        return
    rows = audit.loc[audit.code.isin(codes)]
    measures = [column for column in audit if column not in ("date", "code", "availability_reason")]
    if (set(rows.code) != codes or len(rows) != len(codes)
            or "availability_reason" not in rows or not rows.availability_reason.eq(REASON).all()
            or not rows[measures].isna().all().all()):
        raise ValueError("registered source-gap diagnostics must retain unknown measures and the explicit reason")


def unavailable_result(day, code, columns, diagnostic_template, proof, input_rows):
    """Use the normal schema while retaining unknown denominators as NaN."""
    row = dict(date=day, code=code, **dict.fromkeys(columns, float("nan")))
    audit = {name: float("nan") for name in diagnostic_template if name not in ("date", "code")}
    audit.update(date=day, code=code, availability_reason=REASON)
    return row, audit, dict(code=code, input_rows=input_rows, missing_reason=REASON, registered_source_gap=proof)
