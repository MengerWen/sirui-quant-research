"""AC1 / W4-P1 / W4-P2 / W4-P10 / W4-P14 / W4-P16：双锚点 7 期限衰减曲线、Dataset 直方图复用与 D_val 校准引擎。"""
from __future__ import annotations

import gc
import math
from typing import Any, Mapping, Sequence

import numpy as np

from research.t0_eval_fixture.eval_kernel import CausalLeakageError
from research.t0_eval_fixture.execution import FEE_BP
from research.t0_wave2.dual_base_synthesis_v1 import fit_pava_block_hac_lcb
from research.t0_wave3_synth.split_regime_lgbm import (
    CUTOFF_L2_PREFIX,
    DEFAULT_ENSEMBLE_SPECS,
    DEFAULT_LGBM_EARLY_STOPPING_ROUNDS,
    DEFAULT_LGBM_NUM_BOOST_ROUND,
    DEFAULT_PURGE_DAYS,
    _make_lgb_params,
    _pairwise_abs_corr_matrix,
)

from .continuous_sizing import TICK_SIZE_RMB, _norm_board_code, compute_xshg_conservative_entry_px
from .km_censoring import (
    StratifiedKMF5Prior,
    censor_immature_f5_targets,
    fit_stratified_km_f5_tail_prior,
)

WAVE4_HORIZONS: tuple[str, ...] = ("3m", "5m", "15m", "30m", "60m", "session_end")
WAVE4_ENTRY_HORIZONS: tuple[str, ...] = WAVE4_HORIZONS
WAVE4_PROBE_ONLY_HORIZONS: tuple[str, ...] = ("1m",)
SIDAK_Z_K6 = 2.386
SIDAK_Z_K7 = 2.44
KBAR_SUBSTITUTE_SOURCES = frozenset({"1m_kbar_vwap", "1m_kbar_close", "kbar_vwap", "kbar_close"})


