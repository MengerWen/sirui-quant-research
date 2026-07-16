from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd
import yaml

from ..config import BenchConfig
from ..paths import (
    anchor_build_manifest_path,
    anchor_manifest_path,
    anchor_stock_day_path,
    anchor_stock_static_path,
    anchor_thresholds_path,
    anchors_raw_path,
    event_calendar_path,
    quant_seats_path,
    quant_seat_scores_path,
)
from ..report import write_parquet
from ..universe import build_attention_universe
from .seats import QuantSeatLists, build_quant_seat_lists, load_seat_registry, seat_record_active, write_quant_seats


DAY_SCHEMA = [
    "code",
    "date",
    "listed_valid",
    "listing_age_days",
    "is_st",
    "is_margin_target",
    "is_hs300",
    "is_zz500",
    "is_zz1000",
    "core_universe",
    "forbidden_universe",
    "forbidden_reason",
    "lhb_quant_seat",
    "lhb_quant_seat_candidate",
    "lhb_quant_amount_ratio",
    "lhb_any",
    "lhb_other",
    "institutional_proxy",
    "hot_money_candidate",
    "lhb_hot_money",
    "margin_short_sell_qty",
    "margin_short_ratio",
    "margin_buy_ratio",
    "market_amount",
    "market_close",
    "market_turnover",
    "market_intraday_vol",
    "market_cap",
    "buyback_window",
    "buyback_intensity",
    "holder_reduction_window",
    "index_rebalance_in",
    "index_rebalance_out",
    "yaogu_flag",
    "limitup_streak",
    "anchor_noise",
    "anchor_noise_candidate",
    "anchor_passive",
    "anchor_active",
    "anchor_active_candidate",
]
STATIC_SCHEMA = [
    "code",
    "effective_start",
    "effective_end",
    "list_date",
    "quant_fund_ownership",
    "quant_fund_ownership_resid",
]


@dataclass(frozen=True)
class AnchorBuildResult:
    stock_day: pd.DataFrame
    stock_static: pd.DataFrame
    quant_seats: QuantSeatLists
    daily_thresholds: pd.DataFrame
    universe_counts: dict[str, int]
    warnings: tuple[str, ...]


def build_anchors(cfg: BenchConfig) -> AnchorBuildResult:
    raw_root = anchors_raw_path(cfg.output_root)
    result = build_anchor_tables(
        raw_root=raw_root,
        stocks=[str(item["code"]).zfill(6) for item in cfg.stocks],
        dates=cfg.dates,
        quant_seats_file=quant_seats_path(cfg.output_root),
        short_ratio_p=float(cfg.raw.get("anchors", {}).get("short_ratio_p", 0.90)),
        margin_buy_ratio_p=float(cfg.raw.get("anchors", {}).get("margin_buy_ratio_p", 0.90)),
        min_listing_age_days=int(cfg.raw.get("anchors", {}).get("min_listing_age_days", 60)),
    )
    write_parquet(result.stock_day, anchor_stock_day_path(cfg.output_root))
    write_parquet(result.stock_static, anchor_stock_static_path(cfg.output_root))
    write_quant_seats(quant_seats_path(cfg.output_root), result.quant_seats)
    write_parquet(result.quant_seats.behavioral_scores, quant_seat_scores_path(cfg.output_root))
    write_parquet(result.daily_thresholds, anchor_thresholds_path(cfg.output_root))
    _write_event_calendar_template(event_calendar_path(cfg.output_root))
    _write_build_manifest(anchor_build_manifest_path(cfg.output_root), result, raw_root=raw_root, source_manifest=anchor_manifest_path(cfg.output_root))
    return result


