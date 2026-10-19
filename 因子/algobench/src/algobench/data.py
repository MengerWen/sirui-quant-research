from __future__ import annotations

from pathlib import Path
from typing import Any
import json

import numpy as np
import pandas as pd

from .config import BenchConfig
from .formal_price_units import resolve_quote_tick_metadata
from .paths import ensure_reuse_paths


DEFAULT_PRICE_SCALE = 10000


def _require_visible_attributes(order: pd.DataFrame) -> None:
    if order.attrs.get('visible_contract') == 'visible-orders-v2':
        if order.price.isna().any() or order.ord_type.isna().any():
            raise ValueError('visible-order original price/type unknown; an explicit legal P scenario is required before factor evaluation')


def normalize_code(code: str) -> str:
    text = str(code).strip().upper()
    if "." in text:
        text = text.split(".", 1)[0]
    return text.zfill(6)


def units_per_tick(
    cfg: BenchConfig | None = None,
    *,
    date: str,
    code: str,
    exchange: str = "XSHE",
    security_type: str = "A股",
) -> float:
    """Resolve raw price units per exchange quote tick for one security-day."""

    metadata = resolve_quote_tick_metadata(
        date=date,
        code=code,
        exchange=exchange,
        security_type=security_type,
        runtime_price_scale=price_scale(cfg),
    )
    return float(metadata.raw_units_per_tick)


def price_scale(cfg: BenchConfig | None = None) -> float:
    return float(cfg.raw["runtime"].get("price_scale", DEFAULT_PRICE_SCALE)) if cfg is not None else DEFAULT_PRICE_SCALE


def load_events(
    code: str,
    date: str,
    cfg: BenchConfig,
    *,
    passthrough_vendor_side: bool = False,
) -> pd.DataFrame:
    """Single-stock debug loader; batch panel paths pass preloaded tables."""
    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    from lowlat.events import load_day_events

    return load_day_events(
        normalize_code(code),
        date,
        price_scale=int(cfg.raw["runtime"].get("price_scale", 10000)),
        continuous_only=bool(cfg.raw["runtime"].get("continuous_only", True)),
        passthrough_vendor_side=passthrough_vendor_side,
        snapshot_src=cfg.snapshot_src,
    )


def events_from_tables(
    order: pd.DataFrame,
    trade: pd.DataFrame,
    cancel: pd.DataFrame,
    cfg: BenchConfig,
    *,
    continuous_only: bool | None = None,
    passthrough_vendor_side: bool = False,
) -> pd.DataFrame:
    """Build algobench input events from an already-loaded day slice."""
    _require_visible_attributes(order)
    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    from lowlat.events import events_from_tables as _events_from_tables

    use_continuous_only = (
        bool(cfg.raw["runtime"].get("continuous_only", True))
        if continuous_only is None
        else bool(continuous_only)
    )
    return _events_from_tables(
        order,
        trade,
        cancel,
        price_scale=int(cfg.raw["runtime"].get("price_scale", 10000)),
        continuous_only=use_continuous_only,
        passthrough_vendor_side=passthrough_vendor_side,
    )


def build_event_stream_from_tables(
    order: pd.DataFrame,
    trade: pd.DataFrame,
    cancel: pd.DataFrame,
    cfg: BenchConfig,
) -> pd.DataFrame:
    """Build the raw merged stream when the caller will canonicalize it once."""

    _require_visible_attributes(order)

    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    from snapshot.events import build_event_stream

    return build_event_stream(
        order,
        trade,
        cancel,
        price_scale=int(cfg.raw["runtime"].get("price_scale", 10000)),
    )


def build_lifecycle(events: pd.DataFrame, cfg: BenchConfig | None = None) -> pd.DataFrame:
    if cfg is not None:
        ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    else:
        ensure_reuse_paths()
    from lowlat.lifecycle import build_lifecycle as _build_lifecycle

    life = _build_lifecycle(events)
    return extend_lifecycle(events, life, cfg=cfg)


