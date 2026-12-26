"""单日权重的原始分布、名单差集与独立覆盖证明。"""

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256

from . import _NEW, _OLD, _digest, _exchange_stock
from .coverage import _stock, _weights
from .day_source import encode


def _identity(symbol, doc):
    if not isinstance(symbol, str):
        return None
    if re.fullmatch(r"[0-9]{6}\.(?:X[A-Z]{3}|BJSE)", symbol) and not symbol.endswith(
        (".XSHE", ".XSHG")
    ):
        return _stock(symbol)
    try:
        stock = _exchange_stock(
            _stock(symbol), date.fromisoformat(doc["date"]), doc["code_space"]
        )
    except ValueError:
        return None
    return _OLD if stock == _NEW else stock


def _market(stock):
    if stock is None:
        return "invalid"
    return "shsz" if stock[0] in ("XSHE", "XSHG") else "other"


def _members(doc):
    if doc is None:
        return None
    names = doc["members"]
    ids = {_identity(s, doc) for s in names}
    if not ids or None in ids or len(ids) != len(names):
        return None
    return ids


def roster_check(doc, members):
    if doc is None:
        return {"scope": None, "reason": "missing_members"}
    ids = [_identity(s, doc) for s in doc["members"]]
    valid = [s for s in ids if s is not None]
    report = {
        "scope": None,
        "invalid": len(ids) - len(valid),
        "duplicates": len(valid) - len(set(valid)),
        "shsz": sum(_market(s) == "shsz" for s in valid),
        "other": sum(_market(s) == "other" for s in valid),
    }
    count = doc.get("expected_count")
    proof = doc.get("coverage_proof_sha256")
    scope = doc.get("coverage_scope")
    if members is None:
        report["reason"] = "invalid_roster"
    elif (
        scope not in ("shsz", "full_index")
        or not _digest(proof)
        or proof.lower() == str(doc.get("sha256")).lower()
    ):
        report["reason"] = "missing_independent_scope"
    elif type(count) is not int or count < 1:
        report["reason"] = "missing_expected_count"
    elif len(members) != count or (scope == "shsz" and report["other"]):
        report["reason"] = "roster_scope_mismatch"
    else:
        report["scope"] = scope
        report["proof_sha256"] = proof.lower()
    return report


def _value(row):
    try:
        value = Decimal(str(row.get("weight")))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _distribution(rows, members, proven):
    keys = {k for k, _ in rows if k is not None}
    valid_ids = sum(k is not None for k, _ in rows)
    values = [v for _, v in rows if v is not None]
    invalid = len(rows) - len(values)
    total = str(sum(values, Decimal(0)))
    duplicates = valid_ids - len(keys)
    return {
        "rows": len(rows),
        "invalid_codes": len(rows) - valid_ids,
        "duplicates": duplicates,
        "positive": sum(v > 0 for v in values),
        "negative": sum(v < 0 for v in values),
        "zero": sum(v.is_zero() for v in values),
        "invalid": invalid,
        "finite_sum": total,
        "raw_sum": None if invalid else total,
        "matched": len(keys & members) if members is not None else None,
        "missing_members": len(members - keys) if members is not None else None,
        "extra_members": len(keys - members) if members is not None else None,
        "complete": keys == members and len(keys) == len(rows)
        if proven and members is not None
        else None,
    }