def build_anchor_tables(
    *,
    raw_root: str | Path,
    stocks: Iterable[str],
    dates: Iterable[str],
    quant_seats_file: str | Path | None = None,
    manual_quant_seats: Iterable[str] | None = None,
    short_ratio_p: float = 0.90,
    margin_buy_ratio_p: float = 0.90,
    min_listing_age_days: int = 60,
) -> AnchorBuildResult:
    raw = Path(raw_root)
    warnings: list[str] = []
    rq_root = raw / "reference"
    lhb_detail = _load_rq_lhb(rq_root) if rq_root.exists() else pd.DataFrame()
    if lhb_detail.empty:
        lhb_detail = _load_lhb_detail(raw, warnings)
    lhb_seats = _load_rq_lhb_seats(rq_root) if rq_root.exists() else pd.DataFrame()
    if lhb_seats.empty:
        lhb_seats = _load_lhb_seat_detail(raw, warnings)
    margin = _load_rq_margin(rq_root) if rq_root.exists() else pd.DataFrame()
    if margin.empty:
        margin = _load_margin_detail(raw, warnings)
    repurchase = _load_repurchase(raw, warnings)
    index_members = _load_rq_index_members(rq_root) if rq_root.exists() else pd.DataFrame()
    if index_members.empty:
        index_members = _load_index_constituents(raw, warnings)
    index_events = _load_rq_index_events(rq_root) if rq_root.exists() else pd.DataFrame()
    stock_basic = _load_rq_instruments(rq_root) if rq_root.exists() else pd.DataFrame()
    if stock_basic.empty:
        stock_basic = _load_stock_basic(raw, warnings)
    margin_targets = _load_rq_dataset(rq_root, "margin_targets") if rq_root.exists() else pd.DataFrame()
    if margin_targets.empty:
        margin_targets = _load_margin_targets(raw, warnings)
    st_status = _load_rq_dataset(rq_root, "st_status") if rq_root.exists() else pd.DataFrame()
    if st_status.empty:
        st_status = _load_st_status(raw, warnings)
    market_daily = _load_rq_market_daily(rq_root) if rq_root.exists() else pd.DataFrame()
    if market_daily.empty:
        market_daily = _load_market_daily(raw, warnings)
    l2_availability = _load_rq_dataset(rq_root, "doris_l2_availability") if rq_root.exists() else pd.DataFrame()

    registry = load_seat_registry(quant_seats_file) if quant_seats_file is not None else {"manual_seats": (), "manual_hot_money_seats": (), "hot_money_candidates": ()}
    manual_names = tuple(manual_quant_seats or ())
    quant_seats = build_quant_seat_lists(
        lhb_seats,
        manual_names=manual_names,
        manual_seats=registry["manual_seats"] if not manual_names else (),
        manual_hot_money_seats=registry["manual_hot_money_seats"],
        hot_money_candidates=registry["hot_money_candidates"],
    )
    if not quant_seats.manual_names:
        warnings.append("no manually-verified quant seats; active anchor from LHB seats is DISABLED until quant_seats.yaml is populated")

    day, universe_counts = _build_pit_stock_day_index(
        stocks=stocks,
        dates=dates,
        l2_availability=l2_availability,
        instruments=stock_basic,
        st_status=st_status,
        margin_targets=margin_targets,
        index_members=index_members,
        fallback_frames=(lhb_detail, margin, market_daily),
        min_listing_age_days=min_listing_age_days,
    )
    day = _attach_market_controls(day, lhb_detail, market_daily)
    day = _attach_lhb(day, lhb_detail, lhb_seats, quant_seats)
    day = _attach_margin(day, margin)
    day = _attach_buyback(day, repurchase)
    day["holder_reduction_window"] = pd.NA
    day = _attach_index_events(day, index_events)
    day = _attach_noise_proxy(day)
    day, thresholds = _finalize_day_labels(day, short_ratio_p=short_ratio_p, margin_buy_ratio_p=margin_buy_ratio_p)
    day = _finalize_universe_flags(day, min_listing_age_days=min_listing_age_days)
    day = day[DAY_SCHEMA].sort_values(["date", "code"]).reset_index(drop=True)

    static = _build_static_table(
        stocks=stocks,
        dates=dates,
        lhb_detail=lhb_detail,
        margin=margin,
        index_members=index_members,
        stock_basic=stock_basic,
        margin_targets=margin_targets,
        st_status=st_status,
    )
    if repurchase.empty:
        warnings.append("repurchase raw source missing or empty; buyback_window remains 0.")
    if margin.empty:
        warnings.append("margin raw source missing or empty; margin ratios remain NA and related anchors remain 0.")
    if st_status.empty:
        warnings.append("ST/risk-warning raw source missing or empty; PIT core_universe cannot be certified.")
    warnings.extend(
        [
            "holder_reduction_windows needs_manual; holder_reduction_window is NA.",
            "quant_fund_holdings phase_later; quant_fund_ownership columns are NA.",
        ]
    )
    if index_events.empty:
        warnings.append("index rebalance event cache missing or empty; passive index in/out branch is disabled.")
    return AnchorBuildResult(
        stock_day=day,
        stock_static=static,
        quant_seats=quant_seats,
        daily_thresholds=thresholds,
        universe_counts=universe_counts,
        warnings=tuple(dict.fromkeys(warnings)),
    )


def _base_stock_day_index(stocks: Iterable[str], dates: Iterable[str], *frames: pd.DataFrame) -> pd.DataFrame:
    stock_values = sorted(dict.fromkeys(_norm_code(code) for code in stocks if _norm_code(code)))
    date_values = sorted(dict.fromkeys(_norm_date(day) for day in dates if _norm_date(day)))
    if stock_values and date_values:
        out = pd.MultiIndex.from_product([stock_values, date_values], names=["code", "date"]).to_frame(index=False)
        pieces = [out]
    else:
        pieces = []
    for frame in frames:
        if not frame.empty and {"code", "date"}.issubset(frame.columns):
            pieces.append(frame[["code", "date"]].dropna().copy())
    if not pieces:
        return pd.DataFrame(columns=["code", "date"])
    out = pd.concat(pieces, ignore_index=True)
    if out.empty:
        return pd.DataFrame(columns=["code", "date"])
    out["code"] = _norm_code_series(out["code"])
    out["date"] = _norm_date_series(out["date"])
    return out.drop_duplicates(["code", "date"]).reset_index(drop=True)