def build_dual_anchor_horizon_targets(
    *,
    market: str,
    side: str,
    pre_bid1: np.ndarray,
    pre_ask1: np.ndarray,
    entry_next_bid1: np.ndarray,
    entry_next_ask1: np.ndarray,
    entry_buy_sweep_extra_bp: np.ndarray,
    entry_sell_sweep_extra_bp: np.ndarray,
    entry_1m_vwap: np.ndarray,
    spread_bp: np.ndarray,
    limit_down_px: np.ndarray,
    limit_up_px: np.ndarray,
    exit_by_horizon: Mapping[str, Mapping[str, np.ndarray]],
    horizon_source_types: Mapping[str, str],
    day_idx: np.ndarray,
    f5_settle_day_idx: np.ndarray,
    is_f5_locked: np.ndarray,
    cutoff_limit_ret_bp: np.ndarray,
    realized_f5_ret_bp: np.ndarray,
    markets: Sequence[str] | np.ndarray,
    boards: Sequence[str] | np.ndarray,
    boundary_day_idx: int,
    purge_days: int = DEFAULT_PURGE_DAYS,
    r7_by_market_board: Mapping[str, Mapping[str, Any]] | None = None,
    fee_bp: float = FEE_BP,
    split_name: str = "D_core",
    km_prior: Any | None = None,
    beta_20d_mkt: np.ndarray | None = None,
    mkt_mid_ret_bp_by_horizon: Mapping[str, np.ndarray] | None = None,
    km_prior_by_horizon: Mapping[str, Any] | None = None,
    beta_h_by_horizon: Mapping[str, np.ndarray] | None = None,
) -> dict[str, Any]:
    """构建双锚点 7 期限训练标签（entry 扫单锚点 + cont_mid 无沉没成本延续锚点 + hazard 封板风险率）。

    硬防线：
    - 1m 及沪市 1m/3m/5m 严禁用 1m K 线 VWAP/收盘价充当 R-clock L10 尺（违规立即抛 `CausalLeakageError`）；
    - 对 `D_core` 与 `D_val` 均强制执行 W4-P10 分层 Kaplan-Meier 右截尾，零删行不跨界泄漏；
    - 沪市缺失 `t0+3s` 十档价时，强制调用 W4-P16 `compute_xshg_conservative_entry_px` 叠加保守时延摩擦。
    """
    mkt = str(market).strip().upper()
    if mkt not in ("XSHE", "XSHG"):
        raise ValueError(f"未知市场: {market!r}")
    if side not in ("buy", "sell"):
        raise ValueError(f"非法方向 side={side!r}")

    n = len(pre_bid1)
    pb = np.asarray(pre_bid1, dtype=np.float64)
    pa_q = np.asarray(pre_ask1, dtype=np.float64)
    mid_t = 0.5 * (pb + pa_q)
    sp = np.asarray(spread_bp, dtype=np.float64)
    ld = np.asarray(limit_down_px, dtype=np.float64)
    lu = np.asarray(limit_up_px, dtype=np.float64)
    en_b = np.asarray(entry_next_bid1, dtype=np.float64)
    en_a = np.asarray(entry_next_ask1, dtype=np.float64)
    ex_buy = np.asarray(entry_buy_sweep_extra_bp, dtype=np.float64)
    ex_sell = np.asarray(entry_sell_sweep_extra_bp, dtype=np.float64)
    v1m = np.asarray(entry_1m_vwap, dtype=np.float64)
    br_arr = np.asarray(boards, dtype=object)

    # 1. 入场锚定 > t0+3s 触碰价 en_a(买)/en_b(卖)（双市优先真实 t0+3s 报价；沪市缺失行回退 W4-P16 触碰延迟基线；不预扣 fee_bp 与 100k 扫单冲击）
    entry_px = np.full(n, np.nan, dtype=np.float64)
    ok_next = np.isfinite(en_b) & np.isfinite(en_a) & (en_b > 0.0) & (en_a > 0.0)
    if np.any(ok_next):
        if side == "buy":
            entry_px[ok_next] = en_a[ok_next]
        else:
            entry_px[ok_next] = en_b[ok_next]
        entry_px[ok_next] = np.clip(entry_px[ok_next], ld[ok_next], lu[ok_next])
    if mkt == "XSHG":
        ok_sh = (~ok_next) & np.isfinite(pb) & np.isfinite(pa_q) & (pb > 0.0) & (pa_q > 0.0)
        if np.any(ok_sh):
            u_b, u_inv = np.unique(br_arr, return_inverse=True)
            lat_u = np.empty(len(u_b), dtype=np.float64)
            for k_b, raw_b in enumerate(u_b.tolist()):
                nb = _norm_board_code(str(raw_b))
                r7_key = f"XSHG.{nb}"
                lat_exc = 2.5 if nb == "60" else 3.5
                if r7_by_market_board and r7_key in r7_by_market_board:
                    cell = r7_by_market_board[r7_key]
                    adv_taker = float(cell.get("adverse_bin_taker_cost_bp", cell.get("always_taker_cost_bp", 8.0)))
                    hs_ref = float(cell.get("mean_maker_half_spread_bp", 6.0))
                    lat_exc = max(lat_exc * 0.5, adv_taker - hs_ref)
                lat_u[k_b] = lat_exc
            lat_exc_arr = lat_u[u_inv]
            half_tick_bp = 0.5 * TICK_SIZE_RMB / np.maximum(np.where(ok_sh, mid_t, TICK_SIZE_RMB), TICK_SIZE_RMB) * 1e4
            latency_friction_bp = np.maximum(half_tick_bp, lat_exc_arr)
            ok_v = ok_sh & np.isfinite(v1m) & (v1m > 0.0)
            if side == "buy":
                safe_pa = np.where(ok_sh, np.maximum(pa_q, 1e-6), 1.0)
                vwap_adv_bp = np.where(ok_v, np.maximum(0.0, (v1m / safe_pa - 1.0) * 1e4), 0.0)
                px_raw = pa_q * (1.0 + (latency_friction_bp + 0.25 * vwap_adv_bp) * 1e-4)
            else:
                safe_pb = np.where(ok_sh, np.maximum(pb, 1e-6), 1.0)
                vwap_adv_bp = np.where(ok_v, np.maximum(0.0, (1.0 - v1m / safe_pb) * 1e4), 0.0)
                px_raw = pb * (1.0 - (latency_friction_bp + 0.25 * vwap_adv_bp) * 1e-4)
            px_clip = np.maximum(TICK_SIZE_RMB, np.minimum(lu, np.maximum(ld, px_raw)))
            entry_px = np.where(ok_sh, px_clip, entry_px)
    elif mkt == "XSHE":
        ok_sz_rest = (
            (~ok_next)
            & np.isfinite(pb)
            & np.isfinite(pa_q)
            & (pb > 0.0)
            & (pa_q > 0.0)
            & ((pa_q < lu - 1e-6) if side == "buy" else (pb > ld + 1e-6))
        )
        if np.any(ok_sz_rest):
            rest_px = pa_q[ok_sz_rest] if side == "buy" else pb[ok_sz_rest]
            entry_px[ok_sz_rest] = np.clip(rest_px, ld[ok_sz_rest], lu[ok_sz_rest])

    # 2. 成本反比权重 w = 1 / (1 + spread_bp / 10)
    cost_weights = 1.0 / (1.0 + np.maximum(0.0, np.where(np.isfinite(sp), sp, 0.0)) / 10.0)

    # 3. 拟合或复用分层 KM 先验（严格仅使用 f5_settle_day_idx < prior.boundary_day_idx - purge_days）
    eff_prior = km_prior
    if eff_prior is None:
        eff_prior = fit_stratified_km_f5_tail_prior(
            day_idx=day_idx,
            f5_settle_day_idx=f5_settle_day_idx,
            is_f5_locked=is_f5_locked,
            cutoff_limit_ret_bp=cutoff_limit_ret_bp,
            realized_f5_ret_bp=realized_f5_ret_bp,
            markets=markets,
            boards=boards,
            boundary_day_idx=boundary_day_idx,
            purge_days=purge_days,
            side=side,
        )
    elif int(eff_prior.boundary_day_idx) < int(boundary_day_idx):
        # 复用更早折边界 fitted 的 KM 先验（如 D_core -> D_val）时，仅抬升样本日截断边界而不重读未来标签
        eff_prior = StratifiedKMF5Prior(
            boundary_day_idx=int(boundary_day_idx),
            purge_days=int(purge_days),
            strict_mature_limit_day_idx=int(boundary_day_idx) - int(purge_days),
            side=eff_prior.side,
            prior_by_stratum_bp=dict(eff_prior.prior_by_stratum_bp),
            counts_by_stratum=dict(eff_prior.counts_by_stratum),
            global_fallback_bp=float(eff_prior.global_fallback_bp),
            default_board_prior_bp=dict(eff_prior.default_board_prior_bp),
        )

    entry_targets: dict[str, np.ndarray] = {}
    cont_mid_targets: dict[str, np.ndarray] = {}
    hazard_targets: dict[str, np.ndarray] = {}
    available_mask: dict[str, bool] = {}
    km_audits: dict[str, Any] = {}
    km_audits_cont: dict[str, Any] = {}
    censored_masks: dict[str, np.ndarray] = {}
    censored_masks_cont: dict[str, np.ndarray] = {}
    km_prior_by_h: dict[str, Any] = {}

    beta_20_c: np.ndarray | None = None
    if beta_20d_mkt is not None:
        beta_raw = np.asarray(beta_20d_mkt, dtype=np.float64)
        beta_20_c = np.clip(np.where(np.isfinite(beta_raw), beta_raw, 1.0), 0.10, 3.50)
    sign_s = 1.0 if side == "buy" else -1.0
    cut_bp_all = np.asarray(cutoff_limit_ret_bp, dtype=np.float64)
    beta_used_by_h: dict[str, np.ndarray] = {}

    # 1m 探针及沪市 3m/5m 严禁用 1m K 线 VWAP/收盘价充当 R-clock L10 尺
    if str(horizon_source_types.get("1m", "unavailable")).strip().lower() in KBAR_SUBSTITUTE_SOURCES:
        raise CausalLeakageError("W4 成交尺防线违约：1m 严禁以 K 线 VWAP/收盘价充当 R-clock 十档成交尺")

    for h in WAVE4_HORIZONS:
        src = str(horizon_source_types.get(h, "unavailable")).strip().lower()
        strict_rclock_req = mkt == "XSHG" and h in ("3m", "5m")
        if strict_rclock_req and src in KBAR_SUBSTITUTE_SOURCES:
            raise CausalLeakageError(
                f"W4 成交尺防线违约：{mkt} {h} 严禁以 {src!r} 充当 R-clock 十档成交尺"
            )
        if h not in exit_by_horizon or src == "unavailable":
            entry_targets[h] = np.full(n, np.nan, dtype=np.float64)
            cont_mid_targets[h] = np.full(n, np.nan, dtype=np.float64)
            hazard_targets[h] = np.full(n, np.nan, dtype=np.float64)
            available_mask[h] = False
            continue

        hd = exit_by_horizon[h]
        ex_b = np.asarray(hd["bid1"], dtype=np.float64)
        ex_a = np.asarray(hd["ask1"], dtype=np.float64)
        b_ok_h = np.isfinite(ex_b) & (ex_b > 0.0)
        a_ok_h = np.isfinite(ex_a) & (ex_a > 0.0)
        mid_h = np.where(
            b_ok_h & a_ok_h,
            0.5 * (ex_b + ex_a),
            np.where(b_ok_h, ex_b, np.where(a_ok_h, ex_a, np.nan)),
        )
        lck_h = np.asarray(hd.get("locked", np.zeros(n, dtype=bool)), dtype=bool)
        if side == "buy":
            ok_e = np.isfinite(entry_px) & np.isfinite(ex_b) & (entry_px > 0.0) & (ex_b > 0.0)
            raw_entry = np.full(n, np.nan, dtype=np.float64)
            np.divide(ex_b, entry_px, out=raw_entry, where=ok_e)
            raw_entry = np.where(ok_e, (raw_entry - 1.0) * 1e4, np.nan)
            # W4-P1：延续锚点严禁重扣沉没进场点差与手续费，严格使用 mid_t -> mid_{t+h}
            ok_c = np.isfinite(mid_t) & np.isfinite(mid_h) & (mid_t > 0.0) & (mid_h > 0.0)
            raw_cont = np.full(n, np.nan, dtype=np.float64)
            np.divide(mid_h, mid_t, out=raw_cont, where=ok_c)
            raw_cont = np.where(ok_c, (raw_cont - 1.0) * 1e4, np.nan)
        else:
            ok_e = np.isfinite(entry_px) & np.isfinite(ex_a) & (entry_px > 0.0) & (ex_a > 0.0)
            raw_entry = np.full(n, np.nan, dtype=np.float64)
            np.divide(ex_a, entry_px, out=raw_entry, where=ok_e)
            raw_entry = np.where(ok_e, (1.0 - raw_entry) * 1e4, np.nan)
            ok_c = np.isfinite(mid_t) & np.isfinite(mid_h) & (mid_t > 0.0) & (mid_h > 0.0)
            raw_cont = np.full(n, np.nan, dtype=np.float64)
            np.divide(mid_h, mid_t, out=raw_cont, where=ok_c)
            raw_cont = np.where(ok_c, (1.0 - raw_cont) * 1e4, np.nan)

        beta_h_c: np.ndarray | None = beta_20_c
        if beta_h_by_horizon is not None and h in beta_h_by_horizon:
            bh_raw = np.asarray(beta_h_by_horizon[h], dtype=np.float64)
            bh_fb = beta_20_c if beta_20_c is not None else 1.0
            beta_h_c = np.clip(np.where(np.isfinite(bh_raw), bh_raw, bh_fb), 0.10, 3.50)
        if beta_h_c is not None:
            beta_used_by_h[h] = beta_h_c

        mkt_adj: np.ndarray | float = 0.0
        if beta_h_c is not None and mkt_mid_ret_bp_by_horizon is not None and h in mkt_mid_ret_bp_by_horizon:
            mkt_h = np.asarray(mkt_mid_ret_bp_by_horizon[h], dtype=np.float64)
            mkt_h_safe = np.where(np.isfinite(mkt_h), mkt_h, 0.0)
            mkt_adj = sign_s * beta_h_c * mkt_h_safe
            raw_entry = raw_entry - mkt_adj
            raw_cont = raw_cont - mkt_adj

        # 按期限 h 独立计算或复用 F5 结算日与 KM 右截尾先验，严防跨期限泄漏
        if "f5_settle_day_idx" in hd:
            f5_s_h = np.asarray(hd["f5_settle_day_idx"], dtype=np.int64)
            real_f5_h = (
                np.asarray(hd["realized_f5_ret_bp"], dtype=np.float64)
                if "realized_f5_ret_bp" in hd
                else np.asarray(realized_f5_ret_bp, dtype=np.float64)
            )
            lck_eff_h = lck_h
            ext_p_h = km_prior_by_horizon.get(h) if km_prior_by_horizon is not None else None
            if ext_p_h is None:
                eff_prior_h = fit_stratified_km_f5_tail_prior(
                    day_idx=day_idx,
                    f5_settle_day_idx=f5_s_h,
                    is_f5_locked=lck_eff_h,
                    cutoff_limit_ret_bp=cutoff_limit_ret_bp,
                    realized_f5_ret_bp=real_f5_h,
                    markets=markets,
                    boards=boards,
                    boundary_day_idx=boundary_day_idx,
                    purge_days=purge_days,
                    side=side,
                )
            elif int(ext_p_h.boundary_day_idx) < int(boundary_day_idx):
                eff_prior_h = StratifiedKMF5Prior(
                    boundary_day_idx=int(boundary_day_idx),
                    purge_days=int(purge_days),
                    strict_mature_limit_day_idx=int(boundary_day_idx) - int(purge_days),
                    side=ext_p_h.side,
                    prior_by_stratum_bp=dict(ext_p_h.prior_by_stratum_bp),
                    counts_by_stratum=dict(ext_p_h.counts_by_stratum),
                    global_fallback_bp=float(ext_p_h.global_fallback_bp),
                    default_board_prior_bp=dict(ext_p_h.default_board_prior_bp),
                )
            else:
                eff_prior_h = ext_p_h
        else:
            f5_s_h = np.asarray(f5_settle_day_idx, dtype=np.int64)
            real_f5_h = np.asarray(realized_f5_ret_bp, dtype=np.float64)
            lck_eff_h = is_f5_locked | lck_h
            eff_prior_h = eff_prior

        # O5 / R2：对已成熟 F5 锁板行替换为真实开板收益（与折边界另一侧 KM 截尾口径连续对称）
        strict_mature_lim = int(boundary_day_idx) - int(purge_days)
        mature_f5_h = lck_eff_h & (f5_s_h < strict_mature_lim) & np.isfinite(real_f5_h)
        if np.any(mature_f5_h):
            mkt_adj_m = mkt_adj[mature_f5_h] if isinstance(mkt_adj, np.ndarray) else float(mkt_adj)
            raw_cont[mature_f5_h] = real_f5_h[mature_f5_h] - mkt_adj_m
            m_ent = (
                mature_f5_h
                & np.isfinite(entry_px)
                & (entry_px > 0.0)
                & np.isfinite(mid_t)
                & (mid_t > 0.0)
            )
            if np.any(m_ent):
                mkt_adj_e = mkt_adj[m_ent] if isinstance(mkt_adj, np.ndarray) else float(mkt_adj)
                if side == "buy":
                    s_px_m = mid_t[m_ent] * (1.0 + real_f5_h[m_ent] * 1e-4)
                    raw_entry[m_ent] = (s_px_m / entry_px[m_ent] - 1.0) * 1e4 - mkt_adj_e
                else:
                    s_px_m = mid_t[m_ent] * (1.0 - real_f5_h[m_ent] * 1e-4)
                    raw_entry[m_ent] = (1.0 - s_px_m / entry_px[m_ent]) * 1e4 - mkt_adj_e

        km_prior_by_h[h] = eff_prior_h

        # P0-16(a)：KM 右截尾 cutoff_ret 对齐至同触碰锚点并扣除 sign * beta_h * mkt_mid_ret_bp（不预扣 fee_bp）
        cut_cont_h = cut_bp_all - mkt_adj
        cut_ent_h = cut_bp_all - mkt_adj
        ok_re = np.isfinite(cut_bp_all) & np.isfinite(entry_px) & (entry_px > 0.0) & np.isfinite(mid_t) & (mid_t > 0.0)
        if np.any(ok_re):
            mkt_adj_re = mkt_adj[ok_re] if isinstance(mkt_adj, np.ndarray) else float(mkt_adj)
            if side == "buy":
                lim_px_re = mid_t[ok_re] * (1.0 + cut_bp_all[ok_re] * 1e-4)
                cut_ent_h[ok_re] = (lim_px_re / entry_px[ok_re] - 1.0) * 1e4 - mkt_adj_re
            else:
                lim_px_re = mid_t[ok_re] * (1.0 - cut_bp_all[ok_re] * 1e-4)
                cut_ent_h[ok_re] = (1.0 - lim_px_re / entry_px[ok_re]) * 1e4 - mkt_adj_re

        # W4-P10：对 D_core 与 D_val 均执行 KM 右截尾（零删行、不读取越界重开价）
        y_ent_c, cm_e, ka_e = censor_immature_f5_targets(
            raw_target_bp=raw_entry,
            cutoff_limit_ret_bp=cut_ent_h,
            day_idx=day_idx,
            f5_settle_day_idx=f5_s_h,
            is_f5_locked=lck_eff_h,
            markets=markets,
            boards=boards,
            prior=eff_prior_h,
            split_name=f"{split_name}.entry.{h}",
        )
        y_cnt_c, cm_c, ka_c = censor_immature_f5_targets(
            raw_target_bp=raw_cont,
            cutoff_limit_ret_bp=cut_cont_h,
            day_idx=day_idx,
            f5_settle_day_idx=f5_s_h,
            is_f5_locked=lck_eff_h,
            markets=markets,
            boards=boards,
            prior=eff_prior_h,
            split_name=f"{split_name}.cont_mid.{h}",
        )
        haz = lck_eff_h.astype(np.float64)
        valid_h = np.isfinite(y_ent_c) & np.isfinite(y_cnt_c)
        available_mask[h] = bool(np.any(valid_h))
        entry_targets[h] = y_ent_c
        cont_mid_targets[h] = y_cnt_c
        hazard_targets[h] = haz
        km_audits[h] = ka_e
        km_audits_cont[h] = ka_c
        censored_masks[h] = cm_e
        censored_masks_cont[h] = cm_c

    return {
        "market": mkt,
        "side": side,
        "entry_px": entry_px,
        "cost_weights": cost_weights,
        "entry_targets": entry_targets,
        "cont_mid_targets": cont_mid_targets,
        "hazard_targets": hazard_targets,
        "available_horizon_mask": available_mask,
        "km_prior": eff_prior,
        "km_prior_by_horizon": km_prior_by_h,
        "km_audits": km_audits,
        "km_audits_cont_mid": km_audits_cont,
        "censored_masks": censored_masks,
        "censored_masks_cont_mid": censored_masks_cont,
        "beta_neutralized": bool(bool(beta_used_by_h) and mkt_mid_ret_bp_by_horizon is not None),
        "entry_label_fee_pre_deducted": False,
        "entry_label_100k_sweep_pre_deducted": False,
    }