def extend_lifecycle(events: pd.DataFrame, lifecycle: pd.DataFrame, cfg: BenchConfig | None = None, *, replay_version='native-corrected-v1') -> pd.DataFrame:
    """Add algobench-only lifecycle columns without modifying lowlat outputs."""
    if cfg is not None:
        ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    else:
        ensure_reuse_paths()
    from lowlat.events import standardize_events
    from snapshot.orderbook import BUY, SELL
    from snapshot.native_replay import prepare_replay, apply_replay_event

    ev = standardize_events(events)
    life = lifecycle.copy()
    if life.empty:
        return _with_empty_extension_columns(life)

    if "date" in life.columns:
        dates = life["date"].dropna().astype(str).unique().tolist()
    else:
        submit_dates = pd.to_datetime(
            life["submit_ts"],
            errors="coerce",
        ).dt.date
        if submit_dates.isna().any():
            raise ValueError(
                "extended lifecycle cannot infer quote-metadata date"
            )
        dates = submit_dates.astype(str).unique().tolist()
    codes = life["code"].dropna().astype(str).unique().tolist()
    if len(dates) != 1 or len(codes) != 1:
        raise ValueError(
            "extended lifecycle requires exactly one quote-metadata date and code"
        )
    upt = units_per_tick(
        cfg,
        date=dates[0],
        code=codes[0],
    )
    order_meta: dict[int, dict[str, Any]] = {}
    book,ev = prepare_replay(ev,replay_version=replay_version)
    for row in ev.itertuples(index=False):
        if row.etype == "order":
            side = str(row.side)
            price = int(row.price_tick)
            best_same = int(book.best_price(BUY if side == "B" else SELL) or 0)
            if replay_version != 'original' and row.ord_type == 'U':
                price = best_same
            depth_prices = book.depth(BUY if side == "B" else SELL)[0]
            try:
                depth_rank = depth_prices.index(price) + 1
            except ValueError:
                if best_same == 0:
                    depth_rank = 1
                else:
                    better = [p for p in depth_prices if (p > price if side == "B" else p < price)]
                    depth_rank = len(better) + 1
            if best_same == 0 or price <= 0:
                bbo_diff = 0.0
            elif side == "B":
                bbo_diff = (best_same - price) / upt
            else:
                bbo_diff = (price - best_same) / upt
            order_meta[int(row.order_id)] = {
                "submit_channel": int(row.channel_no),
                "bbo_diff_ticks": float(bbo_diff),
                "depth_rank": int(depth_rank),
                "best_same_side_tick": int(best_same),
            }
        apply_replay_event(book,row)

    meta = pd.DataFrame.from_dict(order_meta, orient="index").rename_axis("order_id").reset_index()
    life = life.merge(meta, on="order_id", how="left")
    for col in ["submit_channel", "depth_rank", "best_same_side_tick"]:
        life[col] = pd.to_numeric(life[col], errors="coerce").fillna(0).astype("int64")
    life["bbo_diff_ticks"] = pd.to_numeric(life["bbo_diff_ticks"], errors="coerce").fillna(0.0).astype(float)

    has_cancel = pd.to_datetime(life["cancel_ts"], errors="coerce").notna()
    full_fill = life["fill_ratio"].astype(float) >= 1.0 - 1e-12
    partial_cancel = has_cancel & life["traded_qty"].astype(int).gt(0)
    life["end_state"] = np.select(
        [partial_cancel, has_cancel, full_fill, life["remaining_qty"].astype(int).gt(0)],
        ["partial_cancelled", "cancelled", "filled", "expired_eod"],
        default="expired_eod",
    )
    submit_ts = pd.to_datetime(life["submit_ts"], errors="coerce")
    terminal_ts = pd.to_datetime(life["terminal_ts"], errors="coerce")
    last_trade_ts = life["trades"].map(_last_trade_ts) if "trades" in life.columns else pd.Series(pd.NaT, index=life.index)
    session_end = submit_ts.dt.normalize() + pd.to_timedelta("14:57:00")
    terminal_ts = terminal_ts.mask(life["end_state"].eq("filled") & last_trade_ts.notna(), last_trade_ts)
    terminal_ts = terminal_ts.mask(life["end_state"].eq("expired_eod"), session_end)
    terminal_ts = terminal_ts.mask(life["end_state"].eq("partial_cancelled") | life["end_state"].eq("cancelled"), pd.to_datetime(life["cancel_ts"], errors="coerce"))
    life["terminal_ts"] = terminal_ts
    life["life_s"] = (terminal_ts - submit_ts).dt.total_seconds().clip(lower=0).fillna(0.0)
    life["life_ms"] = life["life_s"] * 1000.0
    median_qty = float(pd.to_numeric(life["submit_qty"], errors="coerce").median() or 0.0)
    denom = median_qty if median_qty > 0 else 1.0
    life["qty_scaled"] = pd.to_numeric(life["submit_qty"], errors="coerce").fillna(0.0) / denom
    price = pd.to_numeric(life["submit_price_tick"], errors="coerce").fillna(0).astype("int64")
    life["is_round_price"] = (price % 10000 == 0) | (price % 1000 == 0)
    life["tod_bucket"] = _tod_bucket(pd.to_datetime(life["submit_ts"]))
    life.attrs['native_replay_contract'] = replay_version
    return life