def _build_pit_stock_day_index(
    *,
    stocks: Iterable[str],
    dates: Iterable[str],
    l2_availability: pd.DataFrame,
    instruments: pd.DataFrame,
    st_status: pd.DataFrame,
    margin_targets: pd.DataFrame,
    index_members: pd.DataFrame,
    fallback_frames: Iterable[pd.DataFrame],
    min_listing_age_days: int,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Adapt the legacy anchor inputs to the common PIT attention universe."""
    base = _base_stock_day_index(stocks, dates, *fallback_frames)
    required = {"code", "exchange", "security_type", "board_type", "listed_date", "de_listed_date"}
    authoritative_instruments = not instruments.empty and required.issubset(instruments.columns)
    if authoritative_instruments:
        instrument_rows = instruments[list(required)].copy()
    else:
        instrument_rows = pd.DataFrame({"code": sorted(base["code"].dropna().unique())})
        legacy = instruments.copy() if instruments is not None else pd.DataFrame()
        if not legacy.empty and "code" in legacy:
            list_col = "listed_date" if "listed_date" in legacy else "list_date" if "list_date" in legacy else None
            delist_col = "de_listed_date" if "de_listed_date" in legacy else None
            columns = ["code", *([list_col] if list_col else []), *([delist_col] if delist_col else [])]
            legacy = legacy[columns].drop_duplicates("code")
            rename = {}
            if list_col:
                rename[list_col] = "listed_date"
            if delist_col:
                rename[delist_col] = "de_listed_date"
            instrument_rows = instrument_rows.merge(legacy.rename(columns=rename), on="code", how="left")
        earliest = min(base["date"]) if not base.empty else ""
        if "listed_date" not in instrument_rows:
            instrument_rows["listed_date"] = earliest
        else:
            instrument_rows["listed_date"] = instrument_rows["listed_date"].fillna(earliest)
        if "de_listed_date" not in instrument_rows:
            instrument_rows["de_listed_date"] = ""
        instrument_rows["exchange"] = "XSHE"
        instrument_rows["security_type"] = "CS"
        instrument_rows["board_type"] = ""

    availability = l2_availability if l2_availability is not None and not l2_availability.empty else base
    st = _legacy_st_status(st_status, availability)
    day = build_attention_universe(
        instruments=instrument_rows,
        l2_availability=availability,
        st_status=st,
    )
    day["listed_valid"] = True
    day = _attach_legacy_membership(day, margin_targets=margin_targets, index_members=index_members)
    is_st = day["is_st"].fillna(False).astype(bool)
    old_enough = day["listing_age_days"].ge(int(min_listing_age_days)).fillna(False)
    day["core_universe"] = (~is_st & old_enough).astype(int)
    day["forbidden_universe"] = (is_st | ~old_enough).astype(int)
    day["forbidden_reason"] = np.select(
        [is_st, ~old_enough],
        ["st", f"listing_age_lt_{int(min_listing_age_days)}d"],
        default="",
    )
    counts = {
        "candidate_keys": int(len(base)),
        "pit_rows": int(len(day)),
        "core_universe": int(day["core_universe"].sum()),
        "forbidden_universe": int(day["forbidden_universe"].sum()),
    }
    return day, counts


def _legacy_st_status(st_status: pd.DataFrame, availability: pd.DataFrame) -> pd.DataFrame:
    if st_status is None or st_status.empty or "code" not in st_status:
        return pd.DataFrame(columns=["code", "date", "is_st"])
    st = st_status.copy()
    if "is_st" not in st:
        st["is_st"] = True
    if "date" in st:
        return st[["code", "date", "is_st"]]
    return availability[["code", "date"]].merge(st[["code", "is_st"]].drop_duplicates("code"), on="code", how="inner")


def _attach_legacy_membership(
    day: pd.DataFrame,
    *,
    margin_targets: pd.DataFrame,
    index_members: pd.DataFrame,
) -> pd.DataFrame:
    out = day.copy()
    out["is_margin_target"] = 0
    if margin_targets is not None and not margin_targets.empty and "code" in margin_targets:
        if {"date", "is_margin_target"}.issubset(margin_targets.columns):
            flags = margin_targets[["code", "date", "is_margin_target"]].drop_duplicates(["code", "date"])
            out = out.drop(columns="is_margin_target").merge(flags, on=["code", "date"], how="left")
            out["is_margin_target"] = out["is_margin_target"].fillna(False).astype(int)
        else:
            members = set(margin_targets["code"].map(_norm_code))
            out["is_margin_target"] = out["code"].isin(members).astype(int)
    for label in ["hs300", "zz500", "zz1000"]:
        out[f"is_{label}"] = 0
        if index_members is not None and not index_members.empty and {"code", "index_label"}.issubset(index_members.columns):
            members = set(index_members.loc[index_members["index_label"].astype(str).str.lower().eq(label), "code"].map(_norm_code))
            out[f"is_{label}"] = out["code"].isin(members).astype(int)
    return out


def _attach_lhb(day: pd.DataFrame, lhb: pd.DataFrame, seats_raw: pd.DataFrame, seats: QuantSeatLists) -> pd.DataFrame:
    out = day.copy()
    out["lhb_any"] = 0
    out["lhb_quant_seat"] = 0
    out["lhb_quant_amount_ratio"] = pd.NA
    out["lhb_hot_money"] = 0
    if not lhb.empty:
        lhb_any = lhb[["code", "date"]].drop_duplicates()
        lhb_any["lhb_any"] = 1
        out = out.drop(columns=["lhb_any"]).merge(lhb_any, on=["code", "date"], how="left")
        out["lhb_any"] = out["lhb_any"].fillna(0).astype(int)
    default_names = set(seats.default_names)
    if default_names and not seats_raw.empty:
        quant = seats_raw[seats_raw["seat_name"].isin(default_names)].copy()
        if not quant.empty:
            quant["seat_amount"] = pd.to_numeric(quant.get("amount", 0), errors="coerce").fillna(0.0)
            q = quant.groupby(["code", "date"], as_index=False)["seat_amount"].sum()
            q["lhb_quant_seat"] = 1
            out = out.drop(columns=["lhb_quant_seat"]).merge(q, on=["code", "date"], how="left")
            out["lhb_quant_seat"] = out["lhb_quant_seat"].fillna(0).astype(int)
            denom = pd.to_numeric(out.get("_market_amount"), errors="coerce")
            out["lhb_quant_amount_ratio"] = pd.to_numeric(out["seat_amount"], errors="coerce") / denom.clip(lower=1.0)
            out = out.drop(columns=["seat_amount"], errors="ignore")
    out["lhb_hot_money"] = ((out["lhb_any"].astype(int) == 1) & (out["lhb_quant_seat"].astype(int) == 0)).astype(int)
    return out


def _attach_market_controls(day: pd.DataFrame, lhb: pd.DataFrame, market_daily: pd.DataFrame) -> pd.DataFrame:
    out = day.copy()
    amount_frames = []
    if not lhb.empty and "market_amount" in lhb:
        cols = ["code", "date", "market_amount"]
        if "turnover" in lhb:
            cols.append("turnover")
        amount_frames.append(lhb[cols])
    if not market_daily.empty and "market_amount" in market_daily:
        cols = ["code", "date", "market_amount"]
        if "market_turnover" in market_daily:
            cols.append("market_turnover")
        amount_frames.append(market_daily[cols])
    if amount_frames:
        amount = pd.concat(amount_frames, ignore_index=True)
        if "turnover" in amount.columns:
            if "market_turnover" in amount.columns:
                amount["market_turnover"] = amount["market_turnover"].where(amount["market_turnover"].notna(), amount["turnover"])
                amount = amount.drop(columns=["turnover"])
            else:
                amount = amount.rename(columns={"turnover": "market_turnover"})
        aggregations = {"market_amount": "max"}
        if "market_turnover" in amount.columns:
            aggregations["market_turnover"] = "max"
        amount = amount.dropna(subset=["code", "date"]).groupby(["code", "date"], as_index=False).agg(aggregations)
        out = out.merge(amount, on=["code", "date"], how="left")
    if not market_daily.empty:
        extra_cols = [col for col in ["code", "date", "market_close", "market_intraday_vol", "market_cap"] if col in market_daily.columns]
        if len(extra_cols) > 2:
            extra = market_daily[extra_cols].groupby(["code", "date"], as_index=False).max(numeric_only=True)
            out = out.merge(extra, on=["code", "date"], how="left")
    for col in ["market_amount", "market_close", "market_turnover", "market_intraday_vol", "market_cap"]:
        if col not in out:
            out[col] = pd.NA
    out["_market_amount"] = pd.to_numeric(out.get("market_amount"), errors="coerce")
    out["_turnover"] = pd.to_numeric(out.get("market_turnover"), errors="coerce")
    return out


def _attach_margin(day: pd.DataFrame, margin: pd.DataFrame) -> pd.DataFrame:
    out = day.copy()
    out["margin_short_sell_qty"] = pd.NA
    out["margin_short_ratio"] = pd.NA
    out["margin_buy_ratio"] = pd.NA
    if margin.empty:
        return out
    grouped = margin.groupby(["code", "date"], as_index=False)[["margin_buy_amount", "margin_short_sell_qty"]].sum()
    out = out.drop(columns=["margin_short_sell_qty"], errors="ignore").merge(grouped, on=["code", "date"], how="left")
    denom = pd.to_numeric(out.get("_market_amount"), errors="coerce")
    out["margin_buy_ratio"] = pd.to_numeric(out["margin_buy_amount"], errors="coerce") / denom.clip(lower=1.0)
    out["margin_short_ratio"] = pd.to_numeric(out["margin_short_sell_qty"], errors="coerce") / denom.clip(lower=1.0)
    if out["margin_buy_ratio"].isna().all():
        out["margin_buy_ratio"] = pd.to_numeric(out["margin_buy_amount"], errors="coerce").rank(pct=True)
    if out["margin_short_ratio"].isna().all():
        out["margin_short_ratio"] = pd.to_numeric(out["margin_short_sell_qty"], errors="coerce").rank(pct=True)
    return out.drop(columns=["margin_buy_amount"], errors="ignore")


def _attach_buyback(day: pd.DataFrame, repurchase: pd.DataFrame) -> pd.DataFrame:
    out = day.copy()
    out["buyback_window"] = 0
    out["buyback_intensity"] = pd.NA
    if repurchase.empty:
        return out
    buy = repurchase.copy()
    buy["start"] = pd.to_datetime(buy["start"], errors="coerce")
    buy["end"] = pd.to_datetime(buy["end"], errors="coerce")
    if "disclosure_date" not in buy:
        buy["disclosure_date"] = buy["end"]
    buy["disclosure_month"] = pd.to_datetime(buy["disclosure_date"], errors="coerce").dt.to_period("M").astype(str)
    buy["actual_amount"] = pd.to_numeric(buy["actual_amount"], errors="coerce")
    buy = buy[buy["actual_amount"].fillna(0).gt(0)].copy()
    if buy.empty:
        return out
    left = out[["code", "date"]].copy()
    left["_date"] = pd.to_datetime(left["date"], errors="coerce")
    left["_month"] = left["_date"].dt.to_period("M").astype(str)
    right = buy.dropna(subset=["code", "start", "end", "disclosure_month"])[["code", "start", "end", "disclosure_month", "actual_amount"]].copy()
    if right.empty:
        return out
    right = right.rename(columns={"disclosure_month": "_month"})
    matched = left.merge(right, on=["code", "_month"], how="inner")
    matched = matched[matched["_date"].between(matched["start"], matched["end"])]
    if matched.empty:
        return out
    active = matched.groupby(["code", "date"], as_index=False)["actual_amount"].max()
    active["buyback_window"] = 1
    out = out.drop(columns=["buyback_window"]).merge(active, on=["code", "date"], how="left")
    out["buyback_window"] = out["buyback_window"].fillna(0).astype(int)
    denom = pd.to_numeric(out.get("_market_amount"), errors="coerce")
    out["buyback_intensity"] = pd.to_numeric(out["actual_amount"], errors="coerce") / denom.clip(lower=1.0)
    return out.drop(columns=["actual_amount"], errors="ignore")


def _attach_index_events(day: pd.DataFrame, index_events: pd.DataFrame) -> pd.DataFrame:
    out = day.copy()
    out["index_rebalance_in"] = 0
    out["index_rebalance_out"] = 0
    if index_events is None or index_events.empty:
        return out
    required = {"code", "effective_date", "change_type"}
    if not required.issubset(index_events.columns):
        return out
    events = index_events[["code", "effective_date", "change_type"]].copy()
    events["code"] = events["code"].map(_norm_code)
    events["date"] = events["effective_date"].map(_norm_date)
    change = events["change_type"].astype(str).str.lower()
    events["index_rebalance_in"] = change.isin(["in", "add", "added", "加入", "调入"]).astype(int)
    events["index_rebalance_out"] = change.isin(["out", "remove", "removed", "移除", "调出"]).astype(int)
    flags = events.groupby(["code", "date"], as_index=False)[["index_rebalance_in", "index_rebalance_out"]].max()
    out = out.drop(columns=["index_rebalance_in", "index_rebalance_out"]).merge(flags, on=["code", "date"], how="left")
    out[["index_rebalance_in", "index_rebalance_out"]] = out[
        ["index_rebalance_in", "index_rebalance_out"]
    ].fillna(0).astype(int)
    return out


def _attach_noise_proxy(day: pd.DataFrame) -> pd.DataFrame:
    out = day.copy()
    out["limitup_streak"] = 0
    turnover = pd.to_numeric(out.get("_turnover"), errors="coerce")
    if turnover.notna().any():
        p90 = turnover.quantile(0.90)
        out["yaogu_flag"] = ((out["lhb_hot_money"].astype(int) == 1) & turnover.ge(p90)).astype(int)
    else:
        out["yaogu_flag"] = 0
    return out


def _finalize_day_labels(
    day: pd.DataFrame,
    *,
    short_ratio_p: float = 0.90,
    margin_buy_ratio_p: float = 0.90,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    out = day.copy()
    date = pd.to_datetime(out["date"], errors="coerce")
    short_ratio = pd.to_numeric(out["margin_short_ratio"], errors="coerce")
    short_cut = short_ratio.dropna().quantile(float(short_ratio_p)) if short_ratio.notna().any() else float("inf")
    out["anchor_active"] = (
        out["lhb_quant_seat"].fillna(0).astype(int).eq(1)
        | (date.lt(pd.Timestamp("2024-07-11")) & short_ratio.gt(0) & short_ratio.ge(short_cut))
    ).astype(int)
    out["anchor_passive"] = (
        out["buyback_window"].fillna(0).astype(int).eq(1)
        | out["index_rebalance_in"].fillna(0).astype(int).eq(1)
        | out["index_rebalance_out"].fillna(0).astype(int).eq(1)
    ).astype(int)
    buy_ratio = pd.to_numeric(out["margin_buy_ratio"], errors="coerce")
    buy_cut = buy_ratio.dropna().quantile(float(margin_buy_ratio_p)) if buy_ratio.notna().any() else float("inf")
    margin_noise = buy_ratio.gt(0) & buy_ratio.ge(buy_cut) & out["anchor_active"].eq(0) & out["anchor_passive"].eq(0)
    out["anchor_noise"] = (out["yaogu_flag"].fillna(0).astype(int).eq(1) | margin_noise).astype(int)
    for col in ["lhb_quant_seat", "lhb_any", "lhb_hot_money", "buyback_window", "index_rebalance_in", "index_rebalance_out", "yaogu_flag", "limitup_streak"]:
        out[col] = out[col].fillna(0).astype(int)
    out["lhb_quant_seat_candidate"] = 0
    out["lhb_other"] = (out["lhb_any"].eq(1) & out["lhb_quant_seat"].eq(0)).astype(int)
    out["institutional_proxy"] = 0
    out["hot_money_candidate"] = out["lhb_hot_money"].astype(int)
    out["anchor_noise_candidate"] = out["anchor_noise"].astype(int)
    out["anchor_active_candidate"] = out["anchor_active"].astype(int)
    thresholds = pd.DataFrame(
        [
            {"metric": "margin_short_ratio", "quantile": float(short_ratio_p), "value": short_cut},
            {"metric": "margin_buy_ratio", "quantile": float(margin_buy_ratio_p), "value": buy_cut},
        ]
    )
    return out.drop(columns=[c for c in out.columns if c.startswith("_")], errors="ignore"), thresholds


def _finalize_universe_flags(day: pd.DataFrame, *, min_listing_age_days: int) -> pd.DataFrame:
    out = day.copy()
    is_st = out["is_st"].fillna(False).astype(bool)
    old_enough = pd.to_numeric(out["listing_age_days"], errors="coerce").ge(int(min_listing_age_days)).fillna(False)
    out["core_universe"] = (~is_st & old_enough).astype(int)
    out["forbidden_universe"] = (is_st | ~old_enough).astype(int)
    out["forbidden_reason"] = np.select(
        [is_st, ~old_enough],
        ["st", f"listing_age_lt_{int(min_listing_age_days)}d"],
        default="",
    )
    out["listed_valid"] = out["listed_valid"].fillna(False).astype(bool)
    out["is_st"] = out["is_st"].astype("boolean")
    return out


def _build_static_table(
    *,
    stocks: Iterable[str],
    dates: Iterable[str],
    lhb_detail: pd.DataFrame,
    margin: pd.DataFrame,
    index_members: pd.DataFrame,
    stock_basic: pd.DataFrame,
    margin_targets: pd.DataFrame,
    st_status: pd.DataFrame,
) -> pd.DataFrame:
    date_values = [_norm_date(day) for day in dates]
    codes = {_norm_code(code) for code in stocks}
    for frame in [lhb_detail, margin, index_members, stock_basic, margin_targets, st_status]:
        if not frame.empty and "code" in frame:
            codes.update(frame["code"].dropna().map(_norm_code))
    start = min(date_values) if date_values else ""
    end = max(date_values) if date_values else ""
    out = pd.DataFrame({"code": sorted(code for code in codes if code)})
    out["effective_start"] = start
    out["effective_end"] = end
    for label in ["hs300", "zz500", "zz1000"]:
        members = set(index_members.loc[index_members.get("index_label", pd.Series(dtype=str)).eq(label), "code"].map(_norm_code)) if not index_members.empty else set()
        out[f"is_{label}"] = out["code"].isin(members).astype(int)
    mt = set(margin_targets["code"].map(_norm_code)) if not margin_targets.empty and "code" in margin_targets else set()
    out["is_margin_target"] = out["code"].isin(mt).astype(int)
    st = set(st_status["code"].map(_norm_code)) if not st_status.empty and "code" in st_status else set()
    out["is_st"] = out["code"].isin(st).astype(int)
    list_dates = stock_basic[["code", "list_date"]].dropna().drop_duplicates("code") if not stock_basic.empty and {"code", "list_date"}.issubset(stock_basic.columns) else pd.DataFrame(columns=["code", "list_date"])
    out = out.merge(list_dates, on="code", how="left")
    out["quant_fund_ownership"] = pd.NA
    out["quant_fund_ownership_resid"] = pd.NA
    return out[STATIC_SCHEMA].sort_values("code").reset_index(drop=True)


def _load_lhb_detail(raw: Path, warnings: list[str]) -> pd.DataFrame:
    frames = _read_parquets(raw / "lhb_detail" / "*.parquet")
    if not frames:
        warnings.append("lhb_detail raw source missing or empty; lhb_* anchors default to 0.")
        return pd.DataFrame()
    frame = pd.concat(frames, ignore_index=True)
    out = pd.DataFrame(
        {
            "code": frame[_first_col(frame, ["代码", "code"])].map(_norm_code),
            "date": frame[_first_col(frame, ["上榜日", "date"])].map(_norm_date),
            "market_amount": _optional_numeric(frame, ["市场总成交额", "market_amount"]),
            "turnover": _optional_numeric(frame, ["换手率", "turnover"]),
        }
    )
    return out.dropna(subset=["code", "date"]).drop_duplicates(["code", "date"]).reset_index(drop=True)


def _load_lhb_seat_detail(raw: Path, warnings: list[str]) -> pd.DataFrame:
    paths = list((raw / "lhb_stock_detail").glob("code=*/date=*/*.parquet"))
    frames = []
    for path in paths:
        frame = pd.read_parquet(path)
        code = path.parent.parent.name.split("=", 1)[-1]
        date = path.parent.name.split("=", 1)[-1]
        side = path.stem
        if frame.empty:
            continue
        frame = frame.copy()
        frame["code"] = _norm_code(code)
        frame["date"] = _norm_date(date)
        frame["side"] = side
        frame["seat_name"] = frame[_first_col(frame, ["交易营业部名称", "seat_name"])].astype(str)
        frame["amount"] = _optional_numeric(frame, ["买入金额", "卖出金额", "净额", "amount"]).fillna(0.0).abs()
        frames.append(frame[["code", "date", "side", "seat_name", "amount"]])
    if not frames:
        warnings.append("lhb_stock_detail raw source missing or empty; quant-seat detection falls back to manual list only.")
        return pd.DataFrame(columns=["code", "date", "side", "seat_name", "amount"])
    return pd.concat(frames, ignore_index=True)


def _load_margin_detail(raw: Path, warnings: list[str]) -> pd.DataFrame:
    frames = []
    for path in (raw / "margin").glob("*/*.parquet"):
        frame = pd.read_parquet(path)
        if frame.empty:
            continue
        code_col = _first_col(frame, ["证券代码", "标的证券代码", "code"], required=False)
        if not code_col:
            continue
        date_col = _first_col(frame, ["信用交易日期", "date"], required=False)
        date_from_path = path.stem.split("=", 1)[-1] if "date=" in path.stem else ""
        tmp = pd.DataFrame(
            {
                "code": frame[code_col].map(_norm_code),
                "date": frame[date_col].map(_norm_date) if date_col else _norm_date(date_from_path),
                "margin_buy_amount": _optional_numeric(frame, ["融资买入额", "margin_buy_amount"]),
                "margin_short_sell_qty": _optional_numeric(frame, ["融券卖出量", "margin_short_sell_qty"]),
            }
        )
        frames.append(tmp)
    if not frames:
        warnings.append("margin raw source missing or empty.")
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True).dropna(subset=["code", "date"])


def _load_repurchase(raw: Path, warnings: list[str]) -> pd.DataFrame:
    frames = _read_parquets(raw / "repurchase" / "*.parquet")
    if not frames:
        return pd.DataFrame()
    frame = pd.concat(frames, ignore_index=True)
    code_col = _first_col(frame, ["股票代码", "code"], required=False)
    if not code_col:
        warnings.append("repurchase raw exists but has no stock-code column.")
        return pd.DataFrame()
    start_col = _first_col(frame, ["回购起始时间", "start"], required=False)
    end_col = _first_col(frame, ["回购结束时间", "回购截止时间", "预计回购完成时间", "实施截止日期", "end"], required=False)
    disclosure_col = _first_col(frame, ["最新公告日期", "disclosure_date"], required=False)
    start = frame[start_col].map(_norm_date) if start_col else ""
    disclosure = frame[disclosure_col].map(_norm_date) if disclosure_col else ""
    end = frame[end_col].map(_norm_date) if end_col else disclosure
    if not disclosure_col:
        disclosure = end
    return pd.DataFrame(
        {
            "code": frame[code_col].map(_norm_code),
            "start": start,
            "end": end,
            "disclosure_date": disclosure,
            "actual_amount": _optional_numeric(frame, ["已回购金额", "actual_amount"]),
        }
    ).dropna(subset=["code"])


def _load_index_constituents(raw: Path, warnings: list[str]) -> pd.DataFrame:
    frames = []
    for path in (raw / "index_constituents").glob("*.parquet"):
        label = path.stem.split("_", 1)[0]
        frame = pd.read_parquet(path)
        code_col = _first_col(frame, ["成分券代码", "code"], required=False)
        if code_col:
            frames.append(pd.DataFrame({"code": frame[code_col].map(_norm_code), "index_label": label}))
    if not frames:
        warnings.append("index_constituents raw source missing or empty; index membership defaults to 0.")
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True).dropna(subset=["code"]).drop_duplicates()


def _load_stock_basic(raw: Path, warnings: list[str]) -> pd.DataFrame:
    frames = []
    for path in (raw / "stock_basic").glob("stock_info_*.parquet"):
        frame = pd.read_parquet(path)
        code_col = _first_col(frame, ["A股代码", "证券代码", "code"], required=False)
        if not code_col:
            continue
        date_col = _first_col(frame, ["A股上市日期", "上市日期", "list_date"], required=False)
        frames.append(pd.DataFrame({"code": frame[code_col].map(_norm_code), "list_date": frame[date_col].map(_norm_date) if date_col else pd.NA}))
    if not frames:
        warnings.append("stock_basic raw source missing or empty; list_date remains NA.")
        return pd.DataFrame(columns=["code", "list_date"])
    return pd.concat(frames, ignore_index=True).dropna(subset=["code"]).drop_duplicates("code")


def _load_margin_targets(raw: Path, warnings: list[str]) -> pd.DataFrame:
    frames = []
    for path in (raw / "stock_basic").glob("margin_underlying_*.parquet"):
        frame = pd.read_parquet(path)
        code_col = _first_col(frame, ["证券代码", "code"], required=False)
        if code_col:
            frames.append(pd.DataFrame({"code": frame[code_col].map(_norm_code)}))
    return pd.concat(frames, ignore_index=True).drop_duplicates() if frames else pd.DataFrame(columns=["code"])


def _load_st_status(raw: Path, warnings: list[str]) -> pd.DataFrame:
    frames = _read_parquets(raw / "stock_basic" / "stock_zh_a_st_em.parquet")
    if not frames:
        return pd.DataFrame(columns=["code"])
    frame = pd.concat(frames, ignore_index=True)
    code_col = _first_col(frame, ["代码", "证券代码", "code"], required=False)
    return pd.DataFrame({"code": frame[code_col].map(_norm_code)}).dropna() if code_col else pd.DataFrame(columns=["code"])


def _load_market_daily(raw: Path, warnings: list[str]) -> pd.DataFrame:
    frames = []
    for path in (raw / "market_daily").glob("code=*/*.parquet"):
        frame = pd.read_parquet(path)
        code = path.parent.name.split("=", 1)[-1]
        if frame.empty:
            continue
        date_col = _first_col(frame, ["date", "日期"], required=False)
        amount_col = _first_col(frame, ["成交额", "market_amount", "amount"], required=False)
        if not amount_col:
            amount_col = "amount" if "amount" in frame else ""
        close_col = _first_col(frame, ["close", "收盘", "收盘价", "market_close"], required=False)
        high_col = _first_col(frame, ["high", "最高", "最高价"], required=False)
        low_col = _first_col(frame, ["low", "最低", "最低价"], required=False)
        intraday_col = _first_col(frame, ["market_intraday_vol"], required=False)
        turnover_col = _first_col(frame, ["换手率", "turnover", "market_turnover"], required=False)
        market_cap_col = _first_col(frame, ["总市值", "流通市值", "market_cap"], required=False)
        high = pd.to_numeric(frame[high_col], errors="coerce") if high_col else pd.Series(np.nan, index=frame.index, dtype=float)
        low = pd.to_numeric(frame[low_col], errors="coerce") if low_col else pd.Series(np.nan, index=frame.index, dtype=float)
        ratio = (high / low).where(low.gt(0))
        intraday_vol = pd.to_numeric(frame[intraday_col], errors="coerce") if intraday_col else pd.Series(np.log(ratio), index=frame.index)
        frames.append(
            pd.DataFrame(
                {
                    "code": _norm_code(code),
                    "date": frame[date_col].map(_norm_date) if date_col else pd.NA,
                    "market_amount": pd.to_numeric(frame[amount_col], errors="coerce") if amount_col else pd.NA,
                    "market_close": pd.to_numeric(frame[close_col], errors="coerce") if close_col else pd.NA,
                    "market_turnover": pd.to_numeric(frame[turnover_col], errors="coerce") if turnover_col else pd.NA,
                    "market_intraday_vol": intraday_vol,
                    "market_cap": pd.to_numeric(frame[market_cap_col], errors="coerce") if market_cap_col else pd.NA,
                }
            )
        )
    return pd.concat(frames, ignore_index=True).dropna(subset=["date"]) if frames else pd.DataFrame(columns=["code", "date", "market_amount", "market_close", "market_turnover", "market_intraday_vol", "market_cap"])


def _write_event_calendar_template(path: Path) -> None:
    if path.exists():
        return
    payload = {
        "events": [
            {
                "name": "rule_250707_placeholder",
                "window_start": "2025-07-07",
                "window_end": "2025-07-07",
                "treated_rule": "phase_P4_to_define",
                "expected_sign": {"active": "down_or_flat", "passive": "flat", "noise": "flat"},
                "notes": "Template only; full event calendar is populated in PLAN 05/P4.",
            }
        ]
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _write_build_manifest(path: Path, result: AnchorBuildResult, *, raw_root: Path, source_manifest: Path) -> None:
    counts = {}
    for col in ["anchor_active", "anchor_passive", "anchor_noise"]:
        counts[col] = int(pd.to_numeric(result.stock_day.get(col, pd.Series(dtype=float)), errors="coerce").fillna(0).sum())
    lines = [
        "# Anchor Build Manifest",
        "",
        f"- generated_at: `{pd.Timestamp.now().isoformat(timespec='seconds')}`",
        f"- raw_root: `{raw_root}`",
        f"- source_manifest: `{source_manifest}`",
        f"- anchor_stock_day_rows: `{len(result.stock_day)}`",
        f"- anchor_stock_static_rows: `{len(result.stock_static)}`",
        f"- anchor_active_rows: `{counts['anchor_active']}`",
        f"- anchor_passive_rows: `{counts['anchor_passive']}`",
        f"- anchor_noise_rows: `{counts['anchor_noise']}`",
        f"- quant_default_names: `{len(result.quant_seats.default_names)}`",
        "",
        "## Market Coverage",
        "",
        *_market_coverage_lines(result.stock_day),
        "",
        "## Warnings",
        "",
    ]
    lines.extend(f"- {item}" for item in result.warnings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _market_coverage_lines(day: pd.DataFrame) -> list[str]:
    lines = ["| column | non_na | coverage |", "|---|---:|---:|"]
    total = max(len(day), 1)
    for col in ["market_amount", "market_turnover", "market_close", "market_intraday_vol", "market_cap", "buyback_intensity"]:
        non_na = int(day[col].notna().sum()) if col in day else 0
        lines.append(f"| `{col}` | {non_na} | {non_na / total:.4%} |")
    return lines


def _read_parquets(pattern: Path) -> list[pd.DataFrame]:
    paths = list(pattern.parent.glob(pattern.name)) if any(ch in pattern.name for ch in "*?[") else ([pattern] if pattern.exists() else [])
    return [pd.read_parquet(path) for path in paths if path.exists()]


def _first_col(frame: pd.DataFrame, names: list[str], *, required: bool = True) -> str:
    for name in names:
        if name in frame.columns:
            return name
    if required:
        raise KeyError(f"none of columns found: {names}")
    return ""


def _optional_numeric(frame: pd.DataFrame, names: list[str]) -> pd.Series:
    col = _first_col(frame, names, required=False)
    if not col:
        return pd.Series(pd.NA, index=frame.index, dtype="Float64")
    text = frame[col].astype(str).str.replace(",", "", regex=False)
    return pd.to_numeric(text, errors="coerce")


def _norm_code(value: object) -> str:
    if value is None or pd.isna(value):
        return ""
    text = str(value).strip()
    for prefix in ("sh", "sz", "bj", "SH", "SZ", "BJ"):
        if text.startswith(prefix):
            text = text[2:]
    text = "".join(ch for ch in text if ch.isdigit())
    return text.zfill(6) if text else ""


def _norm_code_series(values: pd.Series) -> pd.Series:
    text = values.astype(str).str.strip()
    text = text.str.replace(r"^(sh|sz|bj|SH|SZ|BJ)", "", regex=True)
    text = text.str.replace(r"\D", "", regex=True)
    return text.str.zfill(6).where(text.ne(""), "")


def _norm_date(value: object) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    parsed = pd.to_datetime(str(value), errors="coerce")
    if pd.isna(parsed):
        parsed = pd.to_datetime(str(value).replace("-", ""), format="%Y%m%d", errors="coerce")
    return "" if pd.isna(parsed) else parsed.strftime("%Y-%m-%d")


def _norm_date_series(values: pd.Series) -> pd.Series:
    parsed = pd.to_datetime(values, errors="coerce")
    missing = parsed.isna()
    if missing.any():
        compact = values.astype(str).str.replace("-", "", regex=False)
        parsed.loc[missing] = pd.to_datetime(compact.loc[missing], format="%Y%m%d", errors="coerce")
    return parsed.dt.strftime("%Y-%m-%d").fillna("")
