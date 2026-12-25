"""Collect sealed full-cross-section 09:35:05 v5 opening-anchor sidecar shards (Dev-only <= 2025-09-30)."""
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
from typing import Sequence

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
    S3_XSHE_SNAP_V4,
    S3_XSHG_SNAP_V4,
    list_trading_dates_from_s3,
    make_wave4_readonly_s3,
)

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
)


def _fmt_limit_price(px: float, default_val: str) -> str:
    if not math.isfinite(px) or px <= 0.0:
        return default_val
    return f"{max(0.01, round(px, 2)):.2f}"


def _build_day_request(day: str, s3, cat: DevSealedCatalog) -> tuple[dict, list[str], dict[str, int]]:
    """Build sorted C++ collector request.json strictly from sealed Snap v4 slot_id==1 rows."""
    by_code: dict[str, dict] = {}
    timely_flag_by_code: dict[str, int] = {}
    for mkt, pref in (("XSHE", S3_XSHE_SNAP_V4), ("XSHG", S3_XSHG_SNAP_V4)):
        key = f"{pref}/{day}.parquet"
        tbl = cat.read_parquet_bytes(
            s3.get_large(key),
            columns=[
                "code",
                "slot_id",
                "decision_at_ns",
                "state_flags",
                "pre_bid1",
                "pre_ask1",
                "last_price",
                "dist_to_limit_up_bp",
                "dist_to_limit_down_bp",
            ],
            source_label=key,
        )
        codes = [str(c).zfill(6) for c in tbl["code"].to_pylist()]
        slots = tbl["slot_id"].to_numpy(zero_copy_only=False)
        decs = tbl["decision_at_ns"].to_numpy(zero_copy_only=False)
        flags = tbl["state_flags"].to_numpy(zero_copy_only=False)
        bid1 = tbl["pre_bid1"].to_numpy(zero_copy_only=False)
        ask1 = tbl["pre_ask1"].to_numpy(zero_copy_only=False)
        lp = tbl["last_price"].to_numpy(zero_copy_only=False)
        dlu = tbl["dist_to_limit_up_bp"].to_numpy(zero_copy_only=False)
        dld = tbl["dist_to_limit_down_bp"].to_numpy(zero_copy_only=False)

        for i, cs in enumerate(codes):
            if not cs.startswith(("00", "30", "60", "688")):
                continue
            if int(decs[i]) >= OPENING_ANCHOR_SLOT_V5_NS and (int(flags[i]) & 128) != 0:
                timely_flag_by_code[cs] = 1
            if int(slots[i]) == 1 and int(decs[i]) == 34_500_000_000_000:
                st = bool(int(flags[i]) & 2)
                halted = bool(int(flags[i]) & 4)
                b = float(bid1[i])
                a = float(ask1[i])
                mid = 0.5 * (b + a) if (math.isfinite(b) and math.isfinite(a) and b > 0 and a >= b) else float(lp[i])
                if math.isfinite(mid) and mid > 0 and math.isfinite(float(dlu[i])) and float(dlu[i]) < 15000.0:
                    up_s = _fmt_limit_price(mid * (1.0 + float(dlu[i]) * 1e-4), "100.00")
                else:
                    up_s = "100.00"
                if math.isfinite(mid) and mid > 0 and math.isfinite(float(dld[i])) and float(dld[i]) < 15000.0:
                    dn_s = _fmt_limit_price(mid * (1.0 - float(dld[i]) * 1e-4), "0.01")
                else:
                    dn_s = "0.01"
                if float(dn_s) > float(up_s):
                    up_s, dn_s = "100.00", "0.01"
                by_code[cs] = {
                    "code": cs,
                    "trades": 0 if halted else 100,
                    "halted": halted,
                    "up": up_s,
                    "down": dn_s,
                    "st": st,
                }
    sorted_codes = sorted(by_code.keys())
    return {"date": day, "stocks": [by_code[c] for c in sorted_codes]}, sorted_codes, timely_flag_by_code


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


