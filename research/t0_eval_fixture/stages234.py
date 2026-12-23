"""多源因果特征变换、横截面 Barra 残差化、两阶段折外残差提升与保序分位校准算子。

所有成交撮合、票面定量、成本扣减、F5 顺延互斥与按日聚类 HAC 统计统一由冻结内核
`research/t0_eval_fixture/eval_kernel.py` 独占承载；所有 Parquet 读取统一经由
`research/t0_eval_fixture/dev_catalog.py` (`DevSealedCatalog`, max_date='2025-09-30') 执行。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd
from scipy.stats import rankdata

from .dev_catalog import DEFAULT_DEV_CATALOG, DevSealedCatalog
from .execution import END, START, dev
from .gates import OOF, _fit, _predict, folds
from .inputs import membership, parquet, read_bytes

LABEL_CLIP_BP = 1500.0

FEATURES_2A = (
    "a_quote_cov",
    "a_max_gap_ratio",
    "a_log_depth_notional",
    "a_depth_vs_turnover",
    "a_book_notional_imb",
    "a_rel_spread_bp",
    "a_vwap_vs_mid_bp",
    "a_f54_cancel_asym",
)
FEATURES_2B = (
    "b_dist_up_bp",
    "b_dist_down_bp",
    "b_overnight_gap_bp",
    "b_first_min_drift_bp",
    "b_entry_vol_shock",
    "b_upside_exhaustion",
    "b_active_dump",
    "b_squeeze_hazard",
)
FEATURES_2C = (
    "c_prev_1d_ret_bp",
    "c_prev_5d_ret_bp",
    "c_prev_5d_vol_bp",
    "c_prev_intraday_bp",
    "c_prev_upper_shadow_bp",
    "c_log_circ_mcap",
    "c_ind_gap_bp",
    "c_idio_gap_bp",
    "c_idio_prev1d_bp",
    "c_fut_lead_diff_bp",
    "c_im_minus_if_bp",
    "c_mkt_gap_iqr_bp",
)
ALL_STAGE2_FEATURES = (*FEATURES_2A, *FEATURES_2B, *FEATURES_2C)
IDX_2A = list(range(0, len(FEATURES_2A)))
IDX_2B = list(range(len(FEATURES_2A), len(FEATURES_2A) + len(FEATURES_2B)))
IDX_2C = list(range(len(FEATURES_2A) + len(FEATURES_2B), len(ALL_STAGE2_FEATURES)))
IDX_2ABC = list(range(len(ALL_STAGE2_FEATURES)))


def barra_residualize_day(
    y_bp: np.ndarray,
    log_mcap: np.ndarray,
    ind_codes: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """横截面因果残差化：控制对数流通市值与事前申万一级行业哑变量，返回 (留一法行业均值, 特异残差)。"""
    n = len(y_bp)
    y = np.where(np.isfinite(y_bp), y_bp, 0.0)
    s = np.where(
        np.isfinite(log_mcap),
        log_mcap,
        np.nanmedian(log_mcap) if np.isfinite(log_mcap).any() else 0.0,
    )
    s_std = float(np.std(s))
    s_z = (s - float(np.mean(s))) / s_std if s_std > 1e-9 else np.zeros(n, dtype=np.float64)

    uniq, inv, counts = np.unique(ind_codes, return_inverse=True, return_counts=True)
    sums = np.bincount(inv, weights=y, minlength=len(uniq))
    mkt_mean = float(np.mean(y)) if n else 0.0
    loo_num = sums[inv] - y
    loo_den = counts[inv] - 1
    ind_mean = np.where(loo_den > 0, loo_num / np.maximum(loo_den, 1), mkt_mean)

    valid_inds = [k for k, cnt in enumerate(counts) if cnt >= 3]
    if len(valid_inds) > 1 and n > len(valid_inds) + 4:
        ref_k = max(valid_inds, key=lambda k: counts[k])
        dummy_ks = [k for k in valid_inds if k != ref_k]
        design = np.empty((n, 2 + len(dummy_ks)), dtype=np.float64)
        design[:, 0] = 1.0
        design[:, 1] = s_z
        for col_i, k in enumerate(dummy_ks, start=2):
            design[:, col_i] = (inv == k).astype(np.float64)
        coef, *_ = np.linalg.lstsq(design, y, rcond=1e-8)
        resid = y - design @ coef
    else:
        design = np.column_stack((np.ones(n, dtype=np.float64), s_z))
        coef, *_ = np.linalg.lstsq(design, y, rcond=1e-8)
        resid = y - design @ coef
    return ind_mean, resid


def build_stage2_features_day(
    raw_x: np.ndarray,
    f54_pair: tuple[int, int],
    entry_q: dict[str, np.ndarray],
    l1_day: dict[str, np.ndarray],
    ind_codes: np.ndarray,
    pools: np.ndarray,
    fut_open_bp: dict[str, float],
) -> np.ndarray:
    """基于严格事前 (<= decision_at) 可观测快照与日频先验构造 28 维多源特征矩阵。"""
    n = len(raw_x)
    out = np.zeros((n, len(ALL_STAGE2_FEATURES)), dtype=np.float64)

    win_sec = np.maximum(entry_q["window_seconds"], 1.0)
    snap_cnt = np.maximum(entry_q["snapshot_count"], 0.0)
    max_gap = np.maximum(entry_q["max_gap_seconds"], 0.0)
    bid_px = entry_q["bid_mean"]
    ask_px = entry_q["ask_mean"]
    mid_px = 0.5 * (bid_px + ask_px)
    bid_not = np.maximum(np.nan_to_num(entry_q["bid_notional_mean"], nan=0.0), 0.0)
    ask_not = np.maximum(np.nan_to_num(entry_q["ask_notional_mean"], nan=0.0), 0.0)
    tot_not = bid_not + ask_not
    lag_amt = np.maximum(l1_day["lag_amount"], 0.0)
    per_min_lag = lag_amt / 240.0 + 1.0

    out[:, 0] = np.clip(snap_cnt / win_sec, 0.0, 2.0)
    out[:, 1] = np.clip(max_gap / win_sec, 0.0, 1.0)
    out[:, 2] = np.log10(1.0 + tot_not)
    out[:, 3] = np.log10(1.0 + tot_not / per_min_lag)
    out[:, 4] = (bid_not - ask_not) / (tot_not + 1.0)
    out[:, 5] = np.clip(1e4 * (ask_px - bid_px) / np.maximum(mid_px, 1e-6), 0.0, 500.0)
    vwap = entry_q["minute_vwap"]
    has_vwap = (entry_q["minute_traded_rows"] > 0) & np.isfinite(vwap) & (vwap > 0)
    vwap_diff = np.where(has_vwap, 1e4 * (vwap / np.maximum(mid_px, 1e-6) - 1.0), 0.0)
    out[:, 6] = np.clip(vwap_diff, -500.0, 500.0)
    f54_b = np.nan_to_num(raw_x[:, f54_pair[0]], nan=0.0)
    f54_s = np.nan_to_num(raw_x[:, f54_pair[1]], nan=0.0)
    out[:, 7] = f54_b - f54_s

    lim_up = l1_day["limit_up"]
    lim_dn = l1_day["limit_down"]
    prev_c = l1_day["prev_close"]
    open_p = l1_day["open"]
    has_lim_up = np.isfinite(lim_up) & (lim_up > 0)
    has_lim_dn = np.isfinite(lim_dn) & (lim_dn > 0)
    dist_up = np.where(has_lim_up, 1e4 * (lim_up / np.maximum(mid_px, 1e-6) - 1.0), 2000.0)
    dist_dn = np.where(has_lim_dn, 1e4 * (mid_px / np.maximum(lim_dn, 1e-6) - 1.0), 2000.0)
    out[:, 8] = np.clip(dist_up, -50.0, 3000.0)
    out[:, 9] = np.clip(dist_dn, -50.0, 3000.0)
    has_open = np.isfinite(open_p) & (open_p > 0) & np.isfinite(prev_c) & (prev_c > 0)
    gap_bp = np.where(has_open, 1e4 * (open_p / np.maximum(prev_c, 1e-6) - 1.0), 0.0)
    drift_bp = np.where(has_open, 1e4 * (mid_px / np.maximum(open_p, 1e-6) - 1.0), 0.0)
    out[:, 10] = np.clip(gap_bp, -2500.0, 2500.0)
    out[:, 11] = np.clip(drift_bp, -1500.0, 1500.0)
    win_to = np.maximum(np.nan_to_num(entry_q["window_turnover"], nan=0.0), 0.0)
    vol_shock = np.log10(1.0 + win_to / per_min_lag)
    out[:, 12] = vol_shock
    out[:, 13] = np.maximum(0.0, out[:, 10]) * (-out[:, 4])
    out[:, 14] = np.minimum(0.0, out[:, 6]) * vol_shock
    out[:, 15] = np.exp(-np.maximum(0.0, out[:, 8]) / 200.0) * (1.0 + np.maximum(0.0, out[:, 4]))

    out[:, 16] = np.clip(np.nan_to_num(l1_day["prev_1d_ret_bp"], nan=0.0), -2500.0, 2500.0)
    out[:, 17] = np.clip(np.nan_to_num(l1_day["prev_5d_ret_bp"], nan=0.0), -5000.0, 5000.0)
    out[:, 18] = np.clip(np.nan_to_num(l1_day["prev_5d_vol_bp"], nan=0.0), 0.0, 2500.0)
    out[:, 19] = np.clip(np.nan_to_num(l1_day["prev_intraday_bp"], nan=0.0), -2500.0, 2500.0)
    out[:, 20] = np.clip(np.nan_to_num(l1_day["prev_upper_shadow_bp"], nan=0.0), 0.0, 2000.0)
    log_mcap = np.log10(1.0 + np.maximum(np.nan_to_num(l1_day["lag_mcap"], nan=0.0), 0.0))
    out[:, 21] = log_mcap
    ind_gap, idio_gap = barra_residualize_day(out[:, 10], log_mcap, ind_codes)
    _, idio_prev1d = barra_residualize_day(out[:, 16], log_mcap, ind_codes)
    out[:, 22] = ind_gap
    out[:, 23] = idio_gap
    out[:, 24] = idio_prev1d

    if_bp = float(fut_open_bp.get("IF", 0.0))
    ic_bp = float(fut_open_bp.get("IC", 0.0))
    im_bp = float(fut_open_bp.get("IM", 0.0))
    matched_fut = np.where(pools == "300", if_bp, np.where(pools == "500", ic_bp, im_bp))
    tot_jump_bp = np.where(
        np.isfinite(prev_c) & (prev_c > 0),
        1e4 * (mid_px / np.maximum(prev_c, 1e-6) - 1.0),
        0.0,
    )
    out[:, 25] = np.clip(matched_fut - tot_jump_bp, -2500.0, 2500.0)
    mcap_std = float(np.std(log_mcap))
    size_z = (log_mcap - float(np.mean(log_mcap))) / mcap_std if mcap_std > 1e-9 else np.zeros(n, dtype=np.float64)
    out[:, 26] = np.clip((im_bp - if_bp) * (-size_z), -2500.0, 2500.0)
    q75, q25 = np.percentile(out[:, 10], [75, 25]) if n >= 4 else (0.0, 0.0)
    out[:, 27] = np.clip(float(q75 - q25) * (-out[:, 4] - out[:, 11] / 100.0), -3000.0, 3000.0)
    return np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)


def demean_by_day(dates: np.ndarray, values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """按交易日计算横截面均值与去均值残差。"""
    arr = np.asarray(values, dtype=np.float64)
    if not len(arr):
        return arr.copy(), arr.copy()
    _, inv, counts = np.unique(dates, return_inverse=True, return_counts=True)
    sums = np.bincount(inv, weights=arr, minlength=len(counts))
    means = sums[inv] / np.maximum(counts[inv], 1)
    return means, arr - means


def pava_nondecreasing(values: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """加权保序回归 (Pool-Adjacent-Violators)。"""
    blocks: list[list[float]] = []
    for val, w in zip(values, weights):
        ww = max(float(w), 1e-12)
        blocks.append([float(val) * ww, ww, 1.0])
        while len(blocks) >= 2:
            prev, cur = blocks[-2], blocks[-1]
            if prev[0] / prev[1] <= cur[0] / cur[1]:
                break
            prev[0] += cur[0]
            prev[1] += cur[1]
            prev[2] += cur[2]
            blocks.pop()
    out = np.empty(len(values), dtype=np.float64)
    pos = 0
    for w_sum, w_tot, cnt in blocks:
        c = int(round(cnt))
        out[pos:pos + c] = w_sum / w_tot
        pos += c
    return out


def calibrate_causal_pava_oof(
    dates: np.ndarray,
    maturity: np.ndarray,
    raw_scores: np.ndarray,
    realized_target_bp: np.ndarray,
    *,
    n_bins: int = 50,
    min_history_rows: int = 200,
) -> np.ndarray:
    """零超参数因果分位保序校准：仅利用严格已成熟的历史折外样本 (dates < first_day 且 maturity < first_day)。"""
    n = len(dates)
    pct_rank = np.zeros(n, dtype=np.float64)
    bin_idx = np.zeros(n, dtype=np.int32)
    all_blocks = folds(dates)
    for block in all_blocks:
        for _, sl in block:
            s = raw_scores[sl]
            valid = np.isfinite(s)
            if valid.sum() >= 2:
                r = np.zeros(len(s), dtype=np.float64)
                r[valid] = (rankdata(s[valid], method="average") - 0.5) / valid.sum()
                pct_rank[sl] = r
                bin_idx[sl] = np.clip((r * n_bins).astype(np.int32), 0, n_bins - 1)

    calibrated = np.asarray(raw_scores, dtype=np.float64).copy()
    for block in all_blocks:
        first_day = block[0][0]
        if first_day < OOF:
            continue
        hist = np.flatnonzero((dates < first_day) & (maturity < first_day) & np.isfinite(raw_scores))
        if len(hist) < min_history_rows:
            continue
        b_h = bin_idx[hist]
        y_h = realized_target_bp[hist]
        cnts = np.bincount(b_h, minlength=n_bins).astype(np.float64)
        sums = np.bincount(b_h, weights=y_h, minlength=n_bins)
        global_mean = float(np.mean(y_h))
        means = np.where(cnts > 0, sums / np.maximum(cnts, 1.0), global_mean)
        non_empty = np.flatnonzero(cnts > 0)
        if 0 < len(non_empty) < n_bins:
            means = np.interp(
                np.arange(n_bins, dtype=np.float64),
                non_empty.astype(np.float64),
                means[non_empty],
            )
        curve = pava_nondecreasing(means, np.maximum(cnts, 1e-3))
        va = np.arange(block[0][1].start, block[-1][1].stop)
        calibrated[va] = curve[bin_idx[va]] + 1e-4 * pct_rank[va]
    return calibrated


def fit_two_stage_oof(
    dates: np.ndarray,
    maturity: np.ndarray,
    z_old: np.ndarray,
    z_new: np.ndarray,
    clean_target: np.ndarray,
    base_params: dict,
    base_rounds: int,
    res_params: dict,
    res_rounds: int,
    subsets: dict[str, list[int]],
    *,
    warmup_blocks: int = 2,
    demean_residual_by_day: bool = True,
) -> tuple[np.ndarray, dict[str, np.ndarray], dict[str, dict[str, float]]]:
    """两阶段折外残差提升：训练目标必须为 eval_kernel.compute_clean_label 产出的纯净标签（严禁混入价差或税费）。"""
    blocks = folds(dates)
    y_train = np.clip(clean_target, -LABEL_CLIP_BP, LABEL_CLIP_BP)
    base_pred = np.full(len(y_train), np.nan, dtype=np.float64)
    res_preds = {name: np.zeros(len(y_train), dtype=np.float64) for name in subsets}
    gain_totals: dict[str, np.ndarray | None] = {name: None for name in subsets}

    def matured_rows(cutoff_day: str) -> np.ndarray:
        return np.flatnonzero((dates < cutoff_day) & (maturity != "open") & (maturity < cutoff_day))

    for b_idx, block in enumerate(blocks):
        if b_idx < warmup_blocks:
            continue
        first_day = block[0][0]
        train_ids = matured_rows(first_day)
        if not len(train_ids):
            raise ValueError(f"{first_day} 缺少已成熟历史训练样本")
        valid_ids = np.arange(block[0][1].start, block[-1][1].stop)
        base_tree = _fit(z_old[train_ids], y_train[train_ids], base_params, base_rounds)
        base_pred[valid_ids] = _predict(base_tree, z_old[valid_ids])

        if subsets and b_idx >= warmup_blocks + 1:
            prev_oof = train_ids[np.isfinite(base_pred[train_ids])]
            if not len(prev_oof):
                if first_day >= OOF:
                    raise ValueError(f"{first_day} 缺少已成熟前置折外残差")
                continue
            residual = y_train[prev_oof] - base_pred[prev_oof]
            if demean_residual_by_day:
                _, residual = demean_by_day(dates[prev_oof], residual)
            for name, cols in subsets.items():
                if not cols:
                    continue
                sub_x_tr = z_new[np.ix_(prev_oof, cols)]
                sub_x_va = z_new[np.ix_(valid_ids, cols)]
                r_tree = _fit(sub_x_tr, residual, res_params, res_rounds)
                res_preds[name][valid_ids] = _predict(r_tree, sub_x_va)
                if first_day >= OOF:
                    gains = r_tree.feature_importance("gain").astype(np.float64)
                    prev_g = gain_totals[name]
                    gain_totals[name] = gains if prev_g is None else (prev_g + gains)

    oof_mask = dates >= OOF
    if not np.isfinite(base_pred[oof_mask]).all():
        raise ValueError("基座折外预测未完整覆盖全部 OOF 样本")

    combined = {name: base_pred + delta for name, delta in res_preds.items()}
    importance = {}
    for name, cols in subsets.items():
        g = gain_totals[name]
        if g is None or float(g.sum()) <= 0:
            importance[name] = {ALL_STAGE2_FEATURES[c]: 0.0 for c in cols}
        else:
            tot = float(g.sum())
            importance[name] = {ALL_STAGE2_FEATURES[c]: float(val / tot) for c, val in zip(cols, g)}
    return base_pred, combined, importance


def _normalize_prior_l1_frame(raw_buf: bytes, cols: list[str]) -> pd.DataFrame:
    """经 DevSealedCatalog 读取前置月份参考日线，缺失高低价或流通股本列时按当日开收与换手率因果还原。"""
    schema_cols = set(DEFAULT_DEV_CATALOG.schema_names(raw_buf, source_label="prior_dec_stock"))
    want = [*cols, "market", "volume", "turnover_rate"]
    avail = [c for c in want if c in schema_cols]
    df = DEFAULT_DEV_CATALOG.read_parquet_bytes(
        raw_buf,
        columns=avail,
        source_label="prior_dec_stock",
    ).to_pandas()
    df["date_s"] = df.date.astype(str).str[:10]
    df["code"] = df.code.astype(str).str.zfill(6)
    df = df.loc[df.market.eq("XSHG") & (df.date_s < START)].copy()
    op = pd.to_numeric(df["open"], errors="coerce").to_numpy(float)
    cl = pd.to_numeric(df["close"], errors="coerce").to_numpy(float)
    if "high" not in df.columns:
        df["high"] = np.maximum(op, cl)
    if "low" not in df.columns:
        df["low"] = np.minimum(op, cl)
    if "circulation_a" not in df.columns:
        vol = pd.to_numeric(df["volume"], errors="coerce").to_numpy(float) if "volume" in df.columns else np.nan
        tr = pd.to_numeric(df["turnover_rate"], errors="coerce").to_numpy(float) if "turnover_rate" in df.columns else np.nan
        ok = np.isfinite(vol) & (vol > 0) & np.isfinite(tr) & (tr > 0)
        df["circulation_a"] = np.where(ok, vol / np.where(ok, tr / 100.0, 1.0), np.nan)
    return df[[*cols, "date_s"]]


def _load_pit_industries(
    days: tuple[str, ...],
    ind_root: Path,
    ind_manifest_sha: str,
    *,
    catalog: DevSealedCatalog = DEFAULT_DEV_CATALOG,
) -> dict[str, dict[str, str]]:
    man_raw = read_bytes(dict(path=str(ind_root / "TRANSFER_MANIFEST.json"), sha256=ind_manifest_sha))
    files = {
        f["path"]: f
        for f in json.loads(man_raw)["files"]
        if f["path"].startswith("industry/") and f["path"].endswith(".parquet")
    }
    stamps = sorted(Path(p).stem for p in files if Path(p).stem <= END)
    day_to_stamp = {}
    for d in days:
        prev_stamps = [s for s in stamps if s < d]
        if not prev_stamps:
            raise ValueError(f"{d} 缺少事前行业快照")
        day_to_stamp[d] = prev_stamps[-1]
    by_stamp = {}
    for s in sorted(set(day_to_stamp.values())):
        rel = f"industry/{s}.parquet"
        rec = dict(files[rel], path=str(ind_root / rel))
        df = catalog.read_parquet(rec, columns=["code", "provider_industry_code"], partition_date=s).to_pandas()
        codes = df.code.astype(str).str.zfill(6)
        inds = df.provider_industry_code.fillna("UNKNOWN").astype(str)
        by_stamp[s] = dict(zip(codes, inds))
    return {d: by_stamp[day_to_stamp[d]] for d in days}


def _load_pit_pools(
    days: tuple[str, ...],
    comp_root: Path,
    comp_sha: str,
    prior_spec: dict,
    *,
    catalog: DevSealedCatalog = DEFAULT_DEV_CATALOG,
) -> dict[str, dict[str, str]]:
    man = json.loads(read_bytes(dict(path=str(comp_root / "manifest.json"), sha256=comp_sha)))
    extra = json.loads(read_bytes(prior_spec))
    if extra.get("schema") != "stage0-prior-index-sets-v1" or max(extra["sets"]) > END:
        raise ValueError("补充成分清单越界或格式不符")
    avail = sorted(d for d in man["dates"] if d <= END)
    day_to_stamp = {}
    for d in days:
        cands = [s for s in avail if s < d and s[:7] < d[:7]]
        if not cands:
            raise ValueError(f"{d} 缺少事前指数成分快照")
        day_to_stamp[d] = cands[-1]
    wanted = set(day_to_stamp.values())
    sets = {s: {"300": extra["sets"][s]["csi300"], "2000": extra["sets"][s]["csi2000"]} for s in wanted}
    idx_map = {"000905.XSHG": "500", "000852.XSHG": "1000"}
    for f in man["files"]:
        p = f["path"]
        if not (p.startswith("index_components/") and p.endswith(".parquet")):
            continue
        m = re.search(r"__(\d{4}-\d\d-\d\d)_(\d{4}-\d\d-\d\d)\.parquet$", p)
        if not m or m[1] not in wanted:
            continue
        stamp = m[1]
        rec = dict(f, path=str(comp_root / p))
        df = catalog.read_parquet(rec, columns=["code", "index_code"]).to_pandas()
        key = idx_map[str(df.index_code.iloc[0])]
        sets[stamp][key] = [str(c)[:6] for c in df.code.tolist()]
    by_stamp = {}
    for s, g in sets.items():
        all_members = [c for members in g.values() for c in members]
        mem_arr = membership(all_members, g)
        by_stamp[s] = dict(zip(all_members, mem_arr.tolist()))
    return {d: by_stamp[day_to_stamp[d]] for d in days}


def _load_futures_signals_and_daily(
    days: tuple[str, ...],
    fut_root: Path,
    fut_manifest_sha: str,
    *,
    catalog: DevSealedCatalog,
) -> tuple[dict[str, dict[str, float]], dict[str, np.ndarray]]:
    """严格经由 DevSealedCatalog 已物理截断的只读切片 (futures_daily / futures_coverage) 读取期指，
    绝不打开未截断的跨期整表。
    """
    d_df = catalog.read_sealed_slice(
        "futures_daily",
        columns=["rq_code", "date", "close", "settlement", "open_interest"],
    ).to_pandas()
    d_df["date_s"] = d_df["date"].astype(str).str[:10]
    d_df["symbol"] = d_df["rq_code"].astype(str).str.extract(r"^([A-Z]+)")[0]
    d_df = d_df.loc[d_df["symbol"].isin(["IF", "IC", "IM"])].sort_values(["rq_code", "date_s"])
    d_df["prev_close"] = d_df.groupby("rq_code")["close"].shift(1)
    d_df["prev_settle"] = d_df.groupby("rq_code")["settlement"].shift(1)
    d_df["prev_oi"] = d_df.groupby("rq_code")["open_interest"].shift(1).fillna(-1.0)

    prev_settle_map = {
        (r.date_s, r.rq_code): float(r.prev_settle)
        for r in d_df.itertuples(index=False)
        if np.isfinite(r.prev_settle) and r.prev_settle > 0
    }

    oof_days = [d for d in days if d >= OOF]
    fut_daily_oof = {sym: np.zeros(len(oof_days), dtype=np.float64) for sym in ("IF", "IC", "IM")}
    oof_idx = {d: i for i, d in enumerate(oof_days)}
    for (dt, sym), grp in d_df.loc[d_df["date_s"].isin(oof_idx)].groupby(["date_s", "symbol"]):
        valid = grp.loc[np.isfinite(grp["prev_close"]) & (grp["prev_close"] > 0) & np.isfinite(grp["close"])]
        if valid.empty:
            continue
        best = valid.sort_values("prev_oi", ascending=False).iloc[0]
        fut_daily_oof[sym][oof_idx[dt]] = float(best["close"] / best["prev_close"] - 1.0)

    cov = catalog.read_sealed_slice(
        "futures_coverage",
        columns=["date", "symbol", "rank", "rq_code", "price_path"],
    ).to_pandas()
    cov["date_s"] = cov["date"].astype(str).str[:10]
    cov = cov.loc[cov["date_s"].isin(set(days)) & cov["symbol"].isin(["IF", "IC", "IM"]) & (cov["rank"] == 1)]

    man_raw = read_bytes(dict(path=str(fut_root / "TRANSFER_MANIFEST.json"), sha256=fut_manifest_sha))
    files = {f["path"]: f for f in json.loads(man_raw)["files"]}

    by_day_spec: dict[str, list[tuple[str, str, str]]] = {}
    for r in cov.itertuples(index=False):
        by_day_spec.setdefault(r.date_s, []).append((r.symbol, r.rq_code, r.price_path))

    def read_fut_day(d: str):
        dev(d)
        specs = by_day_spec.get(d, [])
        if not specs:
            return d, {"IF": 0.0, "IC": 0.0, "IM": 0.0}
        by_path: dict[str, list[tuple[str, str]]] = {}
        for sym, rq_c, rel_p in specs:
            by_path.setdefault(rel_p, []).append((sym, rq_c))
        res = {"IF": 0.0, "IC": 0.0, "IM": 0.0}
        for rel_p, items in by_path.items():
            rec = dict(files[rel_p], path=str(fut_root / rel_p))
            m_df = catalog.read_parquet(
                rec,
                columns=["rq_code", "timestamp", "open", "close"],
                partition_date=d,
            ).to_pandas()
            m_df["hm"] = pd.to_datetime(m_df["timestamp"]).dt.strftime("%H:%M")
            bar0931 = m_df.loc[m_df["hm"] == "09:31"].set_index("rq_code")
            for sym, rq_c in items:
                if rq_c in bar0931.index:
                    c_931 = float(bar0931.loc[rq_c, "close"])
                    o_931 = float(bar0931.loc[rq_c, "open"])
                    ref = prev_settle_map.get((d, rq_c), o_931)
                    if np.isfinite(c_931) and np.isfinite(ref) and ref > 0:
                        res[sym] = 1e4 * (c_931 / ref - 1.0)
        return d, res

    with ThreadPoolExecutor(max_workers=8) as pool:
        fut_open_by_day = dict(pool.map(read_fut_day, days))
    return fut_open_by_day, fut_daily_oof


def _load_extended_l1(exchange: str, days: tuple[str, ...], all_codes: list[str], quote_spec: dict):
    """经由开发期二极管读取 425 日 L1 日频与前置跨日历史，生成严格因果复权与跨日动量波动率矩阵。"""
    n_codes = len(all_codes)
    code_to_j = {c: j for j, c in enumerate(all_codes)}
    cols = [
        "date",
        "code",
        "prev_close",
        "open",
        "close",
        "high",
        "low",
        "limit_up",
        "limit_down",
        "total_turnover",
        "circulation_a",
    ]

    frames = []
    if exchange == "XSHE":
        from prepare_szse344_model_inputs import L1_MANIFEST_SHA, L1_ROOT
        l1 = json.loads(read_bytes(dict(path=str(L1_ROOT / "manifest.json"), sha256=L1_MANIFEST_SHA)))
        for rec in l1["files"]:
            if "2023-11" <= rec["month"] <= END[:7]:
                df = DEFAULT_DEV_CATALOG.read_parquet(rec, columns=[*cols, "market"]).to_pandas()
                df["date_s"] = df.date.astype(str).str[:10]
                df = df.loc[df.market.eq("szse") & (df.date_s <= END)]
                frames.append(df[[*cols, "date_s"]])
    else:
        from sse340_sources import BASE, BASE_SHA
        base = json.loads(read_bytes(dict(path=str(BASE / "manifest.json"), sha256=BASE_SHA)))
        frames.append(_normalize_prior_l1_frame(read_bytes(quote_spec["prior_dec_stock"]), cols))
        for month in sorted({d[:7] for d in days}):
            row, = [r for r in base["months"][month]["files"] if r["dataset"] == "universe"]
            rec = dict(row, path=str(BASE / row["path"]))
            df = parquet(read_bytes(rec), cols).to_pandas()
            df["date_s"] = df.date.astype(str).str[:10]
            df = df.loc[df.date_s <= END]
            frames.append(df[[*cols, "date_s"]])

    full = pd.concat(frames, ignore_index=True)
    full["code"] = full["code"].astype(str).str.zfill(6)
    full = full.loc[full["code"].isin(code_to_j)]
    all_hist_days = sorted(full["date_s"].unique())
    h_days = len(all_hist_days)
    h_map = {d: i for i, d in enumerate(all_hist_days)}

    mat = {
        k: np.full((h_days, n_codes), np.nan, dtype=np.float64)
        for k in (
            "prev_close",
            "open",
            "close",
            "high",
            "low",
            "limit_up",
            "limit_down",
            "total_turnover",
            "circulation_a",
        )
    }
    for dt, grp in full.groupby("date_s"):
        hi = h_map[dt]
        idx = [code_to_j[c] for c in grp["code"]]
        for k in mat:
            mat[k][hi, idx] = pd.to_numeric(grp[k], errors="coerce").to_numpy(float)

    adj_h = np.full((h_days, n_codes), np.nan, dtype=np.float64)
    econ_c_h = np.full((h_days, n_codes), np.nan, dtype=np.float64)
    cur_adj = np.ones(n_codes, dtype=np.float64)
    last_c = np.full(n_codes, np.nan, dtype=np.float64)
    for t in range(h_days):
        rc = mat["close"][t]
        rp = mat["prev_close"][t]
        obs = np.isfinite(rc) & (rc > 0)
        has_r = obs & np.isfinite(last_c) & (last_c > 0) & np.isfinite(rp) & (rp > 0)
        ratio = np.where(has_r, last_c / np.where(has_r, rp, 1.0), 1.0)
        ratio = np.where(np.abs(ratio - 1.0) < 1e-6, 1.0, ratio)
        cur_adj = np.where(has_r, cur_adj * ratio, cur_adj)
        adj_h[t] = np.where(obs, cur_adj, np.nan)
        econ_c_h[t] = np.where(obs, rc * cur_adj, np.nan)
        last_c = np.where(obs, rc, last_c)

    ret_1d_h = np.where(
        np.isfinite(mat["close"]) & (mat["close"] > 0) & np.isfinite(mat["prev_close"]) & (mat["prev_close"] > 0),
        1e4 * (mat["close"] / np.maximum(mat["prev_close"], 1e-6) - 1.0),
        0.0,
    )
    intraday_h = np.where(
        np.isfinite(mat["close"]) & (mat["close"] > 0) & np.isfinite(mat["open"]) & (mat["open"] > 0),
        1e4 * (mat["close"] / np.maximum(mat["open"], 1e-6) - 1.0),
        0.0,
    )
    top_body = np.maximum(mat["open"], mat["close"])
    ushadow_h = np.where(
        np.isfinite(mat["high"]) & np.isfinite(top_body) & (top_body > 0),
        1e4 * np.maximum(0.0, mat["high"] / np.maximum(top_body, 1e-6) - 1.0),
        0.0,
    )
    to_clean_h = np.where(np.isfinite(mat["total_turnover"]) & (mat["total_turnover"] >= 0), mat["total_turnover"], 0.0)
    mcap_h = np.where(
        np.isfinite(mat["circulation_a"]) & (mat["circulation_a"] > 0) & np.isfinite(mat["close"]) & (mat["close"] > 0),
        mat["circulation_a"] * mat["close"],
        to_clean_h * 20.0,
    )

    dev_indices = [h_map[d] for d in days]
    base_scale = np.where(np.isfinite(adj_h[dev_indices[0]]) & (adj_h[dev_indices[0]] > 0), adj_h[dev_indices[0]], 1.0)
    adj = adj_h[dev_indices] / base_scale[None, :]
    econ_close = econ_c_h[dev_indices] / base_scale[None, :]
    lag_amount = np.vstack([to_clean_h[hi - 1] if hi > 0 else np.zeros(n_codes) for hi in dev_indices])

    l1_features_by_day = {}
    open_to_close_by_day = {}
    for t_dev, d in enumerate(days):
        hi = h_map[d]
        p1 = ret_1d_h[hi - 1] if hi >= 1 else np.zeros(n_codes)
        w5 = ret_1d_h[max(0, hi - 5):hi]
        p5_sum = w5.sum(axis=0) if len(w5) else np.zeros(n_codes)
        p5_vol = w5.std(axis=0) if len(w5) > 1 else np.zeros(n_codes)
        l1_features_by_day[d] = dict(
            lag_amount=lag_amount[t_dev],
            lag_mcap=mcap_h[hi - 1] if hi >= 1 else np.zeros(n_codes),
            open=mat["open"][hi],
            prev_close=mat["prev_close"][hi],
            limit_up=mat["limit_up"][hi],
            limit_down=mat["limit_down"][hi],
            prev_1d_ret_bp=p1,
            prev_5d_ret_bp=p5_sum,
            prev_5d_vol_bp=p5_vol,
            prev_intraday_bp=intraday_h[hi - 1] if hi >= 1 else np.zeros(n_codes),
            prev_upper_shadow_bp=ushadow_h[hi - 1] if hi >= 1 else np.zeros(n_codes),
        )
        open_to_close_by_day[d] = intraday_h[hi] * 1e-4

    return adj, econ_close, lag_amount, l1_features_by_day, open_to_close_by_day
