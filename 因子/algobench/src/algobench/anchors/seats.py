from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd
import yaml


@dataclass(frozen=True)
class QuantSeatLists:
    manual_seats: tuple[dict[str, Any], ...]
    manual_hot_money_seats: tuple[dict[str, Any], ...]
    hot_money_candidates: tuple[dict[str, Any], ...]
    manual_names: tuple[str, ...]
    behavioral_names: tuple[str, ...]
    default_names: tuple[str, ...]
    sensitivity_union: tuple[str, ...]
    behavioral_scores: pd.DataFrame

    def to_yaml_payload(self) -> dict[str, Any]:
        warning = "" if self.manual_names else "no manually-verified quant seats; active anchor from LHB seats is DISABLED until quant_seats.yaml is populated"
        return {
            "schema_version": "seat-registry-v2",
            "as_of": pd.Timestamp.now().date().isoformat(),
            "default_policy": "manual_verified_only; candidates_never_auto_promote",
            "manual_seats": list(self.manual_seats),
            "manual_hot_money_seats": list(self.manual_hot_money_seats),
            "hot_money_candidates": list(self.hot_money_candidates),
            # Compatibility summaries; manual_seats is the authoritative registry.
            "manual_names": list(self.manual_names),
            "candidate_names": list(self.behavioral_names),
            "default_names": list(self.default_names),
            "sensitivity_union": list(self.sensitivity_union),
            "warning": warning,
            "human_todo": "Review quant_seat_scores.parquet and populate manual_seats with evidence, source, effective dates, confidence, and reviewer.",
        }


def load_manual_quant_seats(path: str | Path) -> tuple[str, ...]:
    records = load_seat_registry(path).get("manual_seats", ())
    return tuple(sorted({_record_name(record) for record in records if _record_is_formal(record)}))


def load_seat_registry(path: str | Path) -> dict[str, tuple[dict[str, Any], ...]]:
    seat_path = Path(path)
    if not seat_path.exists():
        return {"manual_seats": (), "manual_hot_money_seats": (), "hot_money_candidates": ()}
    raw = yaml.safe_load(seat_path.read_text(encoding="utf-8")) or {}
    if isinstance(raw, list):
        manual = [_legacy_record(value) for value in raw]
    elif isinstance(raw, dict):
        if "manual_seats" in raw:
            manual = [_normalize_record(item) for item in raw.get("manual_seats", []) if isinstance(item, dict)]
        else:
            manual = [_legacy_record(value) for value in raw.get("manual_names", raw.get("quant_seats", []))]
        hot = [_normalize_record(item) for item in raw.get("manual_hot_money_seats", []) if isinstance(item, dict)]
        hot_candidates = [_normalize_record(item) for item in raw.get("hot_money_candidates", []) if isinstance(item, dict)]
    else:
        manual = []
    if not isinstance(raw, dict):
        hot = []
        hot_candidates = []
    return {
        "manual_seats": tuple(record for record in manual if _record_name(record)),
        "manual_hot_money_seats": tuple(record for record in hot if _record_name(record)),
        "hot_money_candidates": tuple(record for record in hot_candidates if _record_name(record)),
    }


def build_quant_seat_lists(
    lhb_seat_detail: pd.DataFrame,
    *,
    manual_names: tuple[str, ...] = (),
    manual_seats: tuple[dict[str, Any], ...] = (),
    manual_hot_money_seats: tuple[dict[str, Any], ...] = (),
    hot_money_candidates: tuple[dict[str, Any], ...] = (),
) -> QuantSeatLists:
    scores = behavioral_quant_seat_scores(lhb_seat_detail)
    behavioral = tuple(scores.loc[scores["behavioral_quant_seat"].astype(bool), "seat_name"].astype(str))
    records = tuple(_normalize_record(item) for item in manual_seats)
    if manual_names and not records:
        records = tuple(_legacy_record(item) for item in manual_names if _clean_seat_name(item))
    manual = tuple(sorted({_record_name(item) for item in records if _record_is_formal(item)}))
    # D3 red line: an empty manual registry disables the formal branch. The
    # behavioral screen is sensitivity-only and never becomes the default.
    default = manual
    union = tuple(sorted(set(manual) | set(behavioral)))
    return QuantSeatLists(
        manual_seats=records,
        manual_hot_money_seats=tuple(_normalize_record(item) for item in manual_hot_money_seats),
        hot_money_candidates=tuple(_normalize_record(item) for item in hot_money_candidates),
        manual_names=manual,
        behavioral_names=behavioral,
        default_names=default,
        sensitivity_union=union,
        behavioral_scores=scores,
    )


