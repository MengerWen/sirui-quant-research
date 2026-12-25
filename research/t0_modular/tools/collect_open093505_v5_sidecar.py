"""Collect standalone sealed full-cross-section 09:35:05 v5 opening-anchor shards (Dev-only <= 2025-09-30)."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Sequence

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

REPO_ROOT = Path(__file__).resolve().parents[3]
for _p in (REPO_ROOT, REPO_ROOT / "scripts"):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from research.t0_eval_fixture.dev_catalog import DevSealedCatalog
from research.t0_modular.contracts import (
    DEV_MAX_DATE,
    OPENING_ANCHOR_SLOT_V5_ID,
    OPENING_ANCHOR_SLOT_V5_NS,
    assert_dev_max_date,
)
from research.t0_wave3_joint_oof.data_loader import (
    list_trading_dates_from_s3,
    make_wave4_readonly_s3,
)
from research.t0_wave4_joint_oof.feature_mount import S3_BARRA_PIT

# Exact 448-byte binary ABI mirroring lv2_snapshot_workspace/native/t0_stage0/panel.hpp::PanelRowV4.
PANEL_ROW_V4_DTYPE = np.dtype(
    [
        ("decision_at_ns", "<i8"),
        ("max_feature_available_at_ns", "<i8"),
        ("entry_next_snap_avail_ns", "<i8"),
        ("code_idx", "<u4"),
        ("exit_lock_flags", "<u4"),
        ("market_board", "u1"),
        ("trigger_kind", "u1"),
        ("slot_id", "u1"),
        ("state_flags", "u1"),
        ("reserved_pad", "<u4"),
        ("pre_bid1", "<f4"),
        ("pre_ask1", "<f4"),
        ("turnover_1m_rmb", "<f4"),
        ("turnover_3m_rmb", "<f4"),
        ("last_price", "<f4"),
        ("snap_l1_imb", "<f4"),
        ("snap_l3_imb", "<f4"),
        ("snap_l5_imb", "<f4"),
        ("snap_l10_imb", "<f4"),
        ("snap_book_slope_buy", "<f4"),
        ("snap_book_slope_sell", "<f4"),
        ("snap_total_qty_overhang", "<f4"),
        ("snap_microprice_dev_bp", "<f4"),
        ("snap_spread_bp", "<f4"),
        ("snap_flow_signed_15s", "<f4"),
        ("snap_flow_signed_60s", "<f4"),
        ("snap_flow_signed_300s", "<f4"),
        ("dist_to_limit_up_bp", "<f4"),
        ("dist_to_limit_down_bp", "<f4"),
        ("ret_1m_bp", "<f4"),
        ("ret_3m_bp", "<f4"),
        ("ret_5m_bp", "<f4"),
        ("ret_15m_bp", "<f4"),
        ("ret_from_open_bp", "<f4"),
        ("vwap_dev_1m_bp", "<f4"),
        ("auc_0915_0920_virtual_drift_bp", "<f4"),
        ("auc_0920_0925_irrevocable_drift_bp", "<f4"),
        ("auc_two_seg_divergence_bp", "<f4"),
        ("auc_0925_unmatched_imbalance_ratio", "<f4"),
        ("etf_159_broad_rclock_lead_15s_bp", "<f4"),
        ("etf_159_broad_rclock_lead_60s_bp", "<f4"),
        ("etf_159_sector_rclock_lead_60s_bp", "<f4"),
        ("entry_1m_vwap", "<f4"),
        ("entry_1m_volume", "<f4"),
        ("entry_next_snap_bid1", "<f4"),
        ("entry_next_snap_ask1", "<f4"),
        ("entry_buy_sweep_extra_bp", "<f4"),
        ("entry_sell_sweep_extra_bp", "<f4"),
        ("exit_bid1", "<f4", (6,)),
        ("exit_ask1", "<f4", (6,)),
        ("exit_vwap_1m", "<f4", (6,)),
        ("exit_vol_1m", "<f4", (6,)),
        ("exit_next_bid1", "<f4", (6,)),
        ("exit_next_ask1", "<f4", (6,)),
        ("exit_next_buy_sweep_extra_bp", "<f4", (6,)),
        ("exit_next_sell_sweep_extra_bp", "<f4", (6,)),
        ("close_1456_bid1", "<f4"),
        ("close_1456_ask1", "<f4"),
        ("close_1456_next_bid1", "<f4"),
        ("close_1456_next_ask1", "<f4"),
        ("pre_d10_ask_rmb", "<f4"),
        ("pre_d10_bid_rmb", "<f4"),
        ("entry_next_d10_ask_rmb", "<f4"),
        ("entry_next_d10_bid_rmb", "<f4"),
        ("pre_buy_sweep_25k_bp", "<f4"),
        ("pre_buy_sweep_100k_bp", "<f4"),
        ("pre_sell_sweep_25k_bp", "<f4"),
        ("pre_sell_sweep_100k_bp", "<f4"),
        ("open_gap_rclock_bp", "<f4"),
        ("rclock_5m_upper_wick_ratio", "<f4"),
        ("rclock_5m_lower_wick_ratio", "<f4"),
        ("rclock_5m_turn_surge_ratio", "<f4"),
    ]
)
assert PANEL_ROW_V4_DTYPE.itemsize == 448

EXPORT_SCALAR_COLS: tuple[str, ...] = (
    "decision_at_ns",
    "max_feature_available_at_ns",
    "entry_next_snap_avail_ns",
    "exit_lock_flags",
    "market_board",
    "trigger_kind",
    "slot_id",
    "state_flags",
    "pre_bid1",
    "pre_ask1",
    "turnover_1m_rmb",
    "turnover_3m_rmb",
    "last_price",
    "snap_l1_imb",
    "snap_l3_imb",
    "snap_l5_imb",
    "snap_l10_imb",
    "snap_book_slope_buy",
    "snap_book_slope_sell",
    "snap_total_qty_overhang",
    "snap_microprice_dev_bp",
    "snap_spread_bp",
    "snap_flow_signed_15s",
    "snap_flow_signed_60s",
    "snap_flow_signed_300s",
    "dist_to_limit_up_bp",
    "dist_to_limit_down_bp",
    "ret_1m_bp",
    "ret_3m_bp",
    "ret_5m_bp",
    "ret_15m_bp",
    "ret_from_open_bp",
    "vwap_dev_1m_bp",
    "auc_0915_0920_virtual_drift_bp",
    "auc_0920_0925_irrevocable_drift_bp",
    "auc_two_seg_divergence_bp",
    "auc_0925_unmatched_imbalance_ratio",
    "etf_159_broad_rclock_lead_15s_bp",
    "etf_159_broad_rclock_lead_60s_bp",
    "etf_159_sector_rclock_lead_60s_bp",
    "entry_1m_vwap",
    "entry_1m_volume",
    "entry_next_snap_bid1",
    "entry_next_snap_ask1",
    "entry_buy_sweep_extra_bp",
    "entry_sell_sweep_extra_bp",
    "pre_d10_ask_rmb",
    "pre_d10_bid_rmb",
    "pre_buy_sweep_25k_bp",
    "pre_buy_sweep_100k_bp",
    "pre_sell_sweep_25k_bp",
    "pre_sell_sweep_100k_bp",
    "open_gap_rclock_bp",
    "rclock_5m_upper_wick_ratio",
    "rclock_5m_lower_wick_ratio",
    "rclock_5m_turn_surge_ratio",
    "close_1456_bid1",
    "close_1456_ask1",
    "close_1456_next_bid1",
    "close_1456_next_ask1",
)

# Horizon array indices inside PanelRowV4 (0:3m, 1:5m, 2:15m, 3:30m, 4:60m, 5:session_end).
EXPORT_HORIZON_MAP: tuple[tuple[int, str], ...] = (
    (1, "5m"),
    (2, "15m"),
    (4, "60m"),
)

REF_ETFS: tuple[dict[str, Any], ...] = (
    {"code": "159901", "is_reference_etf": True, "broad_main": True, "broad_chinext": False},
    {"code": "159915", "is_reference_etf": True, "broad_main": False, "broad_chinext": True},
    {"code": "159919", "is_reference_etf": True, "broad_main": True, "broad_chinext": False},
)


def _fmt_price(val: float, default_s: str) -> str:
    if not math.isfinite(val) or val <= 0.0:
        return default_s
    return f"{max(0.01, round(val, 2)):.2f}"


def _file_sha256(path: Path) -> str:
    h = sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _select_dates(all_dates: list[str], mode: str) -> list[str]:
    dev_dates = [d for d in all_dates if "2024-01-02" <= d <= DEV_MAX_DATE]
    assert_dev_max_date(dev_dates, max_allowed=DEV_MAX_DATE, context="open093505_sidecar")
    if mode == "speed4d":
        return [d for d in dev_dates if d >= "2024-06-24"][:4]
    if mode == "l0_30d":
        picked = (
            [d for d in dev_dates if "2024-02-01" <= d <= "2024-02-20"][:8]
            + [d for d in dev_dates if "2024-04-15" <= d <= "2024-04-30"][:8]
            + [d for d in dev_dates if "2024-07-15" <= d <= "2024-07-31"][:7]
            + [d for d in dev_dates if "2024-09-24" <= d <= "2024-10-15"][:7]
        )
        return sorted(set(picked))
    return dev_dates


def _load_daily_ref_by_month(
    s3: Any,
    cat: DevSealedCatalog,
    months: Sequence[str],
) -> tuple[dict[str, dict[str, dict[str, Any]]], list[str]]:
    """Load pre-open authoritative stock ref & prior-day turnover from daily_ref/stock/{ym}.parquet."""
    by_day: dict[str, dict[str, dict[str, Any]]] = {}
    cols = ["date", "code", "prev_close", "limit_up", "limit_down", "total_turnover", "volume", "is_suspended"]
    all_ref_months = sorted(set(months))
    for ym in all_ref_months:
        key = f"{S3_BARRA_PIT}/daily_ref/stock/{ym}.parquet"
        raw = s3.get_large(key, missing=True)
        if raw is None:
            continue
        tbl = cat.read_parquet_bytes(raw, columns=cols, source_label=key, date_col="date")
        d_list = [str(d)[:10] for d in tbl["date"].to_pylist()]
        c_list = [str(c).split(".", 1)[0].zfill(6) for c in tbl["code"].to_pylist()]
        pc = tbl["prev_close"].to_numpy(zero_copy_only=False)
        lu = tbl["limit_up"].to_numpy(zero_copy_only=False)
        ld = tbl["limit_down"].to_numpy(zero_copy_only=False)
        to = tbl["total_turnover"].to_numpy(zero_copy_only=False)
        vol = tbl["volume"].to_numpy(zero_copy_only=False)
        susp = tbl["is_suspended"].to_pylist()
        for i, cs in enumerate(c_list):
            if not cs.startswith(("00", "30", "60", "688")):
                continue
            ds = d_list[i]
            if ds > DEV_MAX_DATE:
                continue
            sv = susp[i]
            is_halted = True if (sv is None or bool(sv)) else False
            by_day.setdefault(ds, {})[cs] = {
                "prev_close": float(pc[i]) if pc[i] is not None and math.isfinite(float(pc[i])) else 0.0,
                "limit_up": float(lu[i]) if lu[i] is not None and math.isfinite(float(lu[i])) else 0.0,
                "limit_down": float(ld[i]) if ld[i] is not None and math.isfinite(float(ld[i])) else 0.0,
                "total_turnover": float(to[i]) if to[i] is not None and math.isfinite(float(to[i])) else 0.0,
                "volume": float(vol[i]) if vol[i] is not None and math.isfinite(float(vol[i])) else 0.0,
                "halted": is_halted,
            }
    return by_day, sorted(by_day.keys())


def _build_day_request(
    day: str,
    prev_day: str | None,
    ref_by_day: dict[str, dict[str, dict[str, Any]]],
) -> tuple[dict[str, Any], list[str]]:
    today_ref = ref_by_day.get(day)
    if not today_ref:
        raise RuntimeError(f"daily_ref/stock 缺少交易日 {day}")
    prev_ref = ref_by_day.get(prev_day, {}) if prev_day else {}
    sorted_codes = sorted(today_ref.keys())
    stocks_payload: list[dict[str, Any]] = []
    for cs in sorted_codes:
        rec = today_ref[cs]
        pr = prev_ref.get(cs)
        halted = bool(rec["halted"])
        lu = float(rec["limit_up"])
        ld = float(rec["limit_down"])
        pc = float(rec["prev_close"])
        if lu > 0.0 and ld > 0.0 and lu >= ld:
            up_s = _fmt_price(lu, "9999.99")
            dn_s = _fmt_price(ld, "0.01")
        else:
            # 无涨跌幅限制新股：设宽界 9999.99 / 0.01（绝不截断高价股或产生 up < mid）
            up_s = "9999.99"
            dn_s = "0.01"
        prior_t3m = (float(pr["total_turnover"]) * (3.0 / 240.0)) if (pr and pr["total_turnover"] > 0.0) else 0.0
        trades_flag = 0 if halted else (100 if rec["volume"] > 0.0 else 1)
        stocks_payload.append({
            "code": cs,
            "trades": trades_flag,
            "halted": halted,
            "up": up_s,
            "down": dn_s,
            "st": False,
            "prev_close": pc if pc > 0.0 else None,
            "prior_t3m_rmb": prior_t3m if prior_t3m > 0.0 else None,
        })
    return {"date": day, "stocks": stocks_payload, "reference_etfs": list(REF_ETFS)}, sorted_codes


def collect_dates(
    *,
    dates: Sequence[str],
    collector_bin: Path,
    prepared_mysql: Path,
    cache_dir: Path,
    threads: int = 8,
    sql_workers: int = 2,
) -> dict[str, Any]:
    assert_dev_max_date(dates, max_allowed=DEV_MAX_DATE, context="collect_open093505_v5_sidecar")
    cache_dir.mkdir(parents=True, exist_ok=True)
    coll_path = cache_dir / "collection.json"
    existing_sha: dict[str, str] = {}
    if coll_path.is_file():
        old_doc = json.loads(coll_path.read_text(encoding="utf-8"))
        existing_sha = {str(k): str(v) for k, v in (old_doc.get("day_to_sha256") or {}).items()}

    pending_dates: list[str] = []
    skipped_cached = 0
    for day in dates:
        out_pq = cache_dir / f"{day}.parquet"
        if out_pq.is_file() and day in existing_sha and _file_sha256(out_pq) == existing_sha[day]:
            skipped_cached += 1
        else:
            pending_dates.append(day)

    if not pending_dates:
        return {"requested_days": len(dates), "collected_new": 0, "skipped_cached": skipped_cached, "cache_dir": str(cache_dir)}

    s3 = make_wave4_readonly_s3(None, bucket="wenjie", max_bytes=256 * 1024 * 1024)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    months_needed = sorted({"2023-12", *{d[:7] for d in pending_dates}})
    ref_by_day, ref_cal = _load_daily_ref_by_month(s3, cat, months_needed)
    prev_td_map = {ref_cal[i]: ref_cal[i - 1] for i in range(1, len(ref_cal))}

    t_all0 = time.monotonic()
    collected_new = 0
    day_wall_s: list[float] = []
    day_to_sha: dict[str, str] = dict(existing_sha)

    env = dict(os.environ)
    env["SIRUI_STAGE0_SQL_WORKERS"] = str(int(sql_workers))

    locf_min_avail_ns = OPENING_ANCHOR_SLOT_V5_NS - 120 * 1_000_000_000
    next_snap_max_avail_ns = OPENING_ANCHOR_SLOT_V5_NS + 60 * 1_000_000_000

    tls = threading.local()

    def _build_worker(day_s: str) -> tuple[str, dict[str, Any], list[str]]:
        if not hasattr(tls, "ready"):
            tls.ready = True
        req_d, codes_d = _build_day_request(day_s, prev_td_map.get(day_s), ref_by_day)
        return day_s, req_d, codes_d

    with ThreadPoolExecutor(max_workers=2) as pf_pool:
        pf_futs = {k: pf_pool.submit(_build_worker, pending_dates[k]) for k in range(min(2, len(pending_dates)))}
        for p_idx, day in enumerate(pending_dates):
            out_pq = cache_dir / f"{day}.parquet"
            t0 = time.monotonic()
            _d_chk, req, sorted_codes = pf_futs.pop(p_idx).result()
            nxt = p_idx + 2
            if nxt < len(pending_dates):
                pf_futs[nxt] = pf_pool.submit(_build_worker, pending_dates[nxt])

            with tempfile.NamedTemporaryFile(prefix=f"open093505_{day}_", suffix=".bin", delete=False) as tf:
                tmp_bin = Path(tf.name)
            try:
                proc = subprocess.run(
                    [
                        str(collector_bin),
                        "--v5-open093505",
                        str(int(threads)),
                        str(tmp_bin),
                        str(prepared_mysql),
                    ],
                    input=json.dumps(req),
                    text=True,
                    capture_output=True,
                    cwd=str(REPO_ROOT),
                    env=env,
                    check=False,
                )
                if proc.returncode != 0:
                    raise RuntimeError(
                        f"C++ open093505 collector failed for {day} (rc={proc.returncode}): {proc.stderr.strip()}"
                    )
                bin_bytes = tmp_bin.read_bytes()
            finally:
                tmp_bin.unlink(missing_ok=True)

            rows = np.frombuffer(bin_bytes, dtype=PANEL_ROW_V4_DTYPE)
            if len(rows) != len(sorted_codes):
                raise RuntimeError(f"{day}: row count mismatch {len(rows)} != {len(sorted_codes)}")

            dec_arr = rows["decision_at_ns"]
            max_av_arr = rows["max_feature_available_at_ns"]
            next_av_arr = rows["entry_next_snap_avail_ns"]
            slot_arr = rows["slot_id"]
            if not np.all(dec_arr == OPENING_ANCHOR_SLOT_V5_NS):
                raise AssertionError(f"{day}: decision_at_ns != 09:35:05")
            if not np.all(slot_arr == OPENING_ANCHOR_SLOT_V5_ID):
                raise AssertionError(f"{day}: slot_id != {OPENING_ANCHOR_SLOT_V5_ID}")
            if not np.all(max_av_arr <= OPENING_ANCHOR_SLOT_V5_NS):
                raise AssertionError(f"{day}: max_feature_available_at_ns > 09:35:05")

            # Exact 3-state C++ query_next_snap_taker contract (fresh next-snap, causal resting-book LOCF <=120s, or empty).
            is_empty = next_av_arr == 0
            is_fresh_next = (next_av_arr > OPENING_ANCHOR_SLOT_V5_NS) & (next_av_arr <= next_snap_max_avail_ns)
            is_locf_resting = (next_av_arr >= locf_min_avail_ns) & (next_av_arr <= OPENING_ANCHOR_SLOT_V5_NS)
            bad_next = ~(is_empty | is_fresh_next | is_locf_resting)
            if np.any(bad_next):
                bad_vals = np.unique(next_av_arr[bad_next])[:5].tolist()
                raise AssertionError(
                    f"{day}: entry_next_snap_avail_ns violates 3-state contract on {int(np.sum(bad_next))} rows (sample={bad_vals})"
                )

            c_idx = rows["code_idx"]
            ordered_codes = [sorted_codes[int(ci)] for ci in c_idx]
            cols_dict: dict[str, pa.Array] = {
                "date": pa.array([day] * len(rows), type=pa.string()),
                "code": pa.array(ordered_codes, type=pa.string()),
                "is_locf_resting_book": pa.array(is_locf_resting.astype(np.uint8), type=pa.uint8()),
            }
            for col in EXPORT_SCALAR_COLS:
                cols_dict[col] = pa.array(rows[col].copy())
            for h_idx, h_lbl in EXPORT_HORIZON_MAP:
                cols_dict[f"exit_{h_lbl}_bid1"] = pa.array(rows["exit_bid1"][:, h_idx].copy())
                cols_dict[f"exit_{h_lbl}_ask1"] = pa.array(rows["exit_ask1"][:, h_idx].copy())
                cols_dict[f"exit_{h_lbl}_next_bid1"] = pa.array(rows["exit_next_bid1"][:, h_idx].copy())
                cols_dict[f"exit_{h_lbl}_next_ask1"] = pa.array(rows["exit_next_ask1"][:, h_idx].copy())
                cols_dict[f"exit_{h_lbl}_next_buy_sweep_extra_bp"] = pa.array(
                    rows["exit_next_buy_sweep_extra_bp"][:, h_idx].copy()
                )
                cols_dict[f"exit_{h_lbl}_next_sell_sweep_extra_bp"] = pa.array(
                    rows["exit_next_sell_sweep_extra_bp"][:, h_idx].copy()
                )

            tbl = pa.table(cols_dict)
            tmp_pq = cache_dir / f".{day}.{os.getpid()}.tmp.parquet"
            pq.write_table(tbl, tmp_pq, compression="zstd")
            os.replace(tmp_pq, out_pq)
            day_to_sha[day] = _file_sha256(out_pq)
            collected_new += 1
            dt = time.monotonic() - t0
            day_wall_s.append(dt)
            n_timely = int(np.sum((rows["state_flags"] & 128) != 0))
            n_valid_quote = int(np.sum((rows["pre_bid1"] > 0) & (rows["pre_ask1"] >= rows["pre_bid1"])))
            n_valid_vwap = int(np.sum(np.isfinite(rows["entry_1m_vwap"]) & (rows["entry_1m_vwap"] > 0)))
            print(
                f"[093505-v5] {p_idx + 1}/{len(pending_dates)} {day} stocks={len(rows)} timely={n_timely} "
                f"book={n_valid_quote} vwap={n_valid_vwap} fresh={int(np.sum(is_fresh_next))} "
                f"locf={int(np.sum(is_locf_resting))} dt={dt:.2f}s",
                flush=True,
            )

            if collected_new % 10 == 0 or (p_idx + 1) == len(pending_dates):
                sorted_d = sorted(day_to_sha.keys())
                coll_doc = {
                    "schema": "t0_modular.open093505_v5_standalone_sidecar.v2",
                    "updated_at_utc": datetime.now(timezone.utc).isoformat(),
                    "decision_at_ns": OPENING_ANCHOR_SLOT_V5_NS,
                    "slot_id": OPENING_ANCHOR_SLOT_V5_ID,
                    "max_date_boundary": DEV_MAX_DATE,
                    "dates": sorted_d,
                    "day_to_sha256": {d: day_to_sha[d] for d in sorted_d},
                }
                tmp_c = cache_dir / f".collection.{os.getpid()}.tmp"
                tmp_c.write_text(json.dumps(coll_doc, indent=2) + "\n", encoding="utf-8")
                os.replace(tmp_c, coll_path)

    total_wall = time.monotonic() - t_all0
    summary = {
        "schema": "t0_modular.open093505_v5_standalone_run.v2",
        "requested_days": len(dates),
        "collected_new": collected_new,
        "skipped_cached": skipped_cached,
        "mean_new_day_seconds": round(float(np.mean(day_wall_s)), 3) if day_wall_s else 0.0,
        "projected_425d_seconds": round(float(np.mean(day_wall_s)) * 425.0, 1) if day_wall_s else 0.0,
        "total_wall_seconds": round(total_wall, 2),
        "cache_dir": str(cache_dir),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("speed4d", "l0_30d", "full425d"), required=True)
    parser.add_argument("--collector-bin", type=Path, required=True)
    parser.add_argument("--prepared-mysql", type=Path, required=True)
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=Path("/tmp/wenjie-t0fp-clean-modular-out/open093505_v5_cache"),
    )
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--sql-workers", type=int, default=2)
    args = parser.parse_args()

    s3 = make_wave4_readonly_s3(None, bucket="wenjie", max_bytes=256 * 1024 * 1024)
    all_dates = list_trading_dates_from_s3(s3, max_date=DEV_MAX_DATE)
    dates = _select_dates(all_dates, args.mode)
    collect_dates(
        dates=dates,
        collector_bin=args.collector_bin,
        prepared_mysql=args.prepared_mysql,
        cache_dir=args.cache_dir,
        threads=args.threads,
        sql_workers=args.sql_workers,
    )


if __name__ == "__main__":
    main()