def event_orders(events: pd.DataFrame) -> pd.DataFrame:
    ensure_reuse_paths()
    from lowlat.events import standardize_events

    ev = standardize_events(events)
    return ev[ev["etype"] == "order"].copy()


def active_trade_side(events: pd.DataFrame, lifecycle: pd.DataFrame) -> pd.DataFrame:
    ensure_reuse_paths()
    from lowlat.events import standardize_events

    ev = standardize_events(events)
    trades = ev[ev["etype"] == "trade"].copy()
    if trades.empty:
        trades["taker_order_id"] = pd.Series(dtype="int64")
        trades["taker_side"] = pd.Series(dtype="object")
        return trades
    taker = lifecycle.set_index("order_id")["is_taker"].astype(bool).to_dict()
    side = lifecycle.set_index("order_id")["side"].astype(str).to_dict()
    bid_taker = trades["bid_id"].map(taker).fillna(False).astype(bool)
    ask_taker = trades["ask_id"].map(taker).fillna(False).astype(bool)
    trades["taker_order_id"] = np.where(bid_taker, trades["bid_id"], np.where(ask_taker, trades["ask_id"], 0))
    trades["taker_side"] = trades["taker_order_id"].map(side).fillna("")
    return trades


def write_with_metadata(df: pd.DataFrame, path: str | Path, *, config_hash: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    out = df.copy()
    out.attrs["algobench_config_hash"] = str(config_hash)
    out.to_parquet(path, index=False)
    metadata_path(path).write_text(json.dumps({"config_hash": str(config_hash)}, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def metadata_path(path: str | Path) -> Path:
    return Path(f"{Path(path)}.meta.json")


def cached_config_hash(path: str | Path) -> str:
    meta = metadata_path(path)
    if not meta.exists():
        return ""
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return ""
    return str(data.get("config_hash", ""))


def cache_valid(path: str | Path, *, config_hash: str) -> bool:
    return Path(path).exists() and cached_config_hash(path) == str(config_hash)


def _last_trade_ts(trades: object) -> pd.Timestamp | pd.NaT:
    if not isinstance(trades, list) or not trades:
        return pd.NaT
    values = [pd.Timestamp(item.get("ts")) for item in trades if isinstance(item, dict) and item.get("ts") is not None]
    return max(values) if values else pd.NaT


def _tod_bucket(ts: pd.Series) -> pd.Series:
    tod = ts.dt.strftime("%H:%M:%S")
    return pd.Series(
        np.select(
            [
                (tod >= "09:30:00") & (tod < "10:00:00"),
                (tod >= "14:30:00") & (tod < "14:57:00"),
            ],
            ["open_30m", "close_27m"],
            default="midday",
        ),
        index=ts.index,
    )


def _with_empty_extension_columns(life: pd.DataFrame) -> pd.DataFrame:
    out = life.copy()
    for col in ["submit_channel", "bbo_diff_ticks", "depth_rank", "best_same_side_tick"]:
        out[col] = pd.Series(dtype="int64")
    for col in ["life_s", "qty_scaled"]:
        out[col] = pd.Series(dtype="float64")
    for col in ["end_state", "tod_bucket"]:
        out[col] = pd.Series(dtype="object")
    out["is_round_price"] = pd.Series(dtype="bool")
    return out
