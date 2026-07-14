from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

import pandas as pd

from .config import BenchConfig
from .data import build_lifecycle, cache_valid, load_events, normalize_code, write_with_metadata
from .paths import ensure_reuse_paths, litepanel_manifest_path, panel_day_wide_path


LITE_REGISTERED_COLUMNS = [
    "ee__step1_share",
    "kx__otr_day",
    "kx__burst_count",
    "kx__burst_seconds",
    "kx__short_cancel_lt_1s",
    "kx__short_cancel_lt_10s",
    "kx__life_p10",
    "kx__life_p25",
    "kx__life_p50",
    "kx__life_p75",
    "kx__life_p90",
    "ccp__mess",
    "ccp__can",
    "ccp__sruns_all",
    "ccp__sruns",
    "ccp__sruns_msg10",
    "ccp__sruns_wt",
    "ccp__quoteint",
    "ccp__flick",
]
LITE_AUX_COLUMNS = [
    "lite__order_count",
    "lite__cancel_count",
    "lite__trade_count",
    "lite__message_count",
    "lite__event_count",
    "lite__message_per_minute",
    "lite__trade_per_minute",
    "lite__message_trade_ratio",
    "lite__daily_net_traded_ratio",
    "lite__closure_ratio",
    "lite__avg_order_size",
    "lite__round_lot_share",
    "lite__sruns_rhythm_strength",
    "litepanel_status",
    "litepanel_error",
]
LITE_PANEL_COLUMNS = ["code", "date", *LITE_REGISTERED_COLUMNS, *LITE_AUX_COLUMNS]
NA_LITE_COLUMNS = {
    "kx__burst_count": "requires reliable L1 quote-change reconstruction; deferred from PLAN 03 lite run.",
    "kx__burst_seconds": "requires reliable L1 quote-change reconstruction; deferred from PLAN 03 lite run.",
    "ccp__flick": "requires stable sub-bucket quote flicker bars; deferred from PLAN 03 lite run.",
}


@dataclass(frozen=True)
class LitepanelResult:
    panel: pd.DataFrame
    output_path: Path
    manifest_path: Path
    run_notes: tuple[dict[str, object], ...]
    warnings: tuple[str, ...]


EventLoader = Callable[[str, str, BenchConfig], pd.DataFrame]


def build_litepanel(
    cfg: BenchConfig,
    *,
    code: str | None = None,
    date: str | None = None,
    force: bool = False,
    event_loader: EventLoader = load_events,
) -> LitepanelResult:
    output = panel_day_wide_path(cfg.output_root)
    manifest = litepanel_manifest_path(cfg.output_root)
    existing = _read_existing(output)
    skip_existing = bool(cfg.raw.get("litepanel", {}).get("skip_existing", cfg.raw["runtime"].get("skip_existing", True)))
    max_seconds = float(cfg.raw.get("litepanel", {}).get("max_stock_day_seconds", cfg.raw["runtime"].get("max_stock_day_seconds", 0)) or 0)
    tasks = _iter_tasks(cfg, code=code, date=date)

    rows: list[pd.DataFrame] = []
    notes: list[dict[str, object]] = []
    changed_keys: set[tuple[str, str]] = set()
    for code_i, date_i in tasks:
        key = (code_i, date_i)
        if not force and skip_existing and _has_existing_row(existing, key):
            notes.append({"code": code_i, "date": date_i, "status": "skipped", "elapsed_seconds": 0.0, "error": ""})
            continue
        t0 = time.perf_counter()
        status = "ok"
        error = ""
        try:
            events = event_loader(code_i, date_i, cfg)
            row = build_lite_stock_day(events, code=code_i, date=date_i, cfg=cfg)
            if row.empty:
                row = _empty_row(code_i, date_i, status="empty")
                status = "empty"
        except Exception as exc:  # a missing day should not stop the wide run
            status = "error"
            error = repr(exc)
            row = _empty_row(code_i, date_i, status=status, error=error)
        elapsed = time.perf_counter() - t0
        if status == "ok" and max_seconds > 0 and elapsed > max_seconds:
            status = "slow"
            row["litepanel_status"] = status
        rows.append(row)
        changed_keys.add(key)
        notes.append({"code": code_i, "date": date_i, "status": status, "elapsed_seconds": elapsed, "error": error})

    panel = _merge_existing(existing, rows, changed_keys)
    if rows or not output.exists() or not cache_valid(output, config_hash=cfg.config_hash):
        write_with_metadata(panel, output, config_hash=cfg.config_hash)
    warnings = tuple(f"{col}: {reason}" for col, reason in NA_LITE_COLUMNS.items())
    _write_manifest(manifest, cfg=cfg, panel=panel, notes=notes, warnings=warnings)
    _append_run_notes(cfg, notes=notes, output=output, warnings=warnings)
    return LitepanelResult(panel=panel, output_path=output, manifest_path=manifest, run_notes=tuple(notes), warnings=warnings)