def write_quant_seats(path: str | Path, seats: QuantSeatLists) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(yaml.safe_dump(seats.to_yaml_payload(), allow_unicode=True, sort_keys=False), encoding="utf-8")
    return out


def behavioral_quant_seat_scores(lhb_seat_detail: pd.DataFrame) -> pd.DataFrame:
    if lhb_seat_detail.empty or "seat_name" not in lhb_seat_detail.columns:
        return pd.DataFrame(
            columns=[
                "seat_name",
                "lhb_count",
                "stock_count",
                "balanced_bilateral_share",
                "amount_hhi",
                "quant_seat_score",
                "behavioral_quant_seat",
            ]
        )
    frame = lhb_seat_detail.copy()
    frame["seat_name"] = frame["seat_name"].map(_clean_seat_name)
    frame = frame[frame["seat_name"].ne("")]
    if frame.empty:
        return behavioral_quant_seat_scores(pd.DataFrame())
    frame["amount"] = _seat_amount(frame)
    if "lhb_type" not in frame:
        frame["lhb_type"] = ""
    grouped = frame.groupby("seat_name", dropna=False)
    rows = []
    for seat, part in grouped:
        event_keys = ["code", "date", "lhb_type"]
        events = _unique_seat_events(part)
        stock_count = int(events["code"].nunique()) if "code" in events else 0
        hhi = _amount_hhi(events["amount"]) if not events.empty else 1.0
        bilateral = _balanced_bilateral_share(events)
        rows.append(
            {
                "seat_name": seat,
                "lhb_count": int(events[event_keys].drop_duplicates().shape[0]) if not events.empty else 0,
                "stock_count": stock_count,
                "balanced_bilateral_share": float(bilateral),
                "amount_hhi": float(hhi),
            }
        )
    out = pd.DataFrame(rows)
    if out.empty:
        return behavioral_quant_seat_scores(pd.DataFrame())
    out["count_score"] = out["lhb_count"].rank(pct=True)
    out["coverage_score"] = out["stock_count"].rank(pct=True)
    out["balance_score"] = out["balanced_bilateral_share"].rank(pct=True)
    out["hhi_score"] = (1.0 - out["amount_hhi"]).rank(pct=True)
    out["quant_seat_score"] = out[["count_score", "coverage_score", "balance_score", "hhi_score"]].mean(axis=1)
    min_count = max(2, int(np.ceil(out["lhb_count"].quantile(0.95)))) if len(out) >= 5 else max(1, int(np.ceil(out["lhb_count"].quantile(0.50))))
    coverage_cut = float(out["stock_count"].quantile(0.50))
    hhi_cut = float(out["amount_hhi"].quantile(0.50))
    out["frequency_p95_threshold"] = min_count
    out["coverage_threshold"] = coverage_cut
    out["hhi_threshold"] = hhi_cut
    out["behavioral_quant_seat"] = (
        out["lhb_count"].ge(min_count)
        & out["balanced_bilateral_share"].gt(0)
        & out["stock_count"].ge(coverage_cut)
        & out["amount_hhi"].le(hhi_cut)
    )
    return out.sort_values(["behavioral_quant_seat", "quant_seat_score", "lhb_count"], ascending=[False, False, False]).reset_index(drop=True)


def _balanced_bilateral_share(frame: pd.DataFrame) -> float:
    if not {"buy_amount", "sell_amount"}.issubset(frame.columns):
        return 0.0
    both = frame["buy_amount"].gt(0) & frame["sell_amount"].gt(0)
    if not bool(both.any()):
        return 0.0
    ratio = frame.loc[both, "buy_amount"] / frame.loc[both, "sell_amount"].clip(lower=1.0)
    return float(ratio.between(0.7, 1.4).mean())