def _apply_sidak_fallback_lcb(y_vals: np.ndarray, *, sidak_z: float) -> tuple[float, float, float]:
    n_obs = len(y_vals)
    if n_obs >= 2:
        mu = float(np.mean(y_vals))
        se = float(np.std(y_vals, ddof=1) / math.sqrt(float(n_obs)))
        lcb = mu - float(sidak_z) * se
        return mu, se, lcb
    return 0.0, 0.0, -1e-6


def calibrate_post_selection_horizon_d_val(
    *,
    val_raw_pred_by_h: Mapping[str, np.ndarray],
    val_true_by_h: Mapping[str, np.ndarray],
    val_dates: Sequence[str] | np.ndarray,
    selected_horizon_per_row: Sequence[str] | np.ndarray | None = None,
    min_bin_obs: int = 30,
    sidak_z: float = SIDAK_Z_K7,
    max_bins: int = 60,
    hac_lag: int = 5,
) -> dict[str, Any]:
    """W4-P2：严格在净化后折外 `D_val` 上执行选定期限后 PAVA-HAC 校准，稀疏箱强制退回 Šidák z=2.44。

    严禁使用样本内 `tr_pred`，始终显式输出 `pava_uses_insample_tr_pred=False`。
    """
    avail_hs = [h for h in WAVE4_HORIZONS if h in val_raw_pred_by_h and h in val_true_by_h]
    if not avail_hs:
        return {
            "pava_calibration_source": "skipped_no_horizons",
            "pava_uses_insample_tr_pred": False,
            "sidak_z": float(sidak_z),
            "used_sidak_fallback": False,
            "per_horizon": {},
            "post_selection_model": None,
            "per_horizon_models": {},
        }
    d_raw = np.asarray([str(d)[:10] for d in val_dates], dtype=object)
    _, d_idx_all = np.unique(d_raw, return_inverse=True)
    d_idx_all = d_idx_all.astype(np.int64, copy=False)

    # 确定每行最优期限 h*_val[i] = argmax_h pred_entry_val[h][i]（用于真正的选后联合校准）
    n_val = len(d_raw)
    pred_mat = np.column_stack([
        np.asarray(val_raw_pred_by_h[h], dtype=np.float64) for h in avail_hs
    ])
    true_mat = np.column_stack([
        np.asarray(val_true_by_h[h], dtype=np.float64) for h in avail_hs
    ])
    pred_safe = np.where(np.isfinite(pred_mat), pred_mat, -np.inf)
    has_any_pred = np.any(np.isfinite(pred_mat), axis=1)
    best_h_col = np.argmax(pred_safe, axis=1)
    row_idx_all = np.arange(n_val)
    score_star = np.where(has_any_pred, pred_mat[row_idx_all, best_h_col], np.nan)
    y_star = np.where(has_any_pred, true_mat[row_idx_all, best_h_col], np.nan)

    m_ps = np.isfinite(score_star) & np.isfinite(y_star)
    n_ps = int(np.count_nonzero(m_ps))
    ps_model = None
    ps_fallback = True
    if n_ps >= min_bin_obs:
        ps_model = fit_pava_block_hac_lcb(
            hist_scores=score_star[m_ps],
            hist_y_std=y_star[m_ps],
            hist_day_idx=d_idx_all[m_ps],
            n_bins=min(int(max_bins), max(3, n_ps // max(10, min_bin_obs))),
            min_history=int(min_bin_obs),
            min_block_days=3,
            hac_lag=int(hac_lag),
            lcb_z=float(sidak_z),
        )
        ps_fallback = bool(ps_model.is_fallback)

    per_h: dict[str, dict[str, Any]] = {}
    per_h_models: dict[str, Any] = {}
    used_sidak = ps_fallback

    for h in avail_hs:
        p = np.asarray(val_raw_pred_by_h[h], dtype=np.float64)
        y = np.asarray(val_true_by_h[h], dtype=np.float64)
        # 各期限统一在全量有效 D_val 行上校准，消除获胜子集截断偏差
        m = np.isfinite(p) & np.isfinite(y)
        n_obs = int(np.count_nonzero(m))
        if n_obs < min_bin_obs:
            used_sidak = True
            mu, se, lcb = _apply_sidak_fallback_lcb(y[m], sidak_z=float(sidak_z))
            per_h[h] = {
                "n_obs": n_obs,
                "calibration_mode": "sidak_z_2_44_fallback",
                "sidak_z": float(sidak_z),
                "mean_true_bp": mu,
                "se_bp": se,
                "lcb_floor_bp": lcb,
                "bias_offset_bp": 0.0,
            }
            per_h_models[h] = None
            continue

        p_m, y_m, d_m = p[m], y[m], d_idx_all[m]
        cal_model = fit_pava_block_hac_lcb(
            hist_scores=p_m,
            hist_y_std=y_m,
            hist_day_idx=d_m,
            n_bins=min(int(max_bins), max(3, n_obs // max(10, min_bin_obs))),
            min_history=int(min_bin_obs),
            min_block_days=3,
            hac_lag=int(hac_lag),
            lcb_z=float(sidak_z),
        )
        per_h_models[h] = cal_model
        mu_f, se_f, lcb_f = _apply_sidak_fallback_lcb(y_m, sidak_z=float(sidak_z))
        h_fallback = bool(cal_model.is_fallback)
        if h_fallback:
            used_sidak = True
        bias_v = float(np.mean(y_m - p_m))
        resid_m = y_m - (p_m + bias_v)
        n_eff = max(1.0, float(len(np.unique(d_m))))
        se_pred_v = float(np.std(resid_m, ddof=1) / math.sqrt(n_eff)) if len(resid_m) >= 2 else float(se_f)
        if not math.isfinite(se_pred_v) or se_pred_v < 0.0:
            se_pred_v = float(se_f)
        shrink_w = float(n_obs) / (float(n_obs) + 30.0) if n_obs > 0 else 0.0
        per_h[h] = {
            "n_obs": n_obs,
            "calibration_mode": ("sidak_z_2_44_fallback" if h_fallback else "purged_out_of_core_d_val"),
            "sidak_z": float(sidak_z),
            "mean_true_bp": float(np.mean(y_m)),
            "mu_prior_bp": float(np.mean(y_m)),
            "shrinkage_w": shrink_w,
            "se_bp": se_f,
            "se_pred_bp": se_pred_v,
            "lcb_floor_bp": lcb_f,
            "bias_offset_bp": bias_v,
            "n_pava_blocks": int(len(cal_model.block_mu)),
            "is_fallback": h_fallback,
        }

    src = "sidak_z_2_44_fallback" if used_sidak else "purged_out_of_core_d_val"
    return {
        "pava_calibration_source": src,
        "pava_uses_insample_tr_pred": False,
        "sidak_z": float(sidak_z),
        "used_sidak_fallback": bool(used_sidak),
        "post_selection_n_obs": n_ps,
        "post_selection_is_fallback": bool(ps_fallback),
        "per_horizon": per_h,
        "post_selection_model": ps_model,
        "per_horizon_models": per_h_models,
    }


def _compute_core_med_sd_f32(X_core: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    p = X_core.shape[1]
    med = np.zeros(p, dtype=np.float32)
    sd = np.ones(p, dtype=np.float32)
    for j in range(p):
        col = X_core[:, j]
        fin = np.isfinite(col)
        if np.any(fin):
            med[j] = float(np.nanmedian(col[fin]))
            s_v = float(np.nanstd(col[fin]))
            sd[j] = s_v if (math.isfinite(s_v) and s_v > 1e-8) else 1.0
    return med, sd


def _standardize_matrix_inplace_f32(
    mat: np.ndarray,
    med: np.ndarray,
    sd: np.ndarray,
    *,
    chunk_rows: int = 32_768,
) -> np.ndarray:
    """按 32k 行分块原地标准化 float32 二维矩阵，保留原生 np.nan。"""
    n = int(mat.shape[0])
    if n == 0 or mat.shape[1] == 0:
        return mat
    med_r = med.astype(np.float32, copy=False)[None, :]
    sd_r = sd.astype(np.float32, copy=False)[None, :]
    step = max(4096, int(chunk_rows))
    for s in range(0, n, step):
        e = min(n, s + step)
        blk = mat[s:e]
        np.subtract(blk, med_r, out=blk)
        np.divide(blk, sd_r, out=blk)
    return mat


def _standardize_core_keep_nan(
    X_core: np.ndarray,
    X_val: np.ndarray,
    X_test: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """仅用 core 折统计量做 nanmedian/nanstd 标准化，严格保留原生 np.nan。"""
    p = X_core.shape[1]
    med, sd = _compute_core_med_sd_f32(X_core)

    def _tr(mat: np.ndarray) -> np.ndarray:
        if mat.shape[0] == 0:
            return np.zeros((0, p), dtype=np.float32)
        return ((mat - med[None, :]) / sd[None, :]).astype(np.float32, copy=False)

    return _tr(X_core), _tr(X_val), _tr(X_test), med, sd


def _is_morning_static_cluster_col(name: str) -> bool:
    """识别纯 09:30-09:35 静态 E-clock 快照列，用于 R1-P0-7 代表上限控制。"""
    n_low = str(name).lower()
    if n_low.startswith("rclock_5m_") or n_low == "open_gap_rclock_bp":
        return False
    if n_low.startswith("l2_pre60s_"):
        return False
    if n_low.startswith("w4_s") and n_low != "w4_s8_t1_gain_overhang_x_gap_exhaustion":
        return False
    if n_low in ("is_wakeup", "trig_wake_turnover", "trig_wake_price_pulse", "trig_wake_l10_imb", "minutes_since_0930"):
        return False
    if "__win_0930_0935" in n_low or n_low.endswith("_0935") or n_low.startswith("sse340_") or n_low == "morning_szse344_prior_score_decayed":
        return True
    return False


def _select_clusters_no_clone(
    Z_core: np.ndarray,
    feature_names: Sequence[str],
    y_ref: np.ndarray | None = None,
    *,
    y_targets_by_h: Mapping[str, np.ndarray] | None = None,
    hazard_targets_by_h: Mapping[str, np.ndarray] | None = None,
    clone_threshold: float = 0.95,
    max_corr_sample_rows: int = 8000,
    max_morning_static_reps: int | None = 24,
) -> tuple[list[int], dict[str, Any]]:
    """同 worker 内跨期限复用的轻量化去克隆簇准入。

    - R1-P0-1: 用 max_{h in avail_hs} max(|corr(X_j, y_entry[h])|, |corr(X_j, y_hazard[h])|)
      选取簇代表，避免硬编码长期限误删 3m/5m 短期限敏感特征；
    - R1-P0-7: 可选限制纯 09:30-09:35 静态 E-clock 列簇代表上限（默认 <= 24），
      防止早盘静态列在午后 colsample_bytree 中淹没实时盘口特征。
    """
    p = Z_core.shape[1]
    if p == 0:
        return [], {"input_features": 0, "admitted_count": 0, "cluster_count": 0}
    n_c = Z_core.shape[0]
    std_ok = np.array([bool(np.any(np.isfinite(Z_core[:, j])) and float(np.nanstd(Z_core[:, j])) > 1e-8) for j in range(p)])
    alive = [j for j in range(p) if std_ok[j]]
    if not alive:
        return [], {"input_features": p, "admitted_count": 0, "cluster_count": 0}
    if float(clone_threshold) > 1.0:
        # 专职早盘锚点等禁用共线去克隆模式：跳过 p×p 相关矩阵与并查集，保留全部有效列。
        clusters = [[k] for k in range(len(alive))]
    else:
        if n_c > max_corr_sample_rows:
            step = max(1, n_c // max_corr_sample_rows)
            sub_Z = Z_core[::step][:max_corr_sample_rows]
        else:
            sub_Z = Z_core
        abs_corr = _pairwise_abs_corr_matrix(sub_Z)
        sub_corr = abs_corr[np.ix_(alive, alive)]
        m_alive = len(alive)
        parent = list(range(m_alive))

        def _uf_find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for i_u in range(m_alive):
            for j_u in range(i_u + 1, m_alive):
                rv = sub_corr[i_u, j_u]
                if math.isfinite(float(rv)) and float(rv) >= float(clone_threshold):
                    ra, rb = _uf_find(i_u), _uf_find(j_u)
                    if ra != rb:
                        parent[rb] = ra
        cl_map: dict[int, list[int]] = {}
        for i_u in range(m_alive):
            cl_map.setdefault(_uf_find(i_u), []).append(i_u)
        clusters = list(cl_map.values())

    targets_list: list[tuple[np.ndarray, np.ndarray]] = []
    if y_targets_by_h:
        for arr in y_targets_by_h.values():
            ya = np.asarray(arr, dtype=np.float64)
            if len(ya) == n_c:
                fin_y = np.isfinite(ya)
                if int(np.count_nonzero(fin_y)) >= 20 and float(np.std(ya[fin_y])) > 1e-8:
                    targets_list.append((ya, fin_y))
    if hazard_targets_by_h:
        for arr in hazard_targets_by_h.values():
            ya = np.asarray(arr, dtype=np.float64)
            if len(ya) == n_c:
                fin_y = np.isfinite(ya)
                if int(np.count_nonzero(fin_y)) >= 20 and float(np.std(ya[fin_y])) > 1e-8:
                    targets_list.append((ya, fin_y))
    if not targets_list and y_ref is not None:
        ya = np.asarray(y_ref, dtype=np.float64)
        fin_y = np.isfinite(ya)
        if int(np.count_nonzero(fin_y)) >= 20 and float(np.std(ya[fin_y])) > 1e-8:
            targets_list.append((ya, fin_y))

    score_by_col: dict[int, float] = {}

    def _feature_max_corr_score(j_col: int) -> float:
        if j_col in score_by_col:
            return score_by_col[j_col]
        xj = Z_core[:, j_col]
        fin_x = np.isfinite(xj)
        best_sc = 0.0
        for ya, fin_y in targets_list:
            m = fin_y & fin_x
            if int(np.count_nonzero(m)) >= 20:
                sx = float(np.std(xj[m]))
                sy = float(np.std(ya[m]))
                if sx > 1e-8 and sy > 1e-8:
                    sc = abs(float(np.corrcoef(xj[m], ya[m])[0, 1]))
                    if math.isfinite(sc) and sc > best_sc:
                        best_sc = sc
        score_by_col[j_col] = best_sc
        return best_sc

    admitted: list[int] = []
    for cl in clusters:
        members = [alive[k] for k in cl]
        if len(members) == 1:
            admitted.append(members[0])
            continue
        best_j = max(members, key=lambda j: (_feature_max_corr_score(j), -j))
        admitted.append(best_j)
    admitted = sorted(set(admitted))

    # R1-P0-7: 对纯 09:30-09:35 静态 E-clock 簇代表施加上限，防止淹没实时盘口特征
    morning_reps = [j for j in admitted if _is_morning_static_cluster_col(str(feature_names[j]))]
    morning_capped_count = 0
    if max_morning_static_reps is not None and len(morning_reps) > int(max_morning_static_reps):
        cap_k = max(0, int(max_morning_static_reps))
        ranked_m = sorted(morning_reps, key=lambda j: (_feature_max_corr_score(j), -j), reverse=True)
        keep_m = set(ranked_m[:cap_k])
        drop_m = set(ranked_m[cap_k:])
        admitted = [j for j in admitted if j not in drop_m]
        morning_capped_count = len(drop_m)
        morning_kept = len(keep_m)
    else:
        morning_kept = len(morning_reps)

    return admitted, {
        "input_features": p,
        "alive_features": len(alive),
        "admitted_count": len(admitted),
        "cluster_count": len(clusters),
        "clone_threshold": float(clone_threshold),
        "scoring_mode": ("multi_horizon_entry_and_hazard_max_abs_corr" if (y_targets_by_h or hazard_targets_by_h) else "single_y_ref"),
        "morning_static_candidates": len(morning_reps),
        "morning_static_kept": morning_kept,
        "morning_static_capped_count": morning_capped_count,
        "admitted_names": [str(feature_names[j]) for j in admitted],
    }


def _apply_lcb_calibration(
    raw_pred: np.ndarray,
    h_meta: Mapping[str, Any],
    model: Any | None,
    *,
    post_selection_model: Any | None = None,
) -> np.ndarray:
    raw = np.asarray(raw_pred, dtype=np.float64)
    if len(raw) == 0:
        return np.empty(0, dtype=np.float64)
    if model is not None and not bool(getattr(model, "is_fallback", True)):
        lcb = np.where(np.isfinite(raw), np.asarray(model.predict_lcb(raw), dtype=np.float64), np.nan)
    else:
        # R1-P0-6: 收缩兜底公式 (1 - w) * mu_prior + w * (raw + bias_v) - sz * se_pred
        # 避免 np.minimum(floor_v, ...) 将强正信号硬压成负值，同时保持相对恒等预测的保守收缩
        mu_prior = float(h_meta.get("mu_prior_bp", h_meta.get("mean_true_bp", 0.0)))
        n_obs = int(h_meta.get("n_obs", 0))
        if "shrinkage_w" in h_meta:
            w = float(np.clip(float(h_meta["shrinkage_w"]), 0.0, 1.0))
        else:
            w = (float(n_obs) / (float(n_obs) + 30.0)) if n_obs > 0 else 0.5
        se_pred = float(h_meta.get("se_pred_bp", h_meta.get("se_bp", 0.0)))
        sz = float(h_meta.get("sidak_z", SIDAK_Z_K7))
        bias_v = float(h_meta.get("bias_offset_bp", 0.0))
        shrunk = (1.0 - w) * mu_prior + w * (raw + bias_v) - sz * se_pred
        lcb = np.where(np.isfinite(raw), shrunk, np.nan)
    if post_selection_model is not None and not bool(getattr(post_selection_model, "is_fallback", True)):
        ps_lcb = np.asarray(post_selection_model.predict_lcb(raw), dtype=np.float64)
        lcb = np.where(np.isfinite(raw), np.minimum(lcb, ps_lcb), np.nan)
    return lcb


def fit_predict_wave4_asymmetric_fold(
    *,
    market: str,
    regime: str,
    side: str,
    feature_names: Sequence[str],
    X_core: np.ndarray,
    X_val: np.ndarray,
    X_test: np.ndarray,
    targets_core: Mapping[str, Any],
    targets_val: Mapping[str, Any],
    val_dates: Sequence[str] | np.ndarray,
    admitted_col_indices: Sequence[int] | None = None,
    threads_per_worker: int = 4,
    num_boost_round: int = DEFAULT_LGBM_NUM_BOOST_ROUND,
    early_stopping_rounds: int = DEFAULT_LGBM_EARLY_STOPPING_ROUNDS,
    ensemble_specs: Sequence[tuple[int, int, int]] = DEFAULT_ENSEMBLE_SPECS,
    max_bin: int = 255,
    min_train_rows: int = 40,
    min_bin_obs: int = 30,
    clone_threshold: float = 0.95,
    max_morning_static_reps: int | None = 24,
    use_vol_standardization: bool = False,
    sigma_core_by_h: Mapping[str, np.ndarray] | None = None,
    sigma_val_by_h: Mapping[str, np.ndarray] | None = None,
    sigma_test_by_h: Mapping[str, np.ndarray] | None = None,
    test_spread_bp: Sequence[float] | np.ndarray | None = None,
    X_test_src: np.ndarray | None = None,
    idx_test: np.ndarray | None = None,
    test_chunk_rows: int = 65_536,
) -> dict[str, Any]:
    """统一盘中单树 (`unified_intraday`) 与兼容分拆模式 (`grid18`/`confirmed_wakeup`) 训练预测器。

    - `unified_intraday` 完整保留 `l2_pre60s_*`、`l2_pre60s_valid_mask`、`rclock_5m_*`、`open_gap_rclock_bp`
      及 `is_wakeup` / `trig_wake_*` / `minutes_since_0930`；
    - 仅在 legacy `confirmed_wakeup` 分拆模式下物理剔除 `l2_pre60s_*`；
    - R1-P0-6：仅当去重后 `len(uniq_val_days) >= 18`（确保 `D_val_cal >= 10` 日）时执行 40%/1d/60% 切分早停；
      更短早期折跳过早停复用，改用保守固定轮数 `min(num_boost_round, 80)` 并把全部 `val_days` 用于校准；
    - W4-P14：空准入或样本不足折显式写出 `skipped: True`、`pava_calibration_source: "skipped_empty_admitted"`。
    """
    mkt = str(market).strip().upper()
    reg = str(regime).strip().lower()
    sd = str(side).strip().lower()
    if reg not in ("unified_intraday", "grid18", "confirmed_wakeup", "opening_anchor", "intraday_rolling"):
        raise ValueError(f"未知机制 regime={regime!r}")
    if sd not in ("buy", "sell"):
        raise ValueError(f"非法方向 side={side!r}")
    if not ensemble_specs:
        raise ValueError("ensemble_specs 不能为空")

    names = [str(c) for c in feature_names]
    stream_test = X_test_src is not None and idx_test is not None
    if stream_test:
        if X_test_src.ndim != 2 or int(X_test_src.shape[1]) != len(names):  # type: ignore[union-attr]
            raise ValueError(f"X_test_src 形状非法: {getattr(X_test_src, 'shape', None)}，预期 (*, {len(names)})")
        idx_test_arr: np.ndarray | None = np.asarray(idx_test, dtype=np.int64)
        n_test = int(len(idx_test_arr))
    else:
        idx_test_arr = None

    if reg == "confirmed_wakeup":
        keep_cols = [i for i, c in enumerate(names) if not c.startswith(CUTOFF_L2_PREFIX)]
        names = [names[i] for i in keep_cols]
        Xc = np.asarray(X_core[:, keep_cols], dtype=np.float32)
        Xv = np.asarray(X_val[:, keep_cols], dtype=np.float32)
        Xt = None if stream_test else np.asarray(X_test[:, keep_cols], dtype=np.float32)
    else:
        keep_cols = list(range(len(names)))
        Xc = np.asarray(X_core, dtype=np.float32)
        Xv = np.asarray(X_val, dtype=np.float32)
        Xt = None if stream_test else np.asarray(X_test, dtype=np.float32)

    n_core, n_val = int(Xc.shape[0]), int(Xv.shape[0])
    if not stream_test:
        n_test = int(Xt.shape[0])  # type: ignore[union-attr]
    avail_hs = [
        h for h in WAVE4_HORIZONS
        if bool(targets_core["available_horizon_mask"].get(h, False))
        and bool(targets_val["available_horizon_mask"].get(h, False))
    ]
    empty_res = {
        "market": mkt,
        "regime": reg,
        "side": sd,
        "pred_entry_val": {},
        "pred_entry_test": {},
        "pred_entry_lcb_test": {},
        "pred_cont_mid_test": {},
        "pred_cont_mid_lcb_test": {},
        "pred_hazard_test": {},
        "calibration": {
            "pava_calibration_source": "skipped_empty_admitted",
            "pava_uses_insample_tr_pred": False,
            "per_horizon": {},
        },
    }
    if n_core < min_train_rows or n_val < 10 or not avail_hs:
        empty_res["fold_audit"] = {
            "skipped": True,
            "skip_reason": "insufficient_rows_or_horizons",
            "admitted_count": 0,
            "pava_calibration_source": "skipped_empty_admitted",
            "pava_uses_insample_tr_pred": False,
            "dataset_reused_count": 0,
            "ensemble_size": len(ensemble_specs),
        }
        return empty_res

    # 1. 同 worker 原地标准化 Zc / Zv（保留原生 NaN，消除 X_core/X_val 双倍堆拷贝）
    Zc = np.array(Xc, dtype=np.float32, copy=True)
    Zv = np.array(Xv, dtype=np.float32, copy=True)
    del Xc, Xv
    med_v, sd_v = _compute_core_med_sd_f32(Zc)
    _standardize_matrix_inplace_f32(Zc, med_v, sd_v)
    _standardize_matrix_inplace_f32(Zv, med_v, sd_v)
    Zt: np.ndarray | None = None
    if not stream_test:
        if Xt is not None and Xt.shape[0] > 0:
            Zt = np.array(Xt, dtype=np.float32, copy=True)
            _standardize_matrix_inplace_f32(Zt, med_v, sd_v)
        else:
            Zt = np.zeros((0, Zc.shape[1]), dtype=np.float32)
        del Xt

    # 2. 同 worker 复用去克隆簇准入（R1-P0-1: 跨全部 avail_hs entry + hazard 取最大相关；R1-P0-7: 早盘静态代表 <= 24）
    ref_h = avail_hs[-1]
    eff_clone_threshold = (1.0 + 1e-6) if reg == "opening_anchor" else clone_threshold
    if admitted_col_indices is not None:
        adm_idx = [int(i) for i in admitted_col_indices if 0 <= int(i) < Zc.shape[1]]
        adm_audit = {"input_features": Zc.shape[1], "admitted_count": len(adm_idx), "source": "external"}
    else:
        y_ent_map = {h: targets_core["entry_targets"][h] for h in avail_hs}
        y_haz_map = {h: targets_core["hazard_targets"][h] for h in avail_hs if h in targets_core.get("hazard_targets", {})}
        eff_max_morning_reps = None if reg == "opening_anchor" else max_morning_static_reps
        adm_idx, adm_audit = _select_clusters_no_clone(
            Zc,
            names,
            y_targets_by_h=y_ent_map,
            hazard_targets_by_h=y_haz_map,
            clone_threshold=eff_clone_threshold,
            max_morning_static_reps=eff_max_morning_reps,
        )

    if not adm_idx:
        empty_res["fold_audit"] = {
            "skipped": True,
            "skip_reason": "empty_admitted_features",
            "admitted_count": 0,
            "pava_calibration_source": "skipped_empty_admitted",
            "pava_uses_insample_tr_pred": False,
            "dataset_reused_count": 0,
            "ensemble_size": len(ensemble_specs),
        }
        return empty_res

    import lightgbm as lgb

    adm_cols_orig = np.asarray([keep_cols[i] for i in adm_idx], dtype=np.int64)
    med_a = med_v[adm_idx]
    sd_a = sd_v[adm_idx]
    if adm_idx == list(range(Zc.shape[1])) and Zc.flags.c_contiguous and Zv.flags.c_contiguous:
        Zc_a = Zc
        Zv_a = Zv
    else:
        Zc_a = np.ascontiguousarray(Zc[:, adm_idx], dtype=np.float32)
        Zv_a = np.ascontiguousarray(Zv[:, adm_idx], dtype=np.float32)
    del Zc, Zv
    Zt_a: np.ndarray | None = None
    if not stream_test:
        Zt_a = np.ascontiguousarray(Zt[:, adm_idx], dtype=np.float32)  # type: ignore[index]
        del Zt
    if n_core >= 50_000:
        gc.collect()
    w_core_base = np.asarray(targets_core["cost_weights"], dtype=np.float64)
    w_val_base = np.asarray(targets_val["cost_weights"], dtype=np.float64)

    # R1-P0-6：早期折 D_val 饥荒保护；专职模式（opening_anchor / intraday_rolling）保留 100% D_val 用于校准并使用 Ridge+浅残差树
    is_specialist_reg = reg in ("opening_anchor", "intraday_rolling")
    val_dates_arr = np.asarray([str(d)[:10] for d in val_dates], dtype=object)
    uniq_val_days = sorted(set(val_dates_arr.tolist()))
    use_purged_split = False
    use_early_stopping = False
    eff_num_boost_round = min(int(num_boost_round), 40 if is_specialist_reg else 80)
    d_val_split_mode = (
        "specialist_ridge_residual_full_dval_cal"
        if is_specialist_reg
        else "fixed_80_rounds_full_dval_cal_lt18_days"
    )
    es_days: list[str] = []
    cal_days: list[str] = list(uniq_val_days)
    es_mask = np.zeros(n_val, dtype=bool)
    cal_mask = np.ones(n_val, dtype=bool)
    if (not is_specialist_reg) and len(uniq_val_days) >= 18:
        n_es_days = max(1, min(len(uniq_val_days) - 2, int(math.floor(0.40 * len(uniq_val_days)))))
        cand_es_days = uniq_val_days[:n_es_days]
        cand_cal_days = uniq_val_days[n_es_days + 1 :]
        cand_es_mask = np.isin(val_dates_arr, cand_es_days)
        cand_cal_mask = np.isin(val_dates_arr, cand_cal_days)
        if len(cand_cal_days) >= 10 and int(np.count_nonzero(cand_es_mask)) >= 5 and int(np.count_nonzero(cand_cal_mask)) >= 10:
            use_purged_split = True
            use_early_stopping = True
            eff_num_boost_round = int(num_boost_round)
            d_val_split_mode = "purged_40_1d_60"
            es_days = cand_es_days
            cal_days = cand_cal_days
            es_mask = cand_es_mask
            cal_mask = cand_cal_mask
        else:
            d_val_split_mode = "fixed_80_rounds_full_dval_cal_sparse_rows"

    n_val_cal = int(np.count_nonzero(cal_mask))
    Zv_es = np.ascontiguousarray(Zv_a[es_mask], dtype=np.float32) if use_early_stopping else None
    Zv_cal = Zv_a if not use_purged_split else np.ascontiguousarray(Zv_a[cal_mask], dtype=np.float32)
    w_val_es = w_val_base[es_mask] if use_early_stopping else None
    val_dates_cal = val_dates_arr if not use_purged_split else val_dates_arr[cal_mask]

    # 专职模式预计算加权 Ridge 线性底座矩阵（与波次 2 SZSE344/SSE340 ridge_alpha=100, tree_weight=0.40 一致）
    Zc_clean: np.ndarray | None = None
    Zv_clean: np.ndarray | None = None
    Zt_clean: np.ndarray | None = None
    w_c_pos: np.ndarray | None = None
    gram_all: np.ndarray | None = None
    if is_specialist_reg:
        Zc_clean = np.clip(np.nan_to_num(Zc_a, nan=0.0, posinf=5.0, neginf=-5.0), -5.0, 5.0).astype(np.float64)
        Zv_clean = (
            np.clip(np.nan_to_num(Zv_cal, nan=0.0, posinf=5.0, neginf=-5.0), -5.0, 5.0).astype(np.float64)
            if n_val_cal > 0
            else np.zeros((0, Zc_a.shape[1]), dtype=np.float64)
        )
        if not stream_test and Zt_a is not None:
            Zt_clean = np.clip(np.nan_to_num(Zt_a, nan=0.0, posinf=5.0, neginf=-5.0), -5.0, 5.0).astype(np.float64)
        w_c_pos = np.maximum(w_core_base, 1e-6)
        gram_all = Zc_clean.T @ (w_c_pos[:, None] * Zc_clean)

    # 3. 预构建唯一可复用直方图 Dataset（max_bin=255, free_raw_data=False），跨期限/锚点/seed 共享
    ds_params = _make_lgb_params(
        num_threads=threads_per_worker,
        seed=int(ensemble_specs[0][0]),
        n_samples=n_core,
        num_leaves=int(ensemble_specs[0][1]),
        max_depth=int(ensemble_specs[0][2]),
        max_bin_override=int(max_bin),
    )
    ds_params["verbose"] = -1
    ds_params["force_col_wise"] = True
    ds_params["max_bin"] = int(max_bin)
    ds_params["feature_pre_filter"] = False

    y_init = np.nan_to_num(np.asarray(targets_core["entry_targets"][ref_h], dtype=np.float64), nan=0.0)
    ds_core = lgb.Dataset(Zc_a, label=y_init, weight=w_core_base, params=ds_params, free_raw_data=False).construct()
    if use_early_stopping and Zv_es is not None and w_val_es is not None:
        yv_init = np.nan_to_num(np.asarray(targets_val["entry_targets"][ref_h], dtype=np.float64), nan=0.0)
        ds_val: Any | None = lgb.Dataset(
            Zv_es,
            label=yv_init[es_mask],
            weight=w_val_es,
            reference=ds_core,
            params=ds_params,
            free_raw_data=False,
        ).construct()
    else:
        ds_val = None

    pred_entry_val: dict[str, np.ndarray] = {}
    pred_entry_test: dict[str, np.ndarray] = {}
    pred_cont_val: dict[str, np.ndarray] = {}
    pred_cont_test: dict[str, np.ndarray] = {}
    pred_haz_test: dict[str, np.ndarray] = {}
    ds_reuse_cnt = 0
    chunk_step = max(4096, int(test_chunk_rows))

    def _fit_ensemble_one(
        y_c: np.ndarray,
        y_v: np.ndarray,
        *,
        is_binary: bool,
    ) -> tuple[np.ndarray, np.ndarray]:
        nonlocal ds_reuse_cnt
        fin_c = np.isfinite(y_c)
        if int(np.count_nonzero(fin_c)) < min_train_rows:
            return np.full(n_val_cal, np.nan, dtype=np.float64), np.full(n_test, np.nan, dtype=np.float64)
        y_v_es: np.ndarray | None = None
        if use_early_stopping:
            y_v_es = y_v[es_mask]
            fin_v_es = np.isfinite(y_v_es)
            if int(np.count_nonzero(fin_v_es)) < 5:
                return np.full(n_val_cal, np.nan, dtype=np.float64), np.full(n_test, np.nan, dtype=np.float64)
        else:
            fin_v_es = None
        if is_binary:
            u_c = np.unique(y_c[fin_c])
            if len(u_c) < 2:
                const_p = float(np.clip(np.mean(y_c[fin_c]), 0.0, 1.0))
                return np.full(n_val_cal, const_p, dtype=np.float64), np.full(n_test, const_p, dtype=np.float64)
        is_lin_res = bool(is_specialist_reg and (not is_binary))
        y_mean_r = 0.0
        w_ridge: np.ndarray | None = None
        y_target_tr = y_c
        if is_lin_res:
            assert Zc_clean is not None and w_c_pos is not None and gram_all is not None
            n_fin_c = int(np.count_nonzero(fin_c))
            reg_ridge = 100.0 * max(1.0, float(n_fin_c) / 10_000.0)
            if np.all(fin_c):
                w_sum_f = float(np.sum(w_c_pos))
                y_mean_r = float(np.sum(w_c_pos * y_c) / w_sum_f)
                gram_use = gram_all.copy()
                rhs = Zc_clean.T @ (w_c_pos * (y_c - y_mean_r))
            else:
                Zc_f = Zc_clean[fin_c]
                wf = w_c_pos[fin_c]
                y_mean_r = float(np.sum(wf * y_c[fin_c]) / float(np.sum(wf)))
                gram_use = Zc_f.T @ (wf[:, None] * Zc_f)
                rhs = Zc_f.T @ (wf * (y_c[fin_c] - y_mean_r))
            gram_use[np.diag_indices(gram_use.shape[0])] += reg_ridge
            try:
                w_ridge = np.linalg.solve(gram_use, rhs)
            except np.linalg.LinAlgError:
                w_ridge = np.linalg.lstsq(gram_use, rhs, rcond=1e-8)[0]
            lin_core = y_mean_r + Zc_clean @ w_ridge
            y_target_tr = np.where(fin_c, y_c - lin_core, np.nan)

        if np.all(fin_c):
            d_tr = ds_core
            d_tr.set_label(y_target_tr)
            d_tr.set_weight(w_core_base)
        else:
            d_tr = ds_core.subset(np.flatnonzero(fin_c)).construct()
            d_tr.set_label(y_target_tr[fin_c])
            d_tr.set_weight(w_core_base[fin_c])
        d_va: Any | None = None
        if use_early_stopping and ds_val is not None and y_v_es is not None and fin_v_es is not None and w_val_es is not None:
            if np.all(fin_v_es):
                d_va = ds_val
                d_va.set_label(y_v_es)
                d_va.set_weight(w_val_es)
            else:
                d_va = ds_val.subset(np.flatnonzero(fin_v_es)).construct()
                d_va.set_label(y_v_es[fin_v_es])
                d_va.set_weight(w_val_es[fin_v_es])

        pv_sum = np.zeros(n_val_cal, dtype=np.float64)
        pt_sum = np.zeros(n_test, dtype=np.float64)
        trained: list[tuple[Any, int | None]] = []
        for s_seed, s_leaves, s_depth in ensemble_specs:
            s_leaves_eff = min(int(s_leaves), 15) if is_lin_res else int(s_leaves)
            s_depth_eff = min(int(s_depth), 4) if is_lin_res else int(s_depth)
            p_run = _make_lgb_params(
                num_threads=threads_per_worker,
                seed=int(s_seed),
                n_samples=int(np.count_nonzero(fin_c)),
                num_leaves=s_leaves_eff,
                max_depth=s_depth_eff,
                max_bin_override=int(max_bin),
            )
            p_run["verbose"] = -1
            p_run["force_col_wise"] = True
            p_run["max_bin"] = int(max_bin)
            p_run["feature_pre_filter"] = False
            if is_lin_res:
                p_run["lambda_l2"] = max(float(p_run.get("lambda_l2", 10.0)), 50.0)
                p_run["feature_fraction"] = min(float(p_run.get("feature_fraction", 0.75)), 0.60)
            if is_binary:
                p_run["objective"] = "binary"
                p_run["metric"] = "binary_logloss"
            ds_reuse_cnt += 1
            if use_early_stopping and d_va is not None:
                booster = lgb.train(
                    p_run,
                    d_tr,
                    num_boost_round=int(eff_num_boost_round),
                    valid_sets=[d_va],
                    callbacks=[lgb.early_stopping(int(early_stopping_rounds), verbose=False)],
                )
                bi: int | None = int(booster.best_iteration) if booster.best_iteration else None
            else:
                booster = lgb.train(
                    p_run,
                    d_tr,
                    num_boost_round=int(eff_num_boost_round),
                )
                bi = None
            if n_val_cal > 0:
                pv_sum += np.asarray(booster.predict(Zv_cal, num_iteration=bi), dtype=np.float64)
            trained.append((booster, bi))

        if d_tr is not ds_core:
            del d_tr
        if d_va is not None and d_va is not ds_val:
            del d_va

        inv_k = 1.0 / float(len(ensemble_specs))
        if n_test > 0:
            if stream_test:
                for s in range(0, n_test, chunk_step):
                    e = min(n_test, s + chunk_step)
                    sub = X_test_src[idx_test_arr[s:e]]  # type: ignore[index]
                    chunk = np.ascontiguousarray(sub[:, adm_cols_orig], dtype=np.float32)
                    del sub
                    _standardize_matrix_inplace_f32(chunk, med_a, sd_a)
                    if is_lin_res and w_ridge is not None:
                        chunk_clean = np.clip(
                            np.nan_to_num(chunk, nan=0.0, posinf=5.0, neginf=-5.0),
                            -5.0,
                            5.0,
                        )
                        lin_chunk = y_mean_r + chunk_clean @ w_ridge
                        tree_c_sum = np.zeros(e - s, dtype=np.float64)
                        for bst, bi in trained:
                            tree_c_sum += np.asarray(bst.predict(chunk, num_iteration=bi), dtype=np.float64)
                        pt_sum[s:e] = lin_chunk + 0.40 * (tree_c_sum * inv_k)
                    else:
                        for bst, bi in trained:
                            pt_sum[s:e] += np.asarray(bst.predict(chunk, num_iteration=bi), dtype=np.float64)
                    del chunk
            else:
                for bst, bi in trained:
                    pt_sum += np.asarray(bst.predict(Zt_a, num_iteration=bi), dtype=np.float64)
        del trained
        if is_lin_res and w_ridge is not None:
            lin_val = (
                y_mean_r + Zv_clean @ w_ridge
                if (Zv_clean is not None and n_val_cal > 0)
                else np.zeros(0, dtype=np.float64)
            )
            pv_out = lin_val + 0.40 * (pv_sum * inv_k)
            if stream_test:
                pt_out = pt_sum
            else:
                lin_test = (
                    y_mean_r + Zt_clean @ w_ridge
                    if (Zt_clean is not None and n_test > 0)
                    else np.zeros(0, dtype=np.float64)
                )
                pt_out = lin_test + 0.40 * (pt_sum * inv_k)
            return pv_out, pt_out
        return pv_sum * inv_k, pt_sum * inv_k

    def _sigma_vec(src_map: Mapping[str, np.ndarray] | None, h_key: str, expected_len: int) -> np.ndarray | None:
        if not use_vol_standardization or src_map is None or h_key not in src_map:
            return None
        arr = np.asarray(src_map[h_key], dtype=np.float64)
        if arr.shape[0] != expected_len:
            raise ValueError(f"sigma[{h_key}] 长度 {arr.shape[0]} != {expected_len}")
        return np.clip(np.where(np.isfinite(arr) & (arr > 0.0), arr, 20.0), 8.0, 500.0)

    sp_te_arr: np.ndarray | None = None
    if is_specialist_reg and test_spread_bp is not None:
        sp_raw = np.asarray(test_spread_bp, dtype=np.float64)
        if sp_raw.shape[0] != n_test:
            raise ValueError(f"test_spread_bp 长度 {sp_raw.shape[0]} != n_test {n_test}")
        sp_te_arr = np.maximum(0.0, np.where(np.isfinite(sp_raw), sp_raw, 10.0))

    cal_val_true_entry: dict[str, np.ndarray] = {}
    cal_val_true_cont: dict[str, np.ndarray] = {}
    eff_sig_test_by_h: dict[str, np.ndarray | None] = {}
    for h in avail_hs:
        sc_h = _sigma_vec(sigma_core_by_h, h, n_core)
        sv_h = _sigma_vec(sigma_val_by_h, h, n_val)
        st_h = _sigma_vec(sigma_test_by_h, h, n_test)
        eff_sig_test_by_h[h] = st_h
        yc_c = np.asarray(targets_core["cont_mid_targets"][h], dtype=np.float64)
        yv_c = np.asarray(targets_val["cont_mid_targets"][h], dtype=np.float64)
        if sc_h is not None and sv_h is not None:
            yc_c = np.where(np.isfinite(yc_c), np.clip(yc_c / sc_h, -6.0, 6.0), np.nan)
            yv_c = np.where(np.isfinite(yv_c), np.clip(yv_c / sv_h, -6.0, 6.0), np.nan)

        pv_c, pt_c = _fit_ensemble_one(yc_c, yv_c, is_binary=False)
        pred_cont_val[h] = pv_c
        pred_cont_test[h] = pt_c
        cal_val_true_cont[h] = yv_c if not use_purged_split else yv_c[cal_mask]

        if sp_te_arr is not None:
            # 专职模式仅训练并校准纯中价 alpha，进场点差按个股事前 spread_bp 逐票扣除
            pred_entry_val[h] = pv_c
            pred_entry_test[h] = pt_c
            cal_val_true_entry[h] = cal_val_true_cont[h]
        else:
            yc_e = np.asarray(targets_core["entry_targets"][h], dtype=np.float64)
            yv_e = np.asarray(targets_val["entry_targets"][h], dtype=np.float64)
            if sc_h is not None and sv_h is not None:
                yc_e = np.where(np.isfinite(yc_e), np.clip(yc_e / sc_h, -6.0, 6.0), np.nan)
                yv_e = np.where(np.isfinite(yv_e), np.clip(yv_e / sv_h, -6.0, 6.0), np.nan)
            pv_e, pt_e = _fit_ensemble_one(yc_e, yv_e, is_binary=False)
            pred_entry_val[h] = pv_e
            pred_entry_test[h] = pt_e
            cal_val_true_entry[h] = yv_e if not use_purged_split else yv_e[cal_mask]

        _, pt_h = _fit_ensemble_one(
            np.asarray(targets_core["hazard_targets"][h], dtype=np.float64),
            np.asarray(targets_val["hazard_targets"][h], dtype=np.float64),
            is_binary=True,
        )
        pred_haz_test[h] = np.clip(pt_h, 0.0, 1.0)

    del _fit_ensemble_one
    ds_core = None
    ds_val = None
    Zc_a = None
    Zv_a = None
    Zv_es = None
    Zv_cal = None
    Zt_a = None
    Zc_clean = None
    Zv_clean = None
    Zt_clean = None
    w_c_pos = None
    gram_all = None

    # 4. W4-P2 + P0-16(b)(c)：在未见 D_val_cal 上做分期限边际 PAVA-HAC 校准；专职模式启用 100 箱与有限 T 带宽修正
    n_cal_u_days = max(1, len(cal_days))
    eff_cal_max_bins = 100 if is_specialist_reg else 60
    eff_cal_hac_lag = min(5, max(1, n_cal_u_days // 6)) if is_specialist_reg else 5
    eff_cal_sidak_z = (
        float(SIDAK_Z_K6) * math.sqrt(float(n_cal_u_days) / (float(n_cal_u_days) + 30.0))
        if is_specialist_reg
        else float(SIDAK_Z_K7)
    )
    cal_cont = calibrate_post_selection_horizon_d_val(
        val_raw_pred_by_h=pred_cont_val,
        val_true_by_h=cal_val_true_cont,
        val_dates=val_dates_cal,
        min_bin_obs=min_bin_obs,
        sidak_z=eff_cal_sidak_z,
        max_bins=eff_cal_max_bins,
        hac_lag=eff_cal_hac_lag,
    )
    if sp_te_arr is not None:
        cal_entry = cal_cont
    else:
        cal_entry = calibrate_post_selection_horizon_d_val(
            val_raw_pred_by_h=pred_entry_val,
            val_true_by_h=cal_val_true_entry,
            val_dates=val_dates_cal,
            min_bin_obs=min_bin_obs,
            sidak_z=eff_cal_sidak_z,
            max_bins=eff_cal_max_bins,
            hac_lag=eff_cal_hac_lag,
        )
    pred_entry_lcb_test: dict[str, np.ndarray] = {}
    pred_cont_mid_lcb_test: dict[str, np.ndarray] = {}
    for h in avail_hs:
        c_lcb_h = _apply_lcb_calibration(
            pred_cont_test[h],
            cal_cont["per_horizon"].get(h, {}),
            cal_cont["per_horizon_models"].get(h),
            post_selection_model=None,
        )
        st_h = eff_sig_test_by_h.get(h)
        if st_h is not None:
            c_lcb_h = np.where(np.isfinite(c_lcb_h), np.clip(c_lcb_h, -6.0, 6.0) * st_h, np.nan)
            pred_cont_test[h] = np.where(np.isfinite(pred_cont_test[h]), np.clip(pred_cont_test[h], -6.0, 6.0) * st_h, np.nan)
        if sp_te_arr is not None:
            e_lcb_h = np.where(np.isfinite(c_lcb_h), c_lcb_h - sp_te_arr, np.nan)
            pred_entry_test[h] = np.where(np.isfinite(pred_cont_test[h]), pred_cont_test[h] - sp_te_arr, np.nan)
        else:
            e_lcb_h = _apply_lcb_calibration(
                pred_entry_test[h],
                cal_entry["per_horizon"].get(h, {}),
                cal_entry["per_horizon_models"].get(h),
                post_selection_model=None,
            )
            if st_h is not None:
                e_lcb_h = np.where(np.isfinite(e_lcb_h), np.clip(e_lcb_h, -6.0, 6.0) * st_h, np.nan)
                pred_entry_test[h] = np.where(np.isfinite(pred_entry_test[h]), np.clip(pred_entry_test[h], -6.0, 6.0) * st_h, np.nan)
        pred_entry_lcb_test[h] = e_lcb_h
        pred_cont_mid_lcb_test[h] = c_lcb_h

    # 剔除不可直接 JSON 序列化的模型对象后再放入摘要
    cal_summary = {
        k: v for k, v in cal_entry.items()
        if k not in ("post_selection_model", "per_horizon_models")
    }
    fold_audit = {
        "skipped": False,
        "skip_reason": None,
        "market": mkt,
        "regime": reg,
        "side": sd,
        "admitted_count": len(adm_idx),
        "available_horizons": list(avail_hs),
        "dataset_reused_count": int(ds_reuse_cnt),
        "ensemble_size": len(ensemble_specs),
        "max_bin": int(max_bin),
        "l2_pre60s_physically_dropped": (reg == "confirmed_wakeup"),
        "unified_intraday_mode": (reg == "unified_intraday"),
        "vol_standardized_mode": bool(use_vol_standardization and sigma_core_by_h is not None and sigma_val_by_h is not None),
        "mid_alpha_per_stock_spread_deduction": bool(sp_te_arr is not None),
        "clone_threshold_used": float(eff_clone_threshold),
        "max_morning_static_reps_used": (None if reg == "opening_anchor" else max_morning_static_reps),
        "admission_audit": adm_audit,
        "pava_calibration_source": str(cal_entry["pava_calibration_source"]),
        "pava_uses_insample_tr_pred": False,
        "sidak_z": float(eff_cal_sidak_z),
        "d_val_split_mode": d_val_split_mode,
        "early_stopping_enabled": bool(use_early_stopping),
        "eff_num_boost_round": int(eff_num_boost_round),
        "d_val_unique_days": len(uniq_val_days),
        "d_val_es_days": len(es_days),
        "d_val_purge_days": (1 if use_purged_split else 0),
        "d_val_cal_days": len(cal_days),
        "d_val_es_rows": int(np.count_nonzero(es_mask)),
        "d_val_cal_rows": int(n_val_cal),
        "pava_uses_marginal_per_horizon": True,
    }
    return {
        "market": mkt,
        "regime": reg,
        "side": sd,
        "fold_audit": fold_audit,
        "pred_entry_val": pred_entry_val,
        "pred_entry_test": pred_entry_test,
        "pred_entry_lcb_test": pred_entry_lcb_test,
        "pred_cont_mid_test": pred_cont_test,
        "pred_cont_mid_lcb_test": pred_cont_mid_lcb_test,
        "pred_hazard_test": pred_haz_test,
        "calibration": cal_summary,
    }


def aggregate_w4_p14_fold_audits(fold_audits: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """W4-P14：严格汇总各折审计字段；若任何折缺失或含样本内 tr_pred PAVA 立即抛错。"""
    valid_sources = frozenset({
        "purged_out_of_core_d_val",
        "sidak_z_2_44_fallback",
        "skipped_empty_admitted",
        "skipped_no_horizons",
    })
    skipped_cnt = 0
    active_cnt = 0
    for idx, fa in enumerate(fold_audits):
        if "pava_uses_insample_tr_pred" not in fa:
            raise ValueError(f"W4-P14 折 {idx} 缺少 pava_uses_insample_tr_pred 字段")
        if fa["pava_uses_insample_tr_pred"] is not False:
            raise CausalLeakageError(
                f"W4-P14 违约：折 {idx} 启用了样本内 tr_pred PAVA ({fa['pava_uses_insample_tr_pred']!r})"
            )
        src = str(fa.get("pava_calibration_source", ""))
        if src not in valid_sources:
            raise ValueError(f"W4-P14 折 {idx} pava_calibration_source 非法: {src!r}")
        if fa.get("skipped", False):
            skipped_cnt += 1
        else:
            active_cnt += 1
    return {
        "schema": "t0fp.wave4.w4_p14_fold_audit_summary.v1",
        "total_folds": len(fold_audits),
        "active_folds": int(active_cnt),
        "skipped_folds": int(skipped_cnt),
        "any_insample_tr_pred_pava": False,
        "passed": True,
    }