def build_lite_stock_day(events: pd.DataFrame, *, code: str, date: str, cfg: BenchConfig | None = None) -> pd.DataFrame:
    code = normalize_code(code)
    date = str(date)
    if events is None or events.empty:
        return _empty_row(code, date, status="empty")
    ev = events.copy()
    if "code" not in ev:
        ev["code"] = code
    if "ts" not in ev:
        return _empty_row(code, date, status="empty", error="events missing ts column")
    life = build_lifecycle(ev, cfg=cfg)
    row = _empty_row(code, date, status="ok")
    metrics = {}
    metrics.update(_ee_lite_metrics(life))
    metrics.update(_kx_lite_metrics(ev, life))
    metrics.update(_ccp_lite_metrics(ev, life, cfg=cfg))
    metrics.update(_activity_metrics(ev, life))
    if metrics.get("lite__message_count", 0):
        metrics["lite__sruns_rhythm_strength"] = float(metrics.get("ccp__sruns_wt", 0.0)) / max(float(metrics["lite__message_count"]), 1.0)
    for key, value in metrics.items():
        if key in row.columns:
            row.loc[0, key] = value
    return row[LITE_PANEL_COLUMNS]


def _ee_lite_metrics(life: pd.DataFrame) -> dict[str, float]:
    if life.empty:
        return {"ee__step1_share": 0.0}
    cancel_ts = pd.to_datetime(life.get("cancel_ts"), errors="coerce")
    submit_ts = pd.to_datetime(life.get("submit_ts"), errors="coerce")
    lag_s = (cancel_ts - submit_ts).dt.total_seconds()
    return {"ee__step1_share": float((cancel_ts.notna() & lag_s.ge(0) & lag_s.lt(1.0)).mean())}


def _kx_lite_metrics(ev: pd.DataFrame, life: pd.DataFrame) -> dict[str, float | pd.NA]:
    orders = int(ev["etype"].eq("order").sum()) if "etype" in ev else 0
    cancels = int(ev["etype"].eq("cancel").sum()) if "etype" in ev else 0
    trades = int(ev["etype"].eq("trade").sum()) if "etype" in ev else 0
    out: dict[str, float | pd.NA] = {
        "kx__otr_day": float((orders + cancels) / max(trades, 1)),
        "kx__burst_count": pd.NA,
        "kx__burst_seconds": pd.NA,
    }
    if life.empty:
        for col in ["kx__short_cancel_lt_1s", "kx__short_cancel_lt_10s", "kx__life_p10", "kx__life_p25", "kx__life_p50", "kx__life_p75", "kx__life_p90"]:
            out[col] = pd.NA
        return out
    cancelled = life["end_state"].astype(str).isin(["cancelled", "partial_cancelled"])
    life_s = pd.to_numeric(life["life_s"], errors="coerce")
    out["kx__short_cancel_lt_1s"] = float((cancelled & life_s.lt(1.0)).mean())
    out["kx__short_cancel_lt_10s"] = float((cancelled & life_s.lt(10.0)).mean())
    quantiles = life_s.dropna().quantile([0.10, 0.25, 0.50, 0.75, 0.90])
    for q, value in quantiles.items():
        out[f"kx__life_p{int(q * 100):02d}"] = float(value)
    return out


def _ccp_lite_metrics(ev: pd.DataFrame, life: pd.DataFrame, *, cfg: BenchConfig | None) -> dict[str, float | pd.NA]:
    messages = ev[ev["etype"].isin(["order", "cancel"])] if "etype" in ev else pd.DataFrame()
    cancels = ev[ev["etype"].eq("cancel")] if "etype" in ev else pd.DataFrame()
    out: dict[str, float | pd.NA] = {
        "ccp__mess": float(len(messages)),
        "ccp__can": float(len(cancels)),
        "ccp__sruns_all": 0.0,
        "ccp__sruns": 0.0,
        "ccp__sruns_msg10": 0.0,
        "ccp__sruns_wt": 0.0,
        "ccp__quoteint": float(len(ev)),
        "ccp__flick": pd.NA,
    }
    if ev.empty or life.empty:
        return out
    params = cfg.method_params("m3_ccp") if cfg is not None else {}
    try:
        runs = _build_runs(ev, life, cfg=cfg, params=params)
    except Exception:
        return out
    if runs.empty:
        return out
    run_len_field = str(params.get("run_min_len_field", "message_count"))
    run_min_len = int(params.get("run_min_len_msg", params.get("run_min_len", 8)))
    length = pd.to_numeric(runs[run_len_field if run_len_field in runs else "message_count"], errors="coerce").fillna(0)
    out["ccp__sruns_all"] = float(len(runs))
    out["ccp__sruns"] = float(length.ge(run_min_len).sum())
    out["ccp__sruns_msg10"] = float(pd.to_numeric(runs["message_count"], errors="coerce").fillna(0).ge(10).sum())
    out["ccp__sruns_wt"] = float((pd.to_numeric(runs["n_orders"], errors="coerce").fillna(0) - 1).clip(lower=0).sum())
    return out


