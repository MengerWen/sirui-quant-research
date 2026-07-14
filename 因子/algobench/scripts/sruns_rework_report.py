from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[1]


def _bootstrap() -> None:
    sys.path.insert(0, str(ROOT / "src"))
    sys.path.insert(0, str((ROOT / "../lowlat/src").resolve()))
    sys.path.insert(0, str((ROOT / "../../lv2_snapshot_workspace/src").resolve()))


_bootstrap()

from algobench.config import load_config  # noqa: E402
from algobench.data import build_lifecycle, load_events  # noqa: E402
from lowlat.runs import build_runs  # noqa: E402


WINDOWS = (100, 300, 1000)
RUN_MIN_GRID = (4, 6, 8, 10, 14, 20)
QTY_TOL_GRID = (0.0, 0.1, 0.2, 0.3)
ABS_LOTS_GRID = (0.0, 1.0, 2.0)
PRICE_BAND_GRID = (5, 10, 20)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=str(ROOT / "configs" / "default.yaml"))
    parser.add_argument("--out-dir", default=str(ROOT / "outputs" / "sruns_calibration"))
    parser.add_argument("--quick", action="store_true", help="run a small smoke subset")
    args = parser.parse_args()

    cfg = load_config(args.config)
    out_dir = Path(args.out_dir)
    fig_dir = out_dir / "figures"
    out_dir.mkdir(parents=True, exist_ok=True)
    fig_dir.mkdir(parents=True, exist_ok=True)

    sample = _sample_tasks(cfg, quick=args.quick)
    day_cache: dict[tuple[str, str], tuple[pd.DataFrame, pd.DataFrame]] = {}
    for code, date in sample:
        ev = load_events(code, date, cfg)
        day_cache[(code, date)] = (ev, build_lifecycle(ev, cfg))

    all_rows: list[dict[str, object]] = []
    link_frames: list[pd.DataFrame] = []
    run_frames: list[pd.DataFrame] = []

    for code, date in sample:
        ev, life = day_cache[(code, date)]
        for window in WINDOWS:
            old_ev, old_life = _old_time_shift_placebo(ev, cfg)
            cross_ev, cross_life = _cross_stock_placebo(code, date, ev, life, day_cache)
            offset_map = _time_shift_placebo(ev, window, key=f"{code}-{date}-{window}")
            specs = [
                ("real", ev, life, 0),
                ("offset_placebo", ev, life, offset_map),
                ("old_shift_placebo", old_ev, old_life, 0),
            ]
            if cross_ev is not None and cross_life is not None:
                specs.append(("cross_stock_placebo", cross_ev, cross_life, 0))
            for placebo_kind, events_i, life_i, offset_spec in specs:
                runs, links = build_runs(
                    events_i,
                    life_i,
                    link_window_ms=window,
                    window_offset_ms=offset_spec,
                    qty_tol=0.3,
                    abs_qty_tol_lots=2,
                    price_band_ticks=20,
                    require_same_channel=False,
                    seed_phase="cont",
                )
                all_rows.append(
                    {
                        "code": code,
                        "date": date,
                        "window_ms": window,
                        "placebo": placebo_kind != "real",
                        "placebo_kind": placebo_kind,
                        "runs": len(runs),
                        "links": len(links),
                        "cancels": int((events_i["etype"] == "cancel").sum()),
                    }
                )
                if not links.empty:
                    tmp_links = links.copy()
                    tmp_links["code"] = code
                    tmp_links["date"] = date
                    tmp_links["window_ms"] = window
                    tmp_links["placebo"] = placebo_kind != "real"
                    tmp_links["placebo_kind"] = placebo_kind
                    link_frames.append(tmp_links)
                if not runs.empty:
                    tmp_runs = runs.copy()
                    tmp_runs["date"] = date
                    tmp_runs["window_ms"] = window
                    tmp_runs["placebo"] = placebo_kind != "real"
                    tmp_runs["placebo_kind"] = placebo_kind
                    run_frames.append(tmp_runs)

    summary = pd.DataFrame(all_rows)
    links = pd.concat(link_frames, ignore_index=True) if link_frames else pd.DataFrame()
    runs = pd.concat(run_frames, ignore_index=True) if run_frames else pd.DataFrame()
    summary.to_parquet(out_dir / "superset_summary.parquet", index=False)
    links.to_parquet(out_dir / "superset_links.parquet", index=False)
    runs.to_parquet(out_dir / "superset_runs.parquet", index=False)

    placebo_comparison = _placebo_comparison(summary)
    placebo_comparison.to_parquet(out_dir / "placebo_comparison.parquet", index=False)
    decisions = _decision_tables(summary, links, runs)
    decisions["placebo_comparison"] = placebo_comparison

    preliminary_params, selection_log = _select_link_rule(decisions["axis_excess"], links)
    pre_guard = _small_order_guard_diagnostic(links, summary, preliminary_params)
    if _guard_required(pre_guard):
        preliminary_params["sruns_abs_qty_tol_min_lots"] = 2.0
        selection_log.append("small-order guard: abs-effective excess is materially weaker than the selected-rule excess; enabled abs_qty_tol_min_lots=2.0.")
    else:
        preliminary_params["sruns_abs_qty_tol_min_lots"] = 0.0
        selection_log.append("small-order guard: abs-effective links did not materially underperform; no minimum-size guard enabled.")
    exact_variants = _confirmation_variants(preliminary_params)
    exact_runs, exact_links, exact_summary = _run_exact_variants(day_cache, exact_variants)
    exact_runs.to_parquet(out_dir / "confirmation_runs.parquet", index=False)
    exact_links.to_parquet(out_dir / "confirmation_links.parquet", index=False)
    exact_summary.to_parquet(out_dir / "confirmation_summary.parquet", index=False)
    coverage, stability = _coverage_stability_from_exact_runs(exact_runs, day_cache)
    decisions["coverage"] = coverage
    decisions["stability_heatmap"] = stability
    selected_params, length_log = _select_frozen_params(preliminary_params, coverage, stability)
    small_guard = _small_order_guard_diagnostic(links, summary, selected_params)
    price_layers = _price_layer_diagnostic(links, selected_params, day_cache)
    true_run_check = _true_run_confirmation_table(exact_summary, selected_params)
    decisions["small_order_guard"] = small_guard
    decisions["price_layer_diagnostic"] = price_layers
    decisions["true_run_confirmation"] = true_run_check
    selection_log.extend(length_log)
    for name, frame in decisions.items():
        frame.to_parquet(out_dir / f"{name}.parquet", index=False)

    _fig_a(decisions["axis_excess"], fig_dir / "fig_a_excess_curves.png")
    _fig_b(links, fig_dir / "fig_b_superset_distributions.png")
    _fig_c(runs, fig_dir / "fig_c_length_survival.png")
    _fig_d(decisions["coverage"], fig_dir / "fig_d_coverage.png")
    _fig_e(decisions["stability_heatmap"], fig_dir / "fig_e_stability_heatmap.png")
    case_paths = _fig_f_cases(links, fig_dir)

    payload = {
        "sample_tasks": [{"code": c, "date": d} for c, d in sample],
        "selected_params": selected_params,
        "selection_log": selection_log,
        "figure_paths": {
            "A": str(fig_dir / "fig_a_excess_curves.png"),
            "B": str(fig_dir / "fig_b_superset_distributions.png"),
            "C": str(fig_dir / "fig_c_length_survival.png"),
            "D": str(fig_dir / "fig_d_coverage.png"),
            "E": str(fig_dir / "fig_e_stability_heatmap.png"),
            "F": [str(p) for p in case_paths],
        },
        "notes": [
            "Parameter selection uses structural diagnostics only; no return IC is read.",
            "Full mode samples 2 stocks per liquidity stratum and 3 dates, matching PLAN 3.2.",
            "Quick mode is only for code-path verification.",
        ],
    }
    (out_dir / "summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_markdown(out_dir / "REPORT.md", payload, decisions)
    print(json.dumps(payload, ensure_ascii=True, indent=2))
    return 0


def _sample_tasks(cfg, *, quick: bool) -> list[tuple[str, str]]:
    by_stratum: dict[str, list[str]] = {"high": [], "medium": [], "low": []}
    for item in cfg.stocks:
        by_stratum.setdefault(str(item.get("stratum", "")), []).append(str(item["code"]).zfill(6))
    per_stratum = 1 if quick else 2
    dates = cfg.dates[: (1 if quick else 3)]
    codes: list[str] = []
    for stratum in ("high", "medium", "low"):
        codes.extend(by_stratum.get(stratum, [])[:per_stratum])
    if quick:
        codes = codes[:2]
    return [(code, date) for code in codes for date in dates]


def _time_shift_placebo(events: pd.DataFrame, link_window_ms: int, *, key: str) -> dict[int, int]:
    rng = np.random.default_rng(_stable_seed(key))
    cancels = events[events["etype"].astype(str).eq("cancel")]
    offsets: dict[int, int] = {}
    for cancel in cancels.itertuples(index=False):
        cancel_ts = pd.Timestamp(cancel.ts)
        event_pos = int(cancel.event_pos)
        offsets[event_pos] = _draw_valid_offset_ms(cancel_ts, int(link_window_ms), rng)
    return offsets


def _old_time_shift_placebo(events: pd.DataFrame, cfg) -> tuple[pd.DataFrame, pd.DataFrame]:
    shifted = events.copy()
    cancel_mask = shifted["etype"].astype(str).eq("cancel")
    shifted.loc[cancel_mask, "ts"] = pd.to_datetime(shifted.loc[cancel_mask, "ts"]) + pd.to_timedelta(17, unit="s")
    shifted = shifted.sort_values(["ts", "channel_no", "seq"]).reset_index(drop=True)
    shifted["event_pos"] = np.arange(len(shifted))
    return shifted, build_lifecycle(shifted, cfg)


def _cross_stock_placebo(
    code: str,
    date: str,
    events: pd.DataFrame,
    lifecycle: pd.DataFrame,
    day_cache: dict[tuple[str, str], tuple[pd.DataFrame, pd.DataFrame]],
) -> tuple[pd.DataFrame | None, pd.DataFrame | None]:
    same_date = sorted((other_code, other_date) for other_code, other_date in day_cache if other_date == date and other_code != code)
    if not same_date:
        return None, None
    pair_code, pair_date = same_date[_stable_seed(f"{code}-{date}-cross") % len(same_date)]
    pair_events, pair_lifecycle = day_cache[(pair_code, pair_date)]
    id_offset = 10_000_000_000
    seq_offset = 100_000_000

    a_cancels = events[events["etype"].astype(str).eq("cancel")].copy()
    b_events = pair_events[pair_events["etype"].astype(str).isin(["order", "trade"])].copy()
    for col in ["order_id", "bid_id", "ask_id"]:
        if col in b_events.columns:
            values = pd.to_numeric(b_events[col], errors="coerce").fillna(0).astype("int64")
            b_events[col] = np.where(values.gt(0), values + id_offset, values)
    if "seq" in b_events.columns:
        b_events["seq"] = pd.to_numeric(b_events["seq"], errors="coerce").fillna(0).astype("int64") + seq_offset

    mixed_events = pd.concat([a_cancels, b_events], ignore_index=True, sort=False)
    mixed_events = mixed_events.sort_values(["ts", "channel_no", "seq"]).reset_index(drop=True)
    mixed_events["event_pos"] = np.arange(len(mixed_events))

    b_life = _shift_lifecycle_ids(pair_lifecycle, id_offset=id_offset, seq_offset=seq_offset)
    mixed_life = pd.concat([lifecycle, b_life], ignore_index=True, sort=False)
    mixed_life.attrs["cross_stock_pair_code"] = pair_code
    return mixed_events, mixed_life


def _shift_lifecycle_ids(lifecycle: pd.DataFrame, *, id_offset: int, seq_offset: int) -> pd.DataFrame:
    shifted = lifecycle.copy()
    if "order_id" in shifted.columns:
        shifted["order_id"] = pd.to_numeric(shifted["order_id"], errors="coerce").fillna(0).astype("int64") + id_offset
    for col in ["submit_seq", "cancel_seq"]:
        if col in shifted.columns:
            values = pd.to_numeric(shifted[col], errors="coerce").fillna(0).astype("int64")
            shifted[col] = np.where(values.gt(0), values + seq_offset, values)
    if "trade_seqs" in shifted.columns:
        shifted["trade_seqs"] = shifted["trade_seqs"].map(lambda seqs: [int(x) + seq_offset for x in seqs] if isinstance(seqs, list) else seqs)
    if "trades" in shifted.columns:
        shifted["trades"] = shifted["trades"].map(lambda trades: [_shift_trade_record(x, seq_offset) for x in trades] if isinstance(trades, list) else trades)
    return shifted


def _shift_trade_record(record: object, seq_offset: int) -> object:
    if not isinstance(record, dict):
        return record
    out = dict(record)
    if "seq" in out:
        out["seq"] = int(out["seq"]) + seq_offset
    return out


def _stable_seed(key: str) -> int:
    return int(hashlib.blake2b(key.encode("utf-8"), digest_size=8).hexdigest(), 16) % (2**32)


def _draw_valid_offset_ms(cancel_ts: pd.Timestamp, link_window_ms: int, rng: np.random.Generator) -> int:
    for _ in range(256):
        magnitude = int(rng.integers(5_000, 120_001))
        sign = -1 if int(rng.integers(0, 2)) == 0 else 1
        offset = sign * magnitude
        if _window_inside_continuous_session(cancel_ts + pd.to_timedelta(offset, unit="ms"), link_window_ms):
            return offset
    for offset in (5_000, -5_000, 120_000, -120_000):
        if _window_inside_continuous_session(cancel_ts + pd.to_timedelta(offset, unit="ms"), link_window_ms):
            return offset
    return 0


def _window_inside_continuous_session(start_ts: pd.Timestamp, link_window_ms: int) -> bool:
    end_ts = start_ts + pd.to_timedelta(link_window_ms, unit="ms")
    day = start_ts.normalize()
    sessions = [
        (day + pd.Timedelta(hours=9, minutes=30), day + pd.Timedelta(hours=11, minutes=30)),
        (day + pd.Timedelta(hours=13), day + pd.Timedelta(hours=14, minutes=57)),
    ]
    return any(start_ts >= left and end_ts <= right for left, right in sessions)


def _placebo_comparison(summary: pd.DataFrame) -> pd.DataFrame:
    grouped = summary.groupby(["window_ms", "placebo_kind"], as_index=False)[["links", "cancels"]].sum()
    grouped["link_rate"] = np.where(grouped["cancels"].gt(0), grouped["links"] / grouped["cancels"], 0.0)
    real = grouped[grouped["placebo_kind"].eq("real")][["window_ms", "link_rate"]].rename(columns={"link_rate": "real_link_rate"})
    out = grouped.merge(real, on="window_ms", how="left")
    out["excess_vs_real"] = out["real_link_rate"] - out["link_rate"]
    return out.sort_values(["window_ms", "placebo_kind"]).reset_index(drop=True)


def _select_link_rule(axis_excess: pd.DataFrame, links: pd.DataFrame) -> tuple[dict[str, object], list[str]]:
    log: list[str] = []
    if axis_excess.empty:
        raise RuntimeError("axis_excess is empty; cannot select sruns parameters")

    qty_tol = float(_saturation_value(axis_excess, "qty_tol", QTY_TOL_GRID, log))
    abs_lots = float(_saturation_value(axis_excess, "abs_qty_tol_lots", ABS_LOTS_GRID, log))
    price_band = int(_saturation_value(axis_excess, "price_band_ticks", PRICE_BAND_GRID, log))

    channel_part = axis_excess[axis_excess["axis"].eq("same_channel")].copy()
    if channel_part.empty:
        same_channel = False
        log.append("same_channel: no rows found; default False.")
    else:
        channel_scores = channel_part.groupby("value")["excess_rate"].mean().to_dict()
        false_score = float(channel_scores.get("False", channel_scores.get(False, 0.0)))
        true_score = float(channel_scores.get("True", channel_scores.get(True, 0.0)))
        same_channel = bool(true_score > false_score * 1.05)
        log.append(
            f"same_channel: False avg excess={false_score:.6f}, True avg excess={true_score:.6f}; "
            f"selected {same_channel} because True must improve excess by >5% to justify the constraint."
        )

    purity = _purity_snapshot(links, qty_tol=qty_tol, abs_lots=abs_lots, price_band=price_band, same_channel=same_channel)
    for row in purity.to_dict(orient="records"):
        log.append(
            f"purity {row['label']}: links={int(row['links'])}, lag<200ms={float(row['purity_200ms']):.3f}, "
            f"lag<50ms={float(row['purity_50ms']):.3f}."
        )

    return (
        {
            "sruns_qty_tol": qty_tol,
            "sruns_abs_qty_tol_lots": abs_lots,
            "sruns_price_band_ticks": price_band,
            "sruns_require_same_channel": same_channel,
        },
        log,
    )


def _saturation_value(axis_excess: pd.DataFrame, axis: str, values: tuple[object, ...], log: list[str], *, threshold: float = 0.95) -> object:
    part = axis_excess[axis_excess["axis"].eq(axis)].copy()
    if part.empty:
        value = values[-1]
        log.append(f"{axis}: no rows found; fallback to {value}.")
        return value
    scores = part.groupby("value")["excess_rate"].mean().to_dict()
    parsed_scores = {value: float(scores.get(str(value), scores.get(value, 0.0))) for value in values}
    max_score = max(parsed_scores.values())
    cutoff = max_score * threshold
    for value in values:
        if parsed_scores[value] >= cutoff:
            log.append(
                f"{axis}: scores={_format_score_dict(parsed_scores)}, max={max_score:.6f}, "
                f"95% cutoff={cutoff:.6f}; selected saturation point {value}."
            )
            return value
    value = values[-1]
    log.append(f"{axis}: selected fallback {value}; scores={_format_score_dict(parsed_scores)}.")
    return value


def _format_score_dict(scores: dict[object, float]) -> str:
    return "{" + ", ".join(f"{key}: {value:.6f}" for key, value in scores.items()) + "}"


def _purity_snapshot(
    links: pd.DataFrame,
    *,
    qty_tol: float,
    abs_lots: float,
    price_band: int | None,
    same_channel: bool,
) -> pd.DataFrame:
    if links.empty:
        return pd.DataFrame(columns=["label", "links", "purity_200ms", "purity_50ms"])
    real = links[links["placebo_kind"].eq("real")].copy()
    rows = []
    specs = [
        ("exact_qty_baseline", {"qty_tol": 0.0, "abs_lots": 0.0, "price_band": price_band, "same_channel": same_channel}),
        ("selected_rule", {"qty_tol": qty_tol, "abs_lots": abs_lots, "price_band": price_band, "same_channel": same_channel}),
    ]
    for label, kwargs in specs:
        part = real[_passes(real, **kwargs)].copy()
        rows.append(
            {
                "label": label,
                "links": int(len(part)),
                "purity_200ms": float(pd.to_numeric(part["lag_ms"], errors="coerce").lt(200).mean()) if len(part) else 0.0,
                "purity_50ms": float(pd.to_numeric(part["lag_ms"], errors="coerce").lt(50).mean()) if len(part) else 0.0,
            }
        )
    return pd.DataFrame(rows)


def _confirmation_variants(preliminary: dict[str, object]) -> list[dict[str, object]]:
    qty = float(preliminary["sruns_qty_tol"])
    abs_lots = float(preliminary["sruns_abs_qty_tol_lots"])
    abs_min_lots = float(preliminary.get("sruns_abs_qty_tol_min_lots", 0.0))
    price = int(preliminary["sruns_price_band_ticks"])
    same_channel = bool(preliminary["sruns_require_same_channel"])

    variants = [
        {"label": "selected_link_rule", "qty_tol": qty, "abs_lots": abs_lots, "abs_min_lots": abs_min_lots, "price_band": price, "same_channel": same_channel},
        {"label": "legacy_exact_no_band", "qty_tol": 0.0, "abs_lots": 0.0, "abs_min_lots": 0.0, "price_band": None, "same_channel": False},
    ]
    for label, grid, value in [
        ("qty_neighbor", QTY_TOL_GRID, qty),
        ("abs_neighbor", ABS_LOTS_GRID, abs_lots),
        ("price_neighbor", PRICE_BAND_GRID, price),
    ]:
        neighbor = _nearest_lower(grid, value)
        if neighbor is None:
            neighbor = _nearest_higher(grid, value)
        if neighbor is not None:
            row = {"label": label, "qty_tol": qty, "abs_lots": abs_lots, "abs_min_lots": abs_min_lots, "price_band": price, "same_channel": same_channel}
            if label == "qty_neighbor":
                row["qty_tol"] = float(neighbor)
            elif label == "abs_neighbor":
                row["abs_lots"] = float(neighbor)
            else:
                row["price_band"] = int(neighbor)
            variants.append(row)
    variants.append({"label": "channel_neighbor", "qty_tol": qty, "abs_lots": abs_lots, "abs_min_lots": abs_min_lots, "price_band": price, "same_channel": not same_channel})
    return variants


def _nearest_lower(grid: tuple[object, ...], value: object) -> object | None:
    numeric = [x for x in grid if float(x) < float(value)]
    return numeric[-1] if numeric else None


def _nearest_higher(grid: tuple[object, ...], value: object) -> object | None:
    numeric = [x for x in grid if float(x) > float(value)]
    return numeric[0] if numeric else None


def _run_exact_variants(
    day_cache: dict[tuple[str, str], tuple[pd.DataFrame, pd.DataFrame]],
    variants: list[dict[str, object]],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    run_frames: list[pd.DataFrame] = []
    link_frames: list[pd.DataFrame] = []
    summary_rows: list[dict[str, object]] = []
    for variant in variants:
        for window in WINDOWS:
            for (code, date), (ev, life) in day_cache.items():
                runs, links = build_runs(
                    ev,
                    life,
                    link_window_ms=window,
                    qty_tol=float(variant["qty_tol"]),
                    abs_qty_tol_lots=float(variant["abs_lots"]),
                    abs_qty_tol_min_lots=float(variant.get("abs_min_lots", 0.0)),
                    price_band_ticks=variant["price_band"],
                    require_same_channel=bool(variant["same_channel"]),
                    seed_phase="cont",
                )
                meta = {
                    "label": variant["label"],
                    "code": code,
                    "date": date,
                    "window_ms": int(window),
                    "qty_tol": float(variant["qty_tol"]),
                    "abs_qty_tol_lots": float(variant["abs_lots"]),
                    "abs_qty_tol_min_lots": float(variant.get("abs_min_lots", 0.0)),
                    "price_band_ticks": pd.NA if variant["price_band"] is None else int(variant["price_band"]),
                    "same_channel": bool(variant["same_channel"]),
                }
                summary_rows.append({**meta, "runs": int(len(runs)), "links": int(len(links))})
                if not runs.empty:
                    run_frames.append(runs.assign(**meta))
                if not links.empty:
                    link_frames.append(links.assign(**meta))
    return (
        pd.concat(run_frames, ignore_index=True) if run_frames else pd.DataFrame(),
        pd.concat(link_frames, ignore_index=True) if link_frames else pd.DataFrame(),
        pd.DataFrame(summary_rows),
    )


def _coverage_stability_from_exact_runs(
    exact_runs: pd.DataFrame,
    day_cache: dict[tuple[str, str], tuple[pd.DataFrame, pd.DataFrame]],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    stock_days = pd.DataFrame([{"code": code, "date": date} for code, date in day_cache])
    bucket_universe = _bucket_universe(day_cache)
    coverage_rows: list[dict[str, object]] = []
    stability_rows: list[dict[str, object]] = []
    selected_runs = exact_runs[exact_runs["label"].eq("selected_link_rule")].copy() if not exact_runs.empty else pd.DataFrame()
    for window in WINDOWS:
        window_runs = selected_runs[selected_runs["window_ms"].eq(window)].copy() if not selected_runs.empty else pd.DataFrame()
        for n in RUN_MIN_GRID:
            part = window_runs[window_runs["message_count"].astype(int).ge(n)].copy() if not window_runs.empty else pd.DataFrame()
            nonzero = part.groupby(["code", "date"]).size().rename("runs").reset_index() if not part.empty else pd.DataFrame(columns=["code", "date", "runs"])
            merged = stock_days.merge(nonzero, on=["code", "date"], how="left").fillna({"runs": 0})
            if part.empty:
                nonzero_bucket_share = 0.0
            else:
                tmp = part.copy()
                tmp["bucket_ts"] = pd.to_datetime(tmp["start_ts"]).dt.floor("60s")
                nonzero_buckets = tmp[["code", "date", "bucket_ts"]].drop_duplicates()
                nonzero_bucket_share = len(nonzero_buckets) / len(bucket_universe) if len(bucket_universe) else 0.0
            coverage_rows.append(
                {
                    "window_ms": int(window),
                    "run_min_len_msg": int(n),
                    "nonzero_stock_day_share": float((merged["runs"] > 0).mean()) if len(merged) else 0.0,
                    "nonzero_60s_bucket_share": float(nonzero_bucket_share),
                    "runs": int(len(part)),
                }
            )
            daily = part.groupby(["date", "code"]).size().rename("value").reset_index() if not part.empty else pd.DataFrame(columns=["date", "code", "value"])
            cors = []
            dates = sorted(stock_days["date"].unique())
            for left, right in zip(dates, dates[1:]):
                a = daily[daily["date"].eq(left)][["code", "value"]]
                b = daily[daily["date"].eq(right)][["code", "value"]]
                joined = stock_days[stock_days["date"].eq(left)][["code"]].drop_duplicates()
                joined = joined.merge(a, on="code", how="left").merge(b, on="code", how="left", suffixes=("_l", "_r")).fillna(0)
                if len(joined) >= 2:
                    corr = joined["value_l"].corr(joined["value_r"], method="spearman")
                    cors.append(float(corr) if pd.notna(corr) else 0.0)
            stability_rows.append({"window_ms": int(window), "run_min_len_msg": int(n), "lag1_spearman": float(np.mean(cors)) if cors else 0.0})
    return pd.DataFrame(coverage_rows), pd.DataFrame(stability_rows)


def _bucket_universe(day_cache: dict[tuple[str, str], tuple[pd.DataFrame, pd.DataFrame]]) -> pd.DataFrame:
    frames = []
    for (code, date), (ev, _life) in day_cache.items():
        tmp = ev[["ts"]].copy()
        tmp["code"] = code
        tmp["date"] = date
        tmp["bucket_ts"] = pd.to_datetime(tmp["ts"]).dt.floor("60s")
        frames.append(tmp[["code", "date", "bucket_ts"]].drop_duplicates())
    return pd.concat(frames, ignore_index=True).drop_duplicates() if frames else pd.DataFrame(columns=["code", "date", "bucket_ts"])


def _select_frozen_params(
    preliminary: dict[str, object],
    coverage: pd.DataFrame,
    stability: pd.DataFrame,
) -> tuple[dict[str, object], list[str]]:
    log: list[str] = []
    merged = coverage.merge(stability, on=["window_ms", "run_min_len_msg"], how="left")
    eligible = merged[merged["nonzero_stock_day_share"].ge(0.80)].copy()
    if eligible.empty:
        row = merged.sort_values(["nonzero_stock_day_share", "lag1_spearman"], ascending=False).iloc[0]
        log.append("coverage/stability: no row reached 80% stock-day coverage; selected best available row.")
    else:
        max_n = int(eligible["run_min_len_msg"].max())
        plateau = eligible[eligible["run_min_len_msg"].eq(max_n)].copy()
        best = float(plateau["lag1_spearman"].max())
        plateau = plateau[plateau["lag1_spearman"].ge(best - 0.10)].copy()
        plateau["window_preference"] = plateau["window_ms"].map({300: 0, 1000: 1, 100: 2}).fillna(3)
        row = plateau.sort_values(["window_preference", "lag1_spearman"], ascending=[True, False]).iloc[0]
        log.append(
            f"coverage/stability: max N with stock-day coverage >=80% is {max_n}; "
            f"platform best lag1={best:.3f}, selected window={int(row['window_ms'])} "
            f"with lag1={float(row['lag1_spearman']):.3f} and coverage={float(row['nonzero_stock_day_share']):.3f}."
        )
    selected = dict(preliminary)
    selected["sruns_link_window_ms"] = int(row["window_ms"])
    selected["run_min_len_msg"] = int(row["run_min_len_msg"])
    return selected, log


def _small_order_guard_diagnostic(links: pd.DataFrame, summary: pd.DataFrame, selected: dict[str, object]) -> pd.DataFrame:
    if links.empty:
        return pd.DataFrame()
    q = float(selected["sruns_qty_tol"])
    abs_lots = float(selected["sruns_abs_qty_tol_lots"])
    abs_min_lots = float(selected.get("sruns_abs_qty_tol_min_lots", 0.0))
    price_band = int(selected["sruns_price_band_ticks"])
    same_channel = bool(selected["sruns_require_same_channel"])
    rows = []
    totals = summary[summary["placebo_kind"].isin(["real", "offset_placebo"])].groupby(["window_ms", "placebo_kind"], as_index=False)["cancels"].sum()
    for window in WINDOWS:
        window_links = links[links["window_ms"].eq(window)].copy()
        passed = window_links[_passes(window_links, qty_tol=q, abs_lots=abs_lots, abs_min_lots=abs_min_lots, price_band=price_band, same_channel=same_channel)].copy()
        if passed.empty:
            continue
        qty_base = pd.to_numeric(passed["from_cancel_qty"], errors="coerce").abs()
        abs_effective = passed[pd.to_numeric(passed["d_qty"], errors="coerce").abs().gt(q * qty_base)].copy()
        for label, part in [("selected_all", passed), ("abs_tol_effective", abs_effective)]:
            for kind in ["real", "offset_placebo"]:
                sub = part[part["placebo_kind"].eq(kind)]
                denom = int(totals[(totals["window_ms"].eq(window)) & (totals["placebo_kind"].eq(kind))]["cancels"].sum())
                rows.append(
                    {
                        "window_ms": int(window),
                        "group": label,
                        "placebo_kind": kind,
                        "links": int(len(sub)),
                        "link_rate": float(len(sub) / denom) if denom else 0.0,
                        "purity_200ms": float(pd.to_numeric(sub["lag_ms"], errors="coerce").lt(200).mean()) if len(sub) else 0.0,
                    }
                )
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    pivot = out.pivot_table(index=["window_ms", "group"], columns="placebo_kind", values="link_rate", fill_value=0).reset_index()
    pivot["excess_rate"] = pivot.get("real", 0.0) - pivot.get("offset_placebo", 0.0)
    return out.merge(pivot[["window_ms", "group", "excess_rate"]], on=["window_ms", "group"], how="left")


def _guard_required(guard: pd.DataFrame) -> bool:
    if guard.empty:
        return False
    rows = guard[guard["placebo_kind"].eq("real")].copy()
    if rows.empty:
        return False
    selected = rows[rows["group"].eq("selected_all")][["window_ms", "excess_rate", "purity_200ms"]].rename(
        columns={"excess_rate": "selected_excess", "purity_200ms": "selected_purity"}
    )
    abs_rows = rows[rows["group"].eq("abs_tol_effective")][["window_ms", "excess_rate", "purity_200ms"]].rename(
        columns={"excess_rate": "abs_excess", "purity_200ms": "abs_purity"}
    )
    merged = selected.merge(abs_rows, on="window_ms", how="inner")
    if merged.empty:
        return False
    weak_excess = merged["abs_excess"].lt(merged["selected_excess"] * 0.25)
    weak_purity = merged["abs_purity"].lt(merged["selected_purity"] - 0.10)
    return bool((weak_excess | weak_purity).any())


def _price_layer_diagnostic(
    links: pd.DataFrame,
    selected: dict[str, object],
    day_cache: dict[tuple[str, str], tuple[pd.DataFrame, pd.DataFrame]],
) -> pd.DataFrame:
    if links.empty:
        return pd.DataFrame()
    layers = _stock_day_price_layers(day_cache)
    q = float(selected["sruns_qty_tol"])
    abs_lots = float(selected["sruns_abs_qty_tol_lots"])
    abs_min_lots = float(selected.get("sruns_abs_qty_tol_min_lots", 0.0))
    price_band = int(selected["sruns_price_band_ticks"])
    same_channel = bool(selected["sruns_require_same_channel"])
    passed = links[_passes(links, qty_tol=q, abs_lots=abs_lots, abs_min_lots=abs_min_lots, price_band=price_band, same_channel=same_channel)].copy()
    passed = passed.merge(layers, on=["code", "date"], how="left")
    rows = []
    for keys, part in passed.groupby(["window_ms", "price_layer", "placebo_kind"], dropna=False):
        window, layer, kind = keys
        rows.append({"window_ms": int(window), "price_layer": str(layer), "placebo_kind": kind, "links": int(len(part))})
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    pivot = out.pivot_table(index=["window_ms", "price_layer"], columns="placebo_kind", values="links", fill_value=0).reset_index()
    pivot["excess_links"] = pivot.get("real", 0) - pivot.get("offset_placebo", 0)
    return out.merge(pivot[["window_ms", "price_layer", "excess_links"]], on=["window_ms", "price_layer"], how="left")


def _stock_day_price_layers(day_cache: dict[tuple[str, str], tuple[pd.DataFrame, pd.DataFrame]]) -> pd.DataFrame:
    rows = []
    for (code, date), (ev, _life) in day_cache.items():
        trades = ev[ev["etype"].astype(str).eq("trade")]
        source = trades if not trades.empty else ev[ev["price_tick"].astype(float).gt(0)]
        close_tick = float(pd.to_numeric(source["price_tick"], errors="coerce").dropna().iloc[-1]) if not source.empty else np.nan
        rows.append({"code": code, "date": date, "close_price": close_tick / 100.0 if pd.notna(close_tick) else np.nan})
    frame = pd.DataFrame(rows)
    if frame["close_price"].notna().sum() >= 3:
        ranks = frame["close_price"].rank(method="first")
        frame["price_layer"] = pd.qcut(ranks, q=3, labels=["low", "mid", "high"])
    else:
        frame["price_layer"] = "unknown"
    return frame


def _true_run_confirmation_table(exact_summary: pd.DataFrame, selected: dict[str, object]) -> pd.DataFrame:
    if exact_summary.empty:
        return exact_summary
    window = int(selected["sruns_link_window_ms"])
    out = exact_summary[exact_summary["window_ms"].eq(window)].groupby("label", as_index=False)[["runs", "links"]].sum()
    out["rank_by_links"] = out["links"].rank(method="dense", ascending=False).astype(int)
    return out.sort_values(["rank_by_links", "label"]).reset_index(drop=True)


def _passes(
    frame: pd.DataFrame,
    *,
    qty_tol: float,
    abs_lots: float,
    price_band: int | None,
    same_channel: bool,
    abs_min_lots: float = 0.0,
) -> pd.Series:
    if frame.empty:
        return pd.Series(dtype=bool)
    qty_base = (frame["target_qty"].astype(float) - frame["d_qty"].astype(float)).abs()
    abs_allowance = np.where(qty_base.ge(abs_min_lots * 100.0), abs_lots * 100.0, 0.0)
    qty_ok = frame["d_qty"].abs().le(np.maximum(qty_tol * qty_base, abs_allowance))
    price_ok = pd.Series(True, index=frame.index) if price_band is None else frame["d_price_ticks"].abs().le(int(price_band))
    channel_ok = pd.Series(True, index=frame.index) if not same_channel else frame["same_channel"].astype(bool)
    return qty_ok & price_ok & channel_ok


def _decision_tables(summary: pd.DataFrame, links: pd.DataFrame, runs: pd.DataFrame) -> dict[str, pd.DataFrame]:
    keep_kinds = ["real", "offset_placebo"]
    summary = summary[summary["placebo_kind"].isin(keep_kinds)].copy()
    if not links.empty and "placebo_kind" in links.columns:
        links = links[links["placebo_kind"].isin(keep_kinds)].copy()
    if not runs.empty and "placebo_kind" in runs.columns:
        runs = runs[runs["placebo_kind"].isin(keep_kinds)].copy()
    axis_rows = []
    axes = [
        ("qty_tol", [0.0, 0.1, 0.2, 0.3], {"abs_lots": 0.0, "price_band": 20, "same_channel": False}),
        ("abs_qty_tol_lots", [0.0, 1.0, 2.0], {"qty_tol": 0.1, "price_band": 20, "same_channel": False}),
        ("price_band_ticks", [5, 10, 20], {"qty_tol": 0.1, "abs_lots": 1.0, "same_channel": False}),
        ("same_channel", [False, True], {"qty_tol": 0.1, "abs_lots": 1.0, "price_band": 10}),
    ]
    total = summary.groupby(["window_ms", "placebo"], as_index=False)["cancels"].sum()
    for axis, values, fixed in axes:
        for value in values:
            kwargs = {
                "qty_tol": float(fixed.get("qty_tol", value if axis == "qty_tol" else 0.0)),
                "abs_lots": float(fixed.get("abs_lots", value if axis == "abs_qty_tol_lots" else 0.0)),
                "price_band": None if axis == "price_band_ticks" and value is None else int(fixed.get("price_band", value if axis == "price_band_ticks" else 20)),
                "same_channel": bool(fixed.get("same_channel", value if axis == "same_channel" else False)),
            }
            for (window, placebo), part in links.groupby(["window_ms", "placebo"], dropna=False):
                passed = int(_passes(part, **kwargs).sum())
                denom = int(total[(total["window_ms"].eq(window)) & (total["placebo"].eq(placebo))]["cancels"].sum())
                axis_rows.append(
                    {
                        "axis": axis,
                        "value": str(value),
                        "window_ms": int(window),
                        "placebo": bool(placebo),
                        "link_rate": passed / denom if denom else 0.0,
                    }
                )
    axis_df = pd.DataFrame(axis_rows)
    if not axis_df.empty:
        pivot = axis_df.pivot_table(index=["axis", "value", "window_ms"], columns="placebo", values="link_rate", fill_value=0).reset_index()
        pivot.columns = ["axis", "value", "window_ms", "real_rate", "placebo_rate"]
        pivot["excess_rate"] = pivot["real_rate"] - pivot["placebo_rate"]
        axis_df = pivot

    coverage_rows = []
    stability_rows = []
    if not runs.empty:
        real_runs = runs[~runs["placebo"].astype(bool)].copy()
        for n in RUN_MIN_GRID:
            part = real_runs[real_runs["message_count"].astype(int).ge(n)]
            stock_days = real_runs[["code", "date"]].drop_duplicates()
            nonzero = part.groupby(["code", "date"]).size().rename("runs").reset_index()
            merged = stock_days.merge(nonzero, on=["code", "date"], how="left").fillna({"runs": 0})
            coverage_rows.append(
                {
                    "run_min_len_msg": n,
                    "nonzero_stock_day_share": float((merged["runs"] > 0).mean()) if len(merged) else 0.0,
                    "runs": int(len(part)),
                }
            )
        for window in WINDOWS:
            for n in RUN_MIN_GRID:
                part = real_runs[(real_runs["window_ms"].eq(window)) & (real_runs["message_count"].astype(int).ge(n))]
                daily = part.groupby(["date", "code"]).size().rename("value").reset_index()
                cors = []
                for left, right in zip(sorted(daily["date"].unique()), sorted(daily["date"].unique())[1:]):
                    a = daily[daily["date"].eq(left)][["code", "value"]]
                    b = daily[daily["date"].eq(right)][["code", "value"]]
                    joined = a.merge(b, on="code", how="outer", suffixes=("_l", "_r")).fillna(0)
                    if len(joined) >= 2:
                        corr = joined["value_l"].corr(joined["value_r"], method="spearman")
                        cors.append(float(corr) if pd.notna(corr) else 0.0)
                stability_rows.append({"window_ms": window, "run_min_len_msg": n, "lag1_spearman": float(np.mean(cors)) if cors else 0.0})
    return {
        "axis_excess": axis_df,
        "coverage": pd.DataFrame(coverage_rows),
        "stability_heatmap": pd.DataFrame(stability_rows),
    }


def _fig_a(axis_df: pd.DataFrame, path: Path) -> None:
    fig, axes = plt.subplots(2, 2, figsize=(12, 8), constrained_layout=True)
    for ax, (axis_name, part) in zip(axes.ravel(), axis_df.groupby("axis") if not axis_df.empty else []):
        for window, grp in part.groupby("window_ms"):
            ax.plot(grp["value"], grp["excess_rate"], marker="o", label=f"{window}ms")
        ax.set_title(axis_name)
        ax.set_ylabel("real - placebo link rate")
        ax.legend()
    fig.savefig(path, dpi=180)
    plt.close(fig)


def _fig_b(links: pd.DataFrame, path: Path) -> None:
    fig, axes = plt.subplots(1, 3, figsize=(13, 4), constrained_layout=True)
    cols = [("d_qty", "Delta qty"), ("d_price_ticks", "Delta price ticks"), ("lag_ms", "lag ms")]
    for ax, (col, title) in zip(axes, cols):
        for placebo, grp in links.groupby("placebo") if not links.empty else []:
            values = pd.to_numeric(grp[col], errors="coerce").dropna()
            if col != "d_qty":
                values = values.clip(lower=values.quantile(0.01), upper=values.quantile(0.99))
            ax.hist(values, bins=40, alpha=0.5, density=True, label="placebo" if placebo else "real")
        ax.set_title(title)
        ax.legend()
    fig.savefig(path, dpi=180)
    plt.close(fig)


def _fig_c(runs: pd.DataFrame, path: Path) -> None:
    fig, ax = plt.subplots(figsize=(7, 5), constrained_layout=True)
    for placebo, grp in runs.groupby("placebo") if not runs.empty else []:
        vals = np.sort(pd.to_numeric(grp["message_count"], errors="coerce").dropna())
        if len(vals):
            survival = 1.0 - np.arange(len(vals)) / len(vals)
            ax.step(vals, survival, where="post", label="placebo" if placebo else "real")
    ax.set_yscale("log")
    ax.set_xlabel("message_count")
    ax.set_ylabel("survival share")
    ax.legend()
    fig.savefig(path, dpi=180)
    plt.close(fig)


def _fig_d(coverage: pd.DataFrame, path: Path) -> None:
    fig, ax = plt.subplots(figsize=(7, 5), constrained_layout=True)
    if not coverage.empty:
        ax.plot(coverage["run_min_len_msg"], coverage["nonzero_stock_day_share"], marker="o")
    ax.set_xlabel("run_min_len_msg")
    ax.set_ylabel("nonzero stock-day share")
    fig.savefig(path, dpi=180)
    plt.close(fig)


def _fig_e(heatmap: pd.DataFrame, path: Path) -> None:
    fig, ax = plt.subplots(figsize=(7, 4), constrained_layout=True)
    if not heatmap.empty:
        mat = heatmap.pivot(index="window_ms", columns="run_min_len_msg", values="lag1_spearman").reindex(WINDOWS)
        im = ax.imshow(mat.fillna(0).to_numpy(), aspect="auto", vmin=-1, vmax=1, cmap="coolwarm")
        ax.set_xticks(range(len(mat.columns)), mat.columns)
        ax.set_yticks(range(len(mat.index)), mat.index)
        fig.colorbar(im, ax=ax, label="lag1 Spearman")
    ax.set_xlabel("run_min_len_msg")
    ax.set_ylabel("window ms")
    fig.savefig(path, dpi=180)
    plt.close(fig)


def _fig_f_cases(links: pd.DataFrame, fig_dir: Path) -> list[Path]:
    paths: list[Path] = []
    if links.empty:
        return paths
    real = links[~links["placebo"].astype(bool)].head(3)
    for i, row in enumerate(real.itertuples(index=False), start=1):
        fig, ax = plt.subplots(figsize=(7, 3), constrained_layout=True)
        x = [0.0, float(row.lag_ms)]
        y = [0, int(row.d_price_ticks)]
        ax.plot(x, y, marker="o")
        ax.annotate(f"cancel {int(row.from_cancel_seq)}", (x[0], y[0]))
        ax.annotate(f"{row.target_kind} {int(row.target_seq)}", (x[1], y[1]))
        ax.set_xlabel("ms after cancel")
        ax.set_ylabel("price ticks from origin")
        ax.set_title(f"{row.code} {row.date} d_qty={int(row.d_qty)}")
        path = fig_dir / f"fig_f_case_{i:02d}.png"
        fig.savefig(path, dpi=180)
        plt.close(fig)
        paths.append(path)
    return paths


def _write_markdown(path: Path, payload: dict, decisions: dict[str, pd.DataFrame]) -> None:
    lines = [
        "# SRUNS Rework Calibration",
        "",
        "This report is generated by `scripts/sruns_rework_report.py`.",
        "",
        "## Placebo Rebuild Diagnostic",
        "",
        "The decision tables compare real links only against the rebuilt offset placebo: events/lifecycle are shared with the real run, and only the candidate search window is shifted per cancel. The old shifted-event placebo and cross-stock placebo are retained as diagnostics.",
        "",
    ]
    placebo_comparison = decisions.get("placebo_comparison", pd.DataFrame())
    lines.append(_simple_markdown_table(placebo_comparison) if not placebo_comparison.empty else "No placebo comparison rows.")
    lines.extend(
        [
            "",
            "Previous shifted-event placebo could mechanically create higher link rates because it moved cancel timestamps, resorted events, rewrote event positions, and rebuilt lifecycle; that changed which events were considered after each cancel and could manufacture valid-looking candidate neighborhoods. The rebuilt placebo keeps the tape fixed and therefore measures only whether an off-time search window finds comparable candidates.",
            "",
            "## Selected Parameters",
            "",
        ]
    )
    for key, value in payload["selected_params"].items():
        lines.append(f"- `{key}`: `{value}`")
    lines.extend(["", "## Selection Readout"])
    for item in payload.get("selection_log", []):
        lines.append(f"- {item}")
    lines.extend(["", "## Axis Excess"])
    axis = decisions.get("axis_excess", pd.DataFrame())
    lines.append(_simple_markdown_table(axis.head(40)) if not axis.empty else "No axis excess rows.")
    lines.extend(["", "## Coverage"])
    coverage = decisions.get("coverage", pd.DataFrame())
    lines.append(_simple_markdown_table(coverage) if not coverage.empty else "No coverage rows.")
    lines.extend(["", "## True-Run Confirmation"])
    confirm = decisions.get("true_run_confirmation", pd.DataFrame())
    lines.append(_simple_markdown_table(confirm) if not confirm.empty else "No confirmation rows.")
    lines.extend(["", "## Small-Order Guard"])
    guard = decisions.get("small_order_guard", pd.DataFrame())
    lines.append(_simple_markdown_table(guard) if not guard.empty else "No small-order guard rows.")
    lines.extend(["", "## Price-Layer Diagnostic"])
    price = decisions.get("price_layer_diagnostic", pd.DataFrame())
    lines.append(_simple_markdown_table(price) if not price.empty else "No price-layer rows.")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _simple_markdown_table(frame: pd.DataFrame) -> str:
    cols = list(frame.columns)
    rows = ["| " + " | ".join(cols) + " |", "| " + " | ".join("---" for _ in cols) + " |"]
    for record in frame.to_dict(orient="records"):
        rows.append("| " + " | ".join(str(record.get(col, "")) for col in cols) + " |")
    return "\n".join(rows)


if __name__ == "__main__":
    raise SystemExit(main())