def collect_dates(
    *,
    dates: Sequence[str],
    collector_bin: Path,
    prepared_mysql: Path,
    cache_dir: Path,
    threads: int = 8,
    sql_workers: int = 2,
) -> dict:
    assert_dev_max_date(dates, max_allowed=DEV_MAX_DATE, context="collect_open093505_v5_sidecar")
    cache_dir.mkdir(parents=True, exist_ok=True)
    coll_path = cache_dir / "collection.json"
    existing_sha: dict[str, str] = {}
    if coll_path.is_file():
        old_doc = json.loads(coll_path.read_text(encoding="utf-8"))
        existing_sha = {str(k): str(v) for k, v in (old_doc.get("day_to_sha256") or {}).items()}

    s3 = make_wave4_readonly_s3(None, bucket="wenjie", max_bytes=256 * 1024 * 1024)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)

    t_all0 = time.monotonic()
    collected_new = 0
    skipped_cached = 0
    day_wall_s: list[float] = []
    day_to_sha: dict[str, str] = dict(existing_sha)

    env = dict(os.environ)
    env["SIRUI_STAGE0_SQL_WORKERS"] = str(int(sql_workers))

    locf_min_avail_ns = OPENING_ANCHOR_SLOT_V5_NS - 120 * 1_000_000_000
    next_snap_max_avail_ns = OPENING_ANCHOR_SLOT_V5_NS + 60 * 1_000_000_000

    # Prefetch S3 daily request metadata 2 days ahead while C++ queries Doris.
    pending_dates: list[str] = []
    for day in dates:
        out_pq = cache_dir / f"{day}.parquet"
        if out_pq.is_file() and day in day_to_sha and _file_sha256(out_pq) == day_to_sha[day]:
            skipped_cached += 1
        else:
            pending_dates.append(day)

    tls = threading.local()

    def _prefetch_req(d_str: str) -> tuple[str, dict, list[str], dict[str, int]]:
        cli = getattr(tls, "s3", None)
        if cli is None:
            cli = make_wave4_readonly_s3(None, bucket="wenjie", max_bytes=256 * 1024 * 1024)
            tls.s3 = cli
        req_d, codes_d, timely_d = _build_day_request(d_str, cli, cat)
        return d_str, req_d, codes_d, timely_d

    pf_pool = ThreadPoolExecutor(max_workers=2)
    pf_futs: dict[int, any] = {}
    for k in range(min(3, len(pending_dates))):
        pf_futs[k] = pf_pool.submit(_prefetch_req, pending_dates[k])

    try:
        for p_idx, day in enumerate(pending_dates):
            out_pq = cache_dir / f"{day}.parquet"
            t0 = time.monotonic()
            _d_chk, req, sorted_codes, timely_map = pf_futs.pop(p_idx).result()
            nxt = p_idx + 3
            if nxt < len(pending_dates):
                pf_futs[nxt] = pf_pool.submit(_prefetch_req, pending_dates[nxt])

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
                "open5m_timely_stock": pa.array(
                    [int(timely_map.get(cs, 0)) for cs in ordered_codes], type=pa.uint8()
                ),
                "is_locf_resting_book": pa.array(is_locf_resting.astype(np.uint8), type=pa.uint8()),
            }
            for col in EXPORT_SCALAR_COLS:
                cols_dict[col] = pa.array(rows[col].copy())
            tbl = pa.table(cols_dict)
            tmp_pq = cache_dir / f".{day}.{os.getpid()}.tmp.parquet"
            pq.write_table(tbl, tmp_pq, compression="zstd")
            os.replace(tmp_pq, out_pq)
            day_to_sha[day] = _file_sha256(out_pq)
            collected_new += 1
            dt = time.monotonic() - t0
            day_wall_s.append(dt)
            n_valid_quote = int(np.sum((rows["pre_bid1"] > 0) & (rows["pre_ask1"] >= rows["pre_bid1"])))
            n_valid_next = int(np.sum(is_fresh_next))
            n_locf = int(np.sum(is_locf_resting))
            print(
                f"[093505] {p_idx + 1}/{len(pending_dates)} {day} stocks={len(rows)} valid_book={n_valid_quote} "
                f"valid_next={n_valid_next} locf={n_locf} dt={dt:.2f}s",
                flush=True,
            )

            if collected_new % 10 == 0 or (p_idx + 1) == len(pending_dates):
                sorted_d = sorted(day_to_sha.keys())
                coll_doc = {
                    "schema": "t0_modular.open093505_v5_sidecar.v1",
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
    finally:
        pf_pool.shutdown(wait=True)

    total_wall = time.monotonic() - t_all0
    summary = {
        "schema": "t0_modular.open093505_v5_sidecar_run.v1",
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
        default=Path("/home/wenjie/hdd-store/scratch/sirui/t0fp-open093505-v5-dev425"),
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