def _activity_metrics(ev: pd.DataFrame, life: pd.DataFrame) -> dict[str, float]:
    orders = ev[ev["etype"].eq("order")] if "etype" in ev else pd.DataFrame()
    cancels = ev[ev["etype"].eq("cancel")] if "etype" in ev else pd.DataFrame()
    trades = ev[ev["etype"].eq("trade")] if "etype" in ev else pd.DataFrame()
    ts = pd.to_datetime(ev["ts"], errors="coerce") if "ts" in ev else pd.Series(dtype="datetime64[ns]")
    active_minutes = max(float((ts.max() - ts.min()).total_seconds() / 60.0) if ts.notna().any() else 0.0, 1.0)
    trade_qty = pd.to_numeric(trades.get("qty", pd.Series(dtype=float)), errors="coerce").fillna(0.0)
    signed_qty = _signed_trade_qty(ev, life)
    submit_qty = pd.to_numeric(life.get("submit_qty", pd.Series(dtype=float)), errors="coerce").fillna(0.0)
    closed = life["end_state"].astype(str).isin(["filled", "cancelled", "partial_cancelled"]) if not life.empty else pd.Series(dtype=bool)
    round_lot = submit_qty.mod(100).eq(0) if not submit_qty.empty else pd.Series(dtype=bool)
    message_count = len(orders) + len(cancels)
    trade_count = len(trades)
    return {
        "lite__order_count": float(len(orders)),
        "lite__cancel_count": float(len(cancels)),
        "lite__trade_count": float(trade_count),
        "lite__message_count": float(message_count),
        "lite__event_count": float(len(ev)),
        "lite__message_per_minute": float(message_count / active_minutes),
        "lite__trade_per_minute": float(trade_count / active_minutes),
        "lite__message_trade_ratio": float(message_count / max(trade_count, 1)),
        "lite__daily_net_traded_ratio": float(signed_qty / max(float(trade_qty.sum()), 1.0)),
        "lite__closure_ratio": float(closed.mean()) if len(closed) else 0.0,
        "lite__avg_order_size": float(submit_qty.mean()) if len(submit_qty) else 0.0,
        "lite__round_lot_share": float(round_lot.mean()) if len(round_lot) else 0.0,
    }


def _signed_trade_qty(ev: pd.DataFrame, life: pd.DataFrame) -> float:
    if ev.empty or life.empty:
        return 0.0
    trades = ev[ev["etype"].eq("trade")].copy()
    if trades.empty:
        return 0.0
    taker = life.set_index("order_id")["is_taker"].astype(bool).to_dict()
    side_by_order = life.set_index("order_id")["side"].astype(str).to_dict()
    bid_taker = trades["bid_id"].map(taker).eq(True)
    ask_taker = trades["ask_id"].map(taker).eq(True)
    trades["taker_order_id"] = 0
    trades.loc[bid_taker, "taker_order_id"] = trades.loc[bid_taker, "bid_id"].astype(int)
    trades.loc[ask_taker & ~bid_taker, "taker_order_id"] = trades.loc[ask_taker & ~bid_taker, "ask_id"].astype(int)
    trades["taker_side"] = trades["taker_order_id"].map(side_by_order).fillna("")
    qty = pd.to_numeric(trades["qty"], errors="coerce").fillna(0.0)
    side = trades["taker_side"].astype(str)
    signed = qty.where(side.eq("B"), -qty.where(side.eq("S"), 0.0))
    return float(signed.sum())


def _build_runs(ev: pd.DataFrame, life: pd.DataFrame, *, cfg: BenchConfig | None, params: dict[str, object]) -> pd.DataFrame:
    if cfg is not None:
        ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    else:
        ensure_reuse_paths()
    from lowlat.runs import build_runs

    runs, _links = build_runs(
        ev,
        life,
        link_window_ms=int(params.get("sruns_link_window_ms", 1000)),
        qty_tol=float(params.get("sruns_qty_tol", 0.0)),
        abs_qty_tol_lots=float(params.get("sruns_abs_qty_tol_lots", 0.0)),
        abs_qty_tol_min_lots=float(params.get("sruns_abs_qty_tol_min_lots", 0.0)),
        price_band_ticks=params.get("sruns_price_band_ticks", None),
        require_same_channel=bool(params.get("sruns_require_same_channel", False)),
    )
    return runs