def _unique_seat_events(frame: pd.DataFrame) -> pd.DataFrame:
    if not {"code", "date", "lhb_type"}.issubset(frame.columns):
        return pd.DataFrame(columns=["code", "date", "lhb_type", "amount", "buy_amount", "sell_amount"])
    work = frame.copy()
    if "buy_value" in work:
        work["buy_amount"] = pd.to_numeric(work["buy_value"], errors="coerce").fillna(0.0).clip(lower=0.0)
    else:
        side = work.get("side", pd.Series("", index=work.index)).astype(str)
        work["buy_amount"] = work["amount"].where(side.str.contains("买|buy", case=False, regex=True), 0.0)
    if "sell_value" in work:
        work["sell_amount"] = pd.to_numeric(work["sell_value"], errors="coerce").fillna(0.0).clip(lower=0.0)
    else:
        side = work.get("side", pd.Series("", index=work.index)).astype(str)
        work["sell_amount"] = work["amount"].where(side.str.contains("卖|sell", case=False, regex=True), 0.0)
    keys = ["code", "date", "lhb_type"]
    events = work.groupby(keys, as_index=False).agg(amount=("amount", "max"), buy_amount=("buy_amount", "max"), sell_amount=("sell_amount", "max"))
    events["amount"] = events[["amount", "buy_amount", "sell_amount"]].max(axis=1)
    return events


def _seat_amount(frame: pd.DataFrame) -> pd.Series:
    candidates = []
    for col in ["amount", "买入金额", "卖出金额", "净额"]:
        if col in frame.columns:
            candidates.append(pd.to_numeric(frame[col], errors="coerce").abs())
    if not candidates:
        return pd.Series(0.0, index=frame.index)
    total = candidates[0].copy()
    for series in candidates[1:]:
        total = total.fillna(0) + series.fillna(0)
    return total.fillna(0.0)


def _amount_hhi(amounts: pd.Series) -> float:
    values = pd.to_numeric(amounts, errors="coerce").fillna(0.0).clip(lower=0.0)
    total = float(values.sum())
    if total <= 0:
        return 1.0
    shares = values / total
    return float((shares * shares).sum())


def _clean_seat_name(value: object) -> str:
    if value is None:
        return ""
    return " ".join(str(value).replace("（", "(").replace("）", ")").split())


def normalize_seat_name(value: object) -> str:
    return _clean_seat_name(value)


def _legacy_record(value: object) -> dict[str, Any]:
    name = _clean_seat_name(value)
    return {
        "raw_name": name,
        "normalized_name": name,
        "evidence": "legacy manual_names migration; evidence must be completed",
        "source": "legacy quant_seats.yaml",
        "effective_start": "",
        "effective_end": "",
        "confidence": "medium",
        "reviewer": "legacy migration",
    }


def _normalize_record(record: Mapping[str, Any] | dict[str, Any]) -> dict[str, Any]:
    raw_name = _clean_seat_name(record.get("raw_name", record.get("seat_name", record.get("normalized_name", ""))))
    normalized_name = _clean_seat_name(record.get("normalized_name", raw_name))
    return {
        "raw_name": raw_name,
        "normalized_name": normalized_name,
        "evidence": str(record.get("evidence", "")),
        "source": str(record.get("source", "")),
        "effective_start": _date_text(record.get("effective_start", "")),
        "effective_end": _date_text(record.get("effective_end", "")),
        "confidence": str(record.get("confidence", "low")).strip().lower(),
        "reviewer": str(record.get("reviewer", "")),
    }


def _record_name(record: Mapping[str, Any]) -> str:
    return _clean_seat_name(record.get("normalized_name") or record.get("raw_name"))


def _record_is_formal(record: Mapping[str, Any]) -> bool:
    return {"low": 0, "medium": 1, "high": 2}.get(str(record.get("confidence", "low")).lower(), -1) >= 1


def seat_record_active(record: Mapping[str, Any], *, seat_name: object, date: object, min_confidence: str = "medium") -> bool:
    ranks = {"low": 0, "medium": 1, "high": 2}
    if ranks.get(str(record.get("confidence", "low")).lower(), -1) < ranks[min_confidence]:
        return False
    names = {_clean_seat_name(record.get("raw_name")), _clean_seat_name(record.get("normalized_name"))}
    if _clean_seat_name(seat_name) not in names:
        return False
    when = pd.to_datetime(date, errors="coerce")
    start = pd.to_datetime(record.get("effective_start"), errors="coerce")
    end = pd.to_datetime(record.get("effective_end"), errors="coerce")
    return bool(pd.notna(when) and (pd.isna(start) or when >= start) and (pd.isna(end) or when <= end))


def _date_text(value: object) -> str:
    parsed = pd.to_datetime(value, errors="coerce")
    return parsed.date().isoformat() if pd.notna(parsed) else ""
