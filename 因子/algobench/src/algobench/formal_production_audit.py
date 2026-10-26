"""Additive production evidence for the registered adjacent-cluster locality gate."""
from __future__ import annotations

import math
from datetime import date
import hashlib
import json
from pathlib import Path
import re
from collections.abc import Iterable, Mapping

import numpy as np
import pandas as pd


CENSORING_FIELDS = (
    "nodes", "censored_nodes", "positive_count_numerator",
    "censored_positive_count_numerator",
)


def aggressive_censoring_counts(context, node_ids, scores, observable) -> dict:
    """Use unmasked f26 scores and the same population as the G3 method gate."""
    score = np.asarray(scores, dtype=np.float64)
    observed = np.asarray(observable, dtype=bool)
    if score.shape != (len(context.order_id),) or observed.shape != score.shape:
        raise ValueError("censoring vectors differ from the formal order population")
    nodes = pd.Index(node_ids)
    if not nodes.is_unique:
        raise ValueError("duplicate aggressive-cluster node identity")
    positions = pd.Index(context.order_id).get_indexer(nodes)
    if np.any(positions < 0):
        raise ValueError("cluster node outside formal order population")
    base = context.lifecycle_quality_mask & context.count_base_mask
    positive = base & np.isfinite(score) & (score > 0)
    return {
        "nodes": len(nodes),
        "censored_nodes": int(np.count_nonzero(~observed[positions])),
        "positive_count_numerator": float(score[positive].sum()),
        "censored_positive_count_numerator": float(score[positive & ~observed].sum()),
    }


def sum_censoring_counts(records: Iterable[Mapping]) -> dict:
    """Pool additive counts before applying the registered inclusive 10% limit."""
    rows = list(records)
    for row in rows:
        if any(name not in row for name in CENSORING_FIELDS):
            raise ValueError("incomplete aggressive-censoring evidence")
        if any(type(row[name]) is not int or row[name] < 0 for name in CENSORING_FIELDS[:2]):
            raise ValueError("censoring node counts must be nonnegative integers")
        if any(not isinstance(row[name], (int, float)) or isinstance(row[name], bool)
               or not math.isfinite(row[name]) or row[name] < 0 for name in CENSORING_FIELDS[2:]):
            raise ValueError("censoring numerators must be finite and nonnegative")
        if (row["censored_nodes"] > row["nodes"] or
                row["censored_positive_count_numerator"] > row["positive_count_numerator"]):
            raise ValueError("censored population exceeds its denominator")
    result = {name: sum(row[name] for row in rows) for name in CENSORING_FIELDS[:2]}
    result.update({name: math.fsum(row[name] for row in rows) for name in CENSORING_FIELDS[2:]})
    result["censored_node_fraction"] = result["censored_nodes"] / result["nodes"] if result["nodes"] else 0.0
    result["censored_positive_numerator_fraction"] = (
        result["censored_positive_count_numerator"] / result["positive_count_numerator"]
        if result["positive_count_numerator"] else 0.0
    )
    result["passed"] = (result["censored_node_fraction"] <= 0.10 and
                        result["censored_positive_numerator_fraction"] <= 0.10)
    return result


AUDIT_SCHEMA = "formal-production-method-audit-v1"
OBSERVATION = "strict_lt_fixed_3.11_seconds"
CURRENT_SCOPES = {
    "6614fc78927452ea9f45ab6fc7d15f7d9515cef41270a5ab6db3d1d8f9a7b784": "XSHE",
    "4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666": "XSHG",
}


def audit_market(scope):
    return CURRENT_SCOPES.get(scope.get("content_sha256"))


def _daily_document(day, market, stocks, registered_gaps):
    from .formal_model328_manifest import content_hash
    from .formal_production_source_gaps import validate_gap_proofs
    date.fromisoformat(day)
    if market not in ("XSHE", "XSHG"):
        raise ValueError("production audit market is unregistered")
    codes = [row["code"] for row in stocks]
    if codes != sorted(set(codes)) or any(not re.fullmatch(r"\d{6}", code) for code in codes):
        raise ValueError("production audit stock coverage is not unique and ordered")
    gap_codes = validate_gap_proofs(registered_gaps, day)
    observed, unavailable = [], {"registered_source_gap": [], "no_evidence": []}
    fields = {"code", "availability_reason", "special_positive_gap_edges", *CENSORING_FIELDS}
    for row in stocks:
        if set(row) != fields:
            raise ValueError("production stock audit fields differ")
        reason = row["availability_reason"]
        if reason == "available":
            count = row["special_positive_gap_edges"]
            if type(count) is not int or count < 0:
                raise ValueError("production gap edge count must be an observed nonnegative integer")
            observed.append(row)
        elif reason in unavailable:
            if any(row[name] is not None for name in (*CENSORING_FIELDS, "special_positive_gap_edges")):
                raise ValueError("unavailable stock audit measures must stay unknown")
            unavailable[reason].append(row["code"])
        else:
            raise ValueError("production stock audit availability is unregistered")
    if set(unavailable["registered_source_gap"]) != gap_codes:
        raise ValueError("production source-gap audit coverage differs")
    totals = sum_censoring_counts(observed)
    positive_edges = sum(row["special_positive_gap_edges"] for row in observed)
    result = dict(schema_version=AUDIT_SCHEMA, date=day, market=market,
        observation=OBSERVATION, message_axis="Q_equity" if market == "XSHG" else "S",
        stock_keys_sha256=content_hash(codes), stocks=stocks, registered_source_gaps=list(registered_gaps),
        observed_stock_days=len(observed), unavailable_stock_days={key: len(value) for key, value in unavailable.items()},
        censoring=totals, special_positive_gap_edges=positive_edges,
        special_gap_passed=market != "XSHG" or positive_edges == 0)
    return {**result, "content_sha256": content_hash(result)}