def _iter_tasks(cfg: BenchConfig, *, code: str | None, date: str | None) -> list[tuple[str, str]]:
    codes = [normalize_code(code)] if code else [normalize_code(str(item["code"])) for item in cfg.stocks]
    dates = [str(date)] if date else cfg.dates
    return [(code_i, date_i) for code_i in codes for date_i in dates]


def _read_existing(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=LITE_PANEL_COLUMNS)
    frame = pd.read_parquet(path)
    for col in LITE_PANEL_COLUMNS:
        if col not in frame:
            frame[col] = pd.NA
    return frame[LITE_PANEL_COLUMNS]


def _has_existing_row(existing: pd.DataFrame, key: tuple[str, str]) -> bool:
    if existing.empty:
        return False
    code, date = key
    mask = existing["code"].astype(str).eq(code) & existing["date"].astype(str).eq(date)
    return bool(mask.any())


def _merge_existing(existing: pd.DataFrame, rows: list[pd.DataFrame], changed_keys: set[tuple[str, str]]) -> pd.DataFrame:
    if rows:
        new = pd.concat(rows, ignore_index=True)
    else:
        new = pd.DataFrame(columns=LITE_PANEL_COLUMNS)
    if existing.empty:
        out = new
    elif new.empty:
        out = existing.copy()
    else:
        old = existing.copy()
        if changed_keys:
            mask = pd.Series(False, index=old.index)
            for code, date in changed_keys:
                mask |= old["code"].astype(str).eq(code) & old["date"].astype(str).eq(date)
            old = old.loc[~mask]
        out = pd.concat([old, new], ignore_index=True)
    for col in LITE_PANEL_COLUMNS:
        if col not in out:
            out[col] = pd.NA
    return out[LITE_PANEL_COLUMNS].sort_values(["date", "code"]).reset_index(drop=True)


def _empty_row(code: str, date: str, *, status: str, error: str = "") -> pd.DataFrame:
    row = {col: pd.NA for col in LITE_PANEL_COLUMNS}
    row.update({"code": normalize_code(code), "date": str(date), "litepanel_status": status, "litepanel_error": error})
    for col in ["lite__order_count", "lite__cancel_count", "lite__trade_count", "lite__message_count", "lite__event_count"]:
        row[col] = 0.0
    return pd.DataFrame([row], columns=LITE_PANEL_COLUMNS)


def _write_manifest(path: Path, *, cfg: BenchConfig, panel: pd.DataFrame, notes: list[dict[str, object]], warnings: Iterable[str]) -> None:
    rows_run = [row for row in notes if row["status"] not in {"skipped"}]
    avg = _mean_elapsed(rows_run)
    lines = [
        "# Litepanel Manifest",
        "",
        f"- generated_at: `{pd.Timestamp.now().isoformat(timespec='seconds')}`",
        f"- config: `{cfg.path}`",
        f"- config_hash: `{cfg.config_hash}`",
        f"- output_rows: `{len(panel)}`",
        f"- latest_run_stock_days: `{len(rows_run)}`",
        f"- latest_run_avg_seconds: `{avg:.4f}`",
        "",
        "## Columns",
        "",
        *[f"- `{col}`" for col in LITE_PANEL_COLUMNS],
        "",
        "## Deferred NA Columns",
        "",
        *[f"- {item}" for item in warnings],
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _append_run_notes(cfg: BenchConfig, *, notes: list[dict[str, object]], output: Path, warnings: Iterable[str]) -> None:
    path = cfg.output_root.parent / "RUN_NOTES.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows_run = [row for row in notes if row["status"] not in {"skipped"}]
    lines = [
        "",
        f"## Litepanel Run {pd.Timestamp.now().isoformat(timespec='seconds')}",
        f"- config: {cfg.path}",
        f"- config_hash: {cfg.config_hash}",
        f"- output: {output}",
        f"- stock_days: {len(rows_run)}",
        f"- avg_elapsed_seconds: {_mean_elapsed(rows_run):.4f}",
    ]
    for row in notes:
        lines.append(f"- {row['code']} {row['date']}: {row['status']} {float(row['elapsed_seconds']):.2f}s {row['error']}")
    lines.append("- deferred_na_columns: " + "; ".join(str(item) for item in warnings))
    with path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def _mean_elapsed(notes: Iterable[dict[str, object]]) -> float:
    values = [float(row["elapsed_seconds"]) for row in notes]
    return float(sum(values) / len(values)) if values else 0.0