def _match(members, doc, *, coverage=None):
    report = {
        "available": False,
        "snapshot": doc["date"] if doc else None,
        "full_index_complete": None,
    }
    if doc is None:
        report["reason"] = "missing_weights"
        return report
    scope = coverage.get("scope") if coverage else None
    if scope and coverage["proof_sha256"] == str(doc.get("sha256")).lower():
        scope = None
        report["coverage_conflict"] = True
    data = doc["data"]
    rows = [(_identity(r.get("order_book_id"), doc), _value(r)) for r in data]
    report.update(_distribution(rows, members, scope == "full_index"))
    report["full_index_complete"] = report.pop("complete")
    report["markets"] = {}
    for market in ("shsz", "other"):
        subset = (
            {s for s in members if _market(s) == market}
            if members is not None
            else None
        )
        proven = scope == "full_index" or (scope == "shsz" and market == "shsz")
        report["markets"][market] = _distribution(
            [(k, v) for k, v in rows if _market(k) == market], subset, proven
        )
    archived = doc.get("provider") == "archived_index_weights_ex"
    native = archived or doc.get("provider") == "index_weights_ex"
    if archived:
        report["duplicates_before_dictionary"] = None
    proof = doc.get("unit_proof_sha256")
    independent_unit = (
        _digest(proof) and proof.lower() != str(doc.get("sha256")).lower()
    )
    unit = doc.get("weight_unit")
    target = {"fraction": 1, "percent": 100}.get(unit)
    gap = (
        target - Decimal(report["raw_sum"])
        if target and not report["invalid"]
        else None
    )
    basis = doc.get("weight_unit_basis", "project_assumption" if native else "declared")
    unit_verified = bool(
        target
        and basis == "declared"
        and not archived
        and (not native or independent_unit)
    )
    report.update(
        raw_gap=str(gap) if gap is not None else None,
        sum_within_tolerance=abs(gap) <= Decimal("5e-10") * target
        if gap is not None
        else None,
        unit_verified=unit_verified,
        weight_unit=unit,
        weight_unit_basis=basis if target else "unknown",
        unsupported=report["markets"]["other"]["rows"] + report["invalid_codes"],
        nonpositive_or_invalid=len(rows) - report["positive"],
    )
    if members is None:
        report["reason"] = "missing_members"
    elif scope != "full_index":
        report["reason"] = "unproven_full_index"
    elif report["unsupported"]:
        report["reason"] = "unsupported_exchange"
    elif not report["full_index_complete"]:
        report["reason"] = "membership_mismatch"
    elif report["nonpositive_or_invalid"]:
        report["reason"] = "nonpositive_or_invalid"
    elif not unit_verified:
        report["reason"] = "unverified_weight_unit"
    else:
        try:
            weights = _weights(data, unit)
            if any(w <= 0 for _, w in weights):
                raise ValueError("weight_precision")
        except (ValueError, InvalidOperation):
            report["reason"] = "weight_sum_or_precision"
            return report
        canonical = sorted(
            (_OLD if stock == _NEW else stock, w) for stock, w in weights
        )
        report.update(
            available=True,
            weight_sha256=doc["sha256"],
            value_sha256=sha256(encode(canonical)).hexdigest(),
        )
    return report


def _day_values(doc):
    if doc is None:
        return None
    result = {}
    for row in doc["data"]:
        key = _identity(row.get("order_book_id"), doc)
        if key is None or key in result:
            return None
        result[key] = _value(row)
    return result


def compare_archive(saved, table):
    a, b = _day_values(saved), _day_values(table)
    if (
        not a
        or not b
        or None in a.values()
        or None in b.values()
        or saved["date"] != table["date"]
        or table.get("response_shape") != "dated_weight_table"
        or table.get("provider") != "index_weights_ex"
        or table.get("weight_unit") != "fraction"
    ):
        return {"reason": "missing_or_incomparable"}
    common = a.keys() & b.keys()
    extra = b.keys() - a.keys()
    delta = sum((b[k] for k in extra), Decimal(0))
    return {
        "archive_sha256": saved["sha256"],
        "range_sha256": table["sha256"],
        "common": len(common),
        "common_changed": sum(a[k] != b[k] for k in common),
        "common_zero": sum(a[k] == b[k] == 0 for k in common),
        "archive_only": len(a.keys() - b.keys()),
        "range_only": len(extra),
        "range_only_bjse": sum(k[0] == "BJSE" for k in extra),
        "range_only_positive": sum(b[k] > 0 for k in extra),
        "range_only_sum": str(delta),
        "archive_sum": str(sum(a.values())),
        "residual_to_one": str(1 - sum(a.values()) - delta),
        "zero_cause": "unverified",
    }


def june_zero_check(weights):
    """事后核对同证券跨日原值，不产生时点目标或推定名单。"""
    current = _day_values(weights.get("2025-06-16"))
    if current is None:
        return {"zero": None, "reason": "missing_or_ambiguous_weights"}
    zero = {k for k, v in current.items() if v == 0}

    def compare(doc):
        ref = _day_values(doc)
        if ref is None:
            return None
        found = [ref[k] for k in zero if k in ref]
        positive = [v for v in found if v is not None and v > 0]
        return {
            "absent": len(zero) - len(found),
            "positive": len(positive),
            "zero": sum(v == 0 for v in found),
            "invalid_or_negative": sum(v is None or v < 0 for v in found),
            "positive_raw_sum": str(sum(positive, Decimal(0))),
            "added_keys": len(current.keys() - ref.keys()),
            "removed_keys": len(ref.keys() - current.keys()),
        }

    return {
        "zero": len(zero),
        "other_market_zero": sum(_market(k) == "other" for k in zero),
        "zero_cause": "unverified",
        "gap_attribution": "unverified",
        "reference_days": {
            d: compare(weights.get(d))
            for d in ("2025-06-12", "2025-06-13", "2025-06-17")
        },
    }