def daily_production_audit(manifest, *, market):
    """Read every observed stock once; retain missing measurements as unknown."""
    expected = manifest["expected_codes"]
    available, missing = set(manifest["available_codes"]), set(manifest["no_evidence_codes"])
    if (len(available) != len(manifest["available_codes"]) or len(missing) != len(manifest["no_evidence_codes"])
            or available & missing or available | missing != set(expected)):
        raise ValueError("production physical input coverage differs")
    from .formal_production_source_gaps import validate_gap_proofs
    proofs = manifest.get("registered_source_gaps", [])
    gaps = validate_gap_proofs(proofs, manifest["date"])
    telemetry = {row["code"]: row for row in manifest["stock_proxy_bank_telemetry"]}
    if (not gaps <= available or len(telemetry) != len(manifest["stock_proxy_bank_telemetry"])
            or set(telemetry) != available - gaps):
        raise ValueError("production stock telemetry coverage differs")
    stocks = []
    for code in expected:
        if code not in telemetry:
            stocks.append(dict(code=code, availability_reason="registered_source_gap" if code in gaps else "no_evidence",
                **dict.fromkeys((*CENSORING_FIELDS, "special_positive_gap_edges"))))
            continue
        row = telemetry[code]
        counts = row.get("aggressive_censoring", {})
        if (counts.get("specification_id") != "f26_adjacent_v2" or counts.get("observation") != OBSERVATION
                or counts.get("message_axis") != ("Q_equity" if market == "XSHG" else "S")):
            raise ValueError("production censoring observation or message axis differs")
        stocks.append(dict(code=code, availability_reason="available",
            special_positive_gap_edges=row.get("special_positive_gap_edges"),
            **{name: counts.get(name) for name in CENSORING_FIELDS}))
    return _daily_document(manifest["date"], market, stocks, proofs)


def validate_daily_audit(record):
    if record != _daily_document(record["date"], record["market"], record["stocks"], record["registered_source_gaps"]):
        raise ValueError("production daily audit differs from its counts or content identity")
    return record


def read_accepted_day_audit(store, day):
    """The accepted source artifact is the authoritative audit; summaries are derived."""
    receipt = store.load(day, "old")
    if receipt is None:
        raise ValueError("production method audit requires an accepted old-factor source")
    references = [row for row in receipt["artifacts"] if Path(row["path"]).name == "acceptance.json"]
    if len(references) != 1:
        raise ValueError("production source lacks one accepted audit artifact")
    reference = references[0]
    path = Path(reference["path"])
    if store.root not in path.parents:
        raise ValueError("production audit artifact escapes its run")
    if store.publisher:
        accepted, digest = store.publisher.read_json(path, with_sha256=True)
    else:
        raw = path.read_bytes()
        accepted, digest = json.loads(raw), hashlib.sha256(raw).hexdigest()
    if digest != reference["sha256"]:
        raise ValueError("production audit artifact SHA-256 differs")
    records = accepted.get("production_audits", [])
    if len(records) != 1:
        raise ValueError("production acceptance lacks one complete daily audit")
    record = validate_daily_audit(records[0])
    if (record["date"] != day or record["market"] != audit_market(store.manifest)
            or record["stock_keys_sha256"] != store.identity["stock_keys_sha256"][day]):
        raise ValueError("production daily audit scope or stock coverage differs")
    return record, {key: reference[key] for key in ("path", "sha256")}


class ProductionAuditJournal:
    """Rebuild canonical daily evidence on resume, persist each month, then stop if needed."""
    def __init__(self, store):
        self.store, self.market = store, audit_market(store.manifest)
        self.days = {}
        self.stopped = False

    def record(self, day):
        if self.market is None:
            return None
        dates = self.store.identity["canonical_dates"]
        if self.stopped or len(self.days) >= len(dates) or day != dates[len(self.days)]:
            raise ValueError("production audit dates must advance once in canonical order")
        record, reference = read_accepted_day_audit(self.store, day)
        self.days[day] = dict(date=day, acceptance=reference, daily_audit_sha256=record["content_sha256"],
            censoring=record["censoring"], observed_stock_days=record["observed_stock_days"],
            unavailable_stock_days=record["unavailable_stock_days"], special_positive_gap_edges=record["special_positive_gap_edges"])
        rows = [row for date_key, row in self.days.items() if date_key[:7] == day[:7]]
        counts = sum_censoring_counts(row["censoring"] for row in rows)
        positive_edges = sum(row["special_positive_gap_edges"] for row in rows)
        monthly = dict(schema_version="formal-production-monthly-method-audit-v1", month=day[:7], through_date=day,
            run_identity_sha256=self.store.identity_hash, market=self.market, observation=OBSERVATION,
            message_axis=record["message_axis"], days=rows, censoring=counts,
            special_positive_gap_edges=positive_edges, passed=counts["passed"] and (self.market != "XSHG" or positive_edges == 0))
        self.store.write_json(Path("production_audits") / (day[:7] + ".json"), monthly)
        if not monthly["passed"]:
            self.stopped = True
            from .formal_factor_resources import SourceFailure
            raise SourceFailure("production monthly censoring or SSE positive-gap gate failed: " + day[:7], "global_contract")
        return monthly
