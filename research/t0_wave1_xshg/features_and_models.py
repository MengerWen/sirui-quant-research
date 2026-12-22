"""沪市 XSHG 波次 1 物理截断物化、三日因果不变性证明、在线 PAVA 校准与双锚点实证引擎。"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from hashlib import sha256
import json
import math
import multiprocessing
import os
from pathlib import Path
import sys
import time
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd

from research.t0_eval_fixture import dev_catalog, wave_spec_schema
from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DEV_MIN_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
    materialize_wangly_dev_sealed_inputs,
    scan_ast_raw_parquet_violations,
)
from research.t0_eval_fixture.eval_kernel import (
    BookDepthTable,
    DualAnchorReport,
    SignalEvent,
    T1StockInventory,
    TrialLedger,
    _barra_residualize_section,
    assert_causal_invariance,
    compare_dual_anchor_reports,
    compute_clean_label,
    eval_kernel_sha256,
    evaluate_dual_anchor,
)
from research.t0_eval_fixture.execution import FEE_BP
from research.t0_eval_fixture.gates import OOF
from research.t0_eval_fixture.wave_spec_schema import WaveSpec, load_and_validate_wave_spec

from .panel_runner import PANEL_S3_PREFIX, PROBES, PayloadNativeS3
from .panel_schema import (
    AM_CLOSE_NS,
    AM_EXIT_SESS_NS,
    CAUSAL_SNAPSHOT_FEATURE_COLS,
    DECISION_CUTOFFS_NS,
    FLAG_BOOK_VALID,
    FLAG_ENTRY_1M_BUY_LOCKED,
    FLAG_ENTRY_1M_SELL_LOCKED,
    FLAG_IS_ST,
    FLAG_L1_HALTED,
    HORIZON_NAMES,
    MINUTE_NS,
    NO_LIMIT_DIST_BP,
    PM_EXIT_SESS_NS,
    PM_OPEN_NS,
    SECOND_NS,
    exit_decision_ns,
    read_panel_parquet_bytes,
)

WENJIE_MOUNT = Path("/home/wenjie/hdd-store")
WENJIE_FUTURES_ROOT = WENJIE_MOUNT / "outputs/sirui/published/rqdata-futures-contracts/rq-futures-contracts-20261102-r01"
FUTURES_MANIFEST_SHA = "121199cdfd45bd31205e811183f4e9cd1a9330bea169f39c53f81e42594933ee"

WENJIE_FC_REF_ROOT = WENJIE_MOUNT / "outputs/sirui/published/factor-candidates-reference/fc-batch1a-rq-20261102-r01"
FC_REF_MANIFEST_SHA = "eb361c5b593d7d32b6855c194a6e83222098d5244edc12b436d06b4443cf58cb"
FC_CALENDAR_SHA = "c95fb30b60fe739547bad8f2c763100ddb67d834b5dc30b36a136655502f6627"

WENJIE_XSHG_REF_ROOT = WENJIE_MOUNT / "outputs/sirui/algobench/anchors/raw/reference/XSHG/v1"
XSHG_REF_MANIFEST_SHA = "a0e36df4a67fd4672227b0c3ab98b7bfb81f63f083126359ab00563297fd3ce5"

WENJIE_SSE340_COLLECTION = WENJIE_MOUNT / "outputs/sirui/sse-latest-20261103-01a19eb6/collections/2026-10-30/collection.json"
SSE340_COLLECTION_SHA = "cbb07fd89a3a3a6c451bd81c34cf4834ad670cb688c07acdb7d86595b1cbd158"

EXPECTED_KERNEL_SHA256 = "ac457a4700eab1fbaf5daa6baf1d1fb83addd5a6591162ba82d938439751cb29"
EXPECTED_DEV_CATALOG_SHA256 = "a98f634ab1449a8e4e185d0d2b67e40e85229e21d5177f053a64e668e4885d4b"
EXPECTED_WAVE_SPEC_SCHEMA_SHA256 = "2854ef3003805583a4e0591ed68fc2f24931d93b3a9368eedf09df9c45468673"
EXPECTED_BOOK_SHA256 = "de830979fc4de7cbc0f0aca21ed5be1f1572a8b37e95f26b6cc93056e6540682"

# 保守期货 1 分钟线送达延迟缓冲 (data-contracts.md III.3：严禁把 09:35 标签分钟线当作 09:35:00 已送达)
FUTURES_1M_DELIVERY_LAG_NS = 5 * SECOND_NS
# R1-4: Arm 1A 为 09:35 单截点基准保留 09:35:00 口径；Arm 1B 严格 R-clock 对 SSE340 施加 +5s 实收缓冲 (09:35:05)
SSE340_ARM1A_AVAILABLE_AT_NS = (9 * 60 + 35) * MINUTE_NS
SSE340_ARM1B_AVAILABLE_AT_NS = (9 * 60 + 35) * MINUTE_NS + 5 * SECOND_NS
SSE340_AVAILABLE_AT_NS = SSE340_ARM1B_AVAILABLE_AT_NS
SSE340_DECAY_HALFLIFE_MIN = 45.0
PRIMARY_TRIAL_HORIZON = "30m"

SYMMETRIC_PAVA_GATE_CONFIG: dict[str, Any] = {
    "calibration": "causal_online_pava_pointwise_lookup",
    "n_bins": 100,
    "min_history_rows": 200,
    "min_net_edge_bp": 0.0,
    "require_positive_edge": True,
    "friction_formula": "FEE_BP + 0.5 * snap_spread_bp",
    "max_spread_bp_board_60": 35.0,
    "max_spread_bp_board_688": 55.0,
    "max_per_slot_board_side": None,
    "same_stock_same_timestamp_tiebreak": "higher_net_edge_side_only",
}

WAVE1_XSHG_21_FEATURES: tuple[str, ...] = (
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
    "snap_cancel_asym_15s",
    "snap_cancel_asym_60s",
    "snap_turnover_ratio_prior20d_slot",
    "dist_to_limit_up_bp",
    "dist_to_limit_down_bp",
    "fut_if_ih_im_lead_1m",
    "sector_peer_ret_1m",
    "board_is_star688",
    "morning_sse340_prior_score_decayed",
)

ARM1A_SNAP_EXTRA_FEATURES: tuple[str, ...] = (
    "snap_l1_imb",
    "snap_l5_imb",
    "snap_l10_imb",
    "snap_book_slope_buy",
    "snap_book_slope_sell",
    "snap_microprice_dev_bp",
    "snap_spread_bp",
    "dist_to_limit_up_bp",
    "dist_to_limit_down_bp",
    "board_is_star688",
)


def make_wenjie_s3_byte_reader(store: PayloadNativeS3 | None = None) -> Callable[[dict[str, Any]], bytes]:
    """构造将 /home/wenjie/hdd-store/... 映射为本机 127.0.0.1:9000 原生对象读取并强校验 SHA-256 的读取器。"""
    s3 = store if store is not None else PayloadNativeS3("wenjie")

    def _reader(rec: dict[str, Any]) -> bytes:
        p = Path(rec["path"])
        try:
            key = p.relative_to(WENJIE_MOUNT).as_posix()
        except ValueError:
            key = str(rec["path"]).lstrip("/")
        raw = s3.get(key)
        if raw is None:
            raise FileNotFoundError(f"wenjie S3 未找到对象: {key}")
        exp_bytes = rec.get("bytes")
        if exp_bytes is not None and len(raw) != int(exp_bytes):
            raise ValueError(f"S3 对象长度不符 ({len(raw)} != {exp_bytes}): {key}")
        exp_sha = rec.get("sha256")
        if exp_sha is not None and sha256(raw).hexdigest() != exp_sha:
            raise ValueError(f"S3 对象 SHA-256 不符: {key}")
        return raw

    return _reader


def extract_spec_position_mode(spec_path: str | Path) -> str:
    """从原始规格卡 JSON 读取可选字段 position_mode（WaveSpec 数据类未映射可选键）。"""
    raw_doc = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    val = raw_doc.get("position_mode", "stage2_unit")
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"wave_spec position_mode 非法: {val!r}")
    return val.strip()


def validate_primary_ledger_contract(spec_path: str | Path, spec: WaveSpec) -> tuple[str, str]:
    """核验沪市预冻结主台账身份：horizon 固定 '30m' 且 position_mode 固定 'stage2_unit'。"""
    pos_mode = extract_spec_position_mode(spec_path)
    if PRIMARY_TRIAL_HORIZON != "30m" or pos_mode != "stage2_unit":
        raise RuntimeError(
            f"沪市预冻结主台账口径违约: horizon={PRIMARY_TRIAL_HORIZON}, position_mode={pos_mode}"
        )
    if spec.market != "XSHG" or spec.inherited_trial_count != 0:
        raise RuntimeError(
            f"沪市规格卡市场或继承台账计数异常: market={spec.market}, inherited={spec.inherited_trial_count}"
        )
    return PRIMARY_TRIAL_HORIZON, pos_mode


def verify_frozen_contracts(spec_path: str | Path, book_json_path: str | Path) -> tuple[WaveSpec, BookDepthTable, str]:
    """核验全部冻结文件 SHA-256、AST 零裸读 Parquet 门禁与 wave1_xshg_spec.json 契约。"""
    actual_kernel_sha = eval_kernel_sha256()
    if actual_kernel_sha != EXPECTED_KERNEL_SHA256:
        raise RuntimeError(
            f"eval_kernel.py SHA-256 被篡改: {actual_kernel_sha} != {EXPECTED_KERNEL_SHA256}"
        )
    actual_cat_sha = file_sha256(Path(dev_catalog.__file__).resolve())
    if actual_cat_sha != EXPECTED_DEV_CATALOG_SHA256:
        raise RuntimeError(
            f"dev_catalog.py SHA-256 被篡改: {actual_cat_sha} != {EXPECTED_DEV_CATALOG_SHA256}"
        )
    actual_spec_sha = file_sha256(Path(wave_spec_schema.__file__).resolve())
    if actual_spec_sha != EXPECTED_WAVE_SPEC_SCHEMA_SHA256:
        raise RuntimeError(
            f"wave_spec_schema.py SHA-256 被篡改: {actual_spec_sha} != {EXPECTED_WAVE_SPEC_SCHEMA_SHA256}"
        )

    pkg_dir = Path(__file__).resolve().parent
    fixture_dir = Path(dev_catalog.__file__).resolve().parent
    violations = scan_ast_raw_parquet_violations(fixture_dir) + scan_ast_raw_parquet_violations(pkg_dir)
    if violations:
        raise RuntimeError(f"检测到绕过 DevSealedCatalog 的裸 Parquet 调用: {violations}")

    spec = load_and_validate_wave_spec(spec_path, min_expected_trials=0)
    if (
        spec.market != "XSHG"
        or set(spec.boards) != {"60", "688"}
        or spec.inherited_trial_count != 0
        or spec.max_date != DEV_MAX_DATE
        or tuple(spec.features_added) != WAVE1_XSHG_21_FEATURES
    ):
        raise ValueError("wave1_xshg_spec.json 核心字段与沪市波次 1 契约不一致")

    book_p = Path(book_json_path)
    book_sha = file_sha256(book_p)
    if book_sha != EXPECTED_BOOK_SHA256:
        raise RuntimeError(f"Stage0 book.json SHA-256 不匹配: {book_sha} != {EXPECTED_BOOK_SHA256}")
    book_doc = json.loads(book_p.read_text(encoding="utf-8"))
    if int(book_doc.get("date_count", 0)) != 425 or book_doc.get("last") != DEV_MAX_DATE:
        raise RuntimeError("Stage0 book.json 未覆盖完整 425 个开发日")
    book_depth = BookDepthTable.from_stage0_book_json(book_doc)
    return spec, book_depth, book_sha


def materialize_wenjie_sealed_inputs(
    out_dir: str | Path,
    *,
    byte_reader: Callable[[dict[str, Any]], bytes] | None = None,
) -> dict[str, Any]:
    """在 wenjie 热区经 DevSealedCatalog 一次性将跨期期货与基准整表物理截断至 <= 2025-09-30。"""
    reader = byte_reader if byte_reader is not None else make_wenjie_s3_byte_reader()
    return materialize_wangly_dev_sealed_inputs(
        out_dir,
        futures_root=WENJIE_FUTURES_ROOT,
        futures_manifest_sha=FUTURES_MANIFEST_SHA,
        industry_root=WENJIE_FC_REF_ROOT,
        industry_manifest_sha=FC_REF_MANIFEST_SHA,
        max_date=DEV_MAX_DATE,
        byte_reader=reader,
        network_audit="wenjie_local_minio_verified_bytes",
    )


def trading_minutes_since_available(
    clock_ns: np.ndarray | int,
    available_at_ns: int = SSE340_ARM1B_AVAILABLE_AT_NS,
) -> np.ndarray | float:
    """计算相对 available_at_ns 已流逝的连续竞价交易分钟数（扣除 11:30-13:00 午休）。"""
    scalar = isinstance(clock_ns, (int, np.integer))
    t = np.atleast_1d(np.asarray(clock_ns, dtype=np.int64))
    am_elapsed_ns = np.clip(np.minimum(t, AM_CLOSE_NS) - int(available_at_ns), 0, None)
    pm_elapsed_ns = np.where(t > PM_OPEN_NS, t - PM_OPEN_NS, 0)
    mins = (am_elapsed_ns + pm_elapsed_ns).astype(np.float64) / float(MINUTE_NS)
    return float(mins[0]) if scalar else mins


def compute_decayed_sse340_prior(
    decision_at_ns: np.ndarray,
    raw_sse340_score: np.ndarray,
    *,
    available_at_ns: int = SSE340_ARM1B_AVAILABLE_AT_NS,
    halflife_min: float = SSE340_DECAY_HALFLIFE_MIN,
) -> np.ndarray:
    """decision_at_ns < available_at_ns（含 Arm 1B 的 09:31 与 09:35:00）严格置 0，>= available_at_ns 指数衰减。"""
    t = np.asarray(decision_at_ns, dtype=np.int64)
    s = np.nan_to_num(np.asarray(raw_sse340_score, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    avail = t >= int(available_at_ns)
    elapsed_m = trading_minutes_since_available(t, available_at_ns=available_at_ns)
    decay = np.exp(-elapsed_m * (math.log(2.0) / halflife_min))
    return np.where(avail, s * decay, 0.0)


def compute_causal_sector_peer_ret_1m(
    available_at_ns: np.ndarray,
    decision_at_ns: np.ndarray,
    code_ids: np.ndarray,
    industry_ids: np.ndarray,
    ret_1m_bp: np.ndarray,
    *,
    is_grid: np.ndarray | None = None,
    return_max_avail: bool = False,
) -> np.ndarray | tuple[np.ndarray, np.ndarray]:
    """严格按 available_at_ns <= decision_at_ns 计算单日内留一法同申万一级行业同伴 1 分钟收益及同伴最大可用时戳。"""
    n = len(decision_at_ns)
    if n == 0:
        z_f = np.zeros(0, dtype=np.float64)
        z_i = np.zeros(0, dtype=np.int64)
        return (z_f, z_i) if return_max_avail else z_f

    out = np.zeros(n, dtype=np.float64)
    peer_max_avail = np.zeros(n, dtype=np.int64)
    avail = np.asarray(available_at_ns, dtype=np.int64)
    dec = np.asarray(decision_at_ns, dtype=np.int64)
    codes = np.asarray(code_ids, dtype=np.int32)
    inds = np.asarray(industry_ids, dtype=np.int32)
    rets = np.asarray(ret_1m_bp, dtype=np.float64)
    finite = np.isfinite(rets) & (avail > 0) & (avail <= dec) & (inds >= 0)

    # 1. 固定截点：仅用同一截点 t 且 avail <= t 的有效行业同伴做精确留一法均值与留一法最大可用时戳
    grid_mask = (np.ones(n, dtype=bool) if is_grid is None else np.asarray(is_grid, dtype=bool))
    for t_cut in np.unique(dec[grid_mask]):
        idx = np.flatnonzero(grid_mask & (dec == t_cut))
        v_idx = idx[finite[idx]]
        if len(v_idx) < 2:
            continue
        g_ids = inds[v_idx]
        r_vals = rets[v_idx]
        a_vals = avail[v_idx]
        max_g = int(g_ids.max()) + 1
        cnt_g = np.bincount(g_ids, minlength=max_g)
        sum_g = np.bincount(g_ids, weights=r_vals, minlength=max_g)
        peer_cnt = cnt_g[g_ids] - 1
        peer_sum = sum_g[g_ids] - r_vals
        out[v_idx] = np.where(peer_cnt >= 1, peer_sum / np.maximum(peer_cnt, 1), 0.0)

        if return_max_avail:
            max1_val = np.zeros(max_g, dtype=np.int64)
            max1_pos = np.full(max_g, -1, dtype=np.int64)
            max2_val = np.zeros(max_g, dtype=np.int64)
            for pos_local, (g_k, av_k) in enumerate(zip(g_ids.tolist(), a_vals.tolist())):
                if av_k >= max1_val[g_k]:
                    max2_val[g_k] = max1_val[g_k]
                    max1_val[g_k] = av_k
                    max1_pos[g_k] = pos_local
                elif av_k > max2_val[g_k]:
                    max2_val[g_k] = av_k
            for pos_local, (row_global, g_k) in enumerate(zip(v_idx.tolist(), g_ids.tolist())):
                if cnt_g[g_k] < 2:
                    peer_max_avail[row_global] = 0
                elif pos_local == max1_pos[g_k]:
                    peer_max_avail[row_global] = max2_val[g_k]
                else:
                    peer_max_avail[row_global] = max1_val[g_k]

    # 2. 盘中任意 R-clock 唤醒点 t_wake：仅取 (t_wake - 300s, t_wake] 内已到达 (avail <= t_wake) 的各同伴最新观测
    wake_indices = np.flatnonzero(~grid_mask)
    if len(wake_indices):
        valid_pool = np.flatnonzero(finite)
        if len(valid_pool):
            order = valid_pool[np.argsort(avail[valid_pool], kind="stable")]
            ord_avail = avail[order]
            ord_codes = codes[order]
            ord_inds = inds[order]
            ord_rets = rets[order]
            for w_i in wake_indices:
                g_target = int(inds[w_i])
                if g_target < 0:
                    continue
                t_w = int(dec[w_i])
                c_self = int(codes[w_i])
                right = int(np.searchsorted(ord_avail, t_w, side="right"))
                left = int(np.searchsorted(ord_avail, t_w - 300 * SECOND_NS, side="left"))
                if right <= left:
                    continue
                sl_inds = ord_inds[left:right]
                hit = np.flatnonzero((sl_inds == g_target) & (ord_codes[left:right] != c_self))
                if not len(hit):
                    continue
                sub_codes = ord_codes[left:right][hit]
                sub_rets = ord_rets[left:right][hit]
                sub_avails = ord_avail[left:right][hit]
                seen_peers: dict[int, tuple[float, int]] = {}
                for pc_id, pr_val, pa_val in zip(sub_codes.tolist(), sub_rets.tolist(), sub_avails.tolist()):
                    seen_peers[pc_id] = (pr_val, pa_val)
                if seen_peers:
                    out[w_i] = float(sum(v[0] for v in seen_peers.values()) / len(seen_peers))
                    peer_max_avail[w_i] = max(v[1] for v in seen_peers.values())

    return (out, peer_max_avail) if return_max_avail else out


def compute_causal_futures_lead_1m(
    decision_at_ns: np.ndarray,
    board_is_star688: np.ndarray,
    stock_ret_1m_bp: np.ndarray,
    fut_avail_ns: np.ndarray,
    fut_if_ret_1m_bp: np.ndarray,
    fut_ih_ret_1m_bp: np.ndarray,
    fut_im_ret_1m_bp: np.ndarray,
    *,
    return_used_avail: bool = False,
) -> np.ndarray | tuple[np.ndarray, np.ndarray]:
    """严格从 fut_avail_ns (= bar_end + 5s) <= decision_at_ns 的最新股指期货分钟收益计算领滞差。

    若决策时刻尚无任何已送达期指分钟线（例如 09:31:00，首根 09:31 期指 bar 于 09:31:05 到达），
    期指领滞严格返回 0.0 且 used_avail_ns 返回 0。
    """
    t = np.asarray(decision_at_ns, dtype=np.int64)
    is_star = np.asarray(board_is_star688, dtype=np.float64) > 0.5
    s_ret = np.nan_to_num(np.asarray(stock_ret_1m_bp, dtype=np.float64), nan=0.0)
    f_ts = np.asarray(fut_avail_ns, dtype=np.int64)
    if len(f_ts) == 0:
        z_f = np.zeros(len(t), dtype=np.float64)
        z_i = np.zeros(len(t), dtype=np.int64)
        return (z_f, z_i) if return_used_avail else z_f

    pos = np.searchsorted(f_ts, t, side="right") - 1
    valid = pos >= 0
    safe_pos = np.maximum(pos, 0)
    r_if = np.where(valid, np.asarray(fut_if_ret_1m_bp, dtype=np.float64)[safe_pos], 0.0)
    r_ih = np.where(valid, np.asarray(fut_ih_ret_1m_bp, dtype=np.float64)[safe_pos], 0.0)
    r_im = np.where(valid, np.asarray(fut_im_ret_1m_bp, dtype=np.float64)[safe_pos], 0.0)

    comp = np.where(
        is_star,
        0.70 * r_im + 0.30 * r_if,
        0.50 * r_if + 0.30 * r_ih + 0.20 * r_im,
    )
    lead = np.where(valid, comp - s_ret, 0.0)
    used_avail = np.where(valid, f_ts[safe_pos], 0).astype(np.int64)
    return (lead, used_avail) if return_used_avail else lead


def load_futures_1m_by_day(
    sealed_catalog: DevSealedCatalog,
    days: Sequence[str],
    *,
    futures_root: Path = WENJIE_FUTURES_ROOT,
) -> dict[str, dict[str, np.ndarray]]:
    """经物理二极管读取已截断 futures_coverage 与 <= 2025-09-30 分钟分片，生成各日因果期货序列 (+5s 缓冲)。"""
    cov_tbl = sealed_catalog.read_sealed_slice("futures_coverage")
    cov_df = cov_tbl.to_pandas()
    days_set = set(days)
    cov_df = cov_df.loc[
        cov_df["date"].isin(days_set)
        & cov_df["symbol"].isin(["IF", "IH", "IM"])
        & (cov_df["rank"] == 1)
    ].copy()

    unique_shards: dict[str, str] = {}
    for row in cov_df.itertuples(index=False):
        rel_p = str(row.price_path)
        unique_shards[rel_p] = str(row.price_sha256)

    def _read_shard(item: tuple[str, str]) -> tuple[str, pd.DataFrame]:
        rel_p, sha = item
        tbl = sealed_catalog.read_parquet(
            {"path": str(futures_root / rel_p), "sha256": sha},
            columns=["rq_code", "date", "timestamp", "open", "close"],
        )
        return rel_p, tbl.to_pandas()

    shard_frames: dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for rel_p, df_s in pool.map(_read_shard, sorted(unique_shards.items())):
            shard_frames[rel_p] = df_s

    by_day: dict[str, dict[str, np.ndarray]] = {}
    for d in days:
        sub_cov = cov_df.loc[cov_df["date"] == d]
        sym_series: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for row in sub_cov.itertuples(index=False):
            df_s = shard_frames[str(row.price_path)]
            bars = df_s.loc[
                (df_s["rq_code"] == row.rq_code) & (df_s["date"].astype(str).str[:10] == d)
            ].sort_values("timestamp")
            if bars.empty:
                continue
            ts_pd = pd.to_datetime(bars["timestamp"])
            bar_end_ns = (
                (ts_pd.dt.hour.to_numpy(np.int64) * 3600
                 + ts_pd.dt.minute.to_numpy(np.int64) * 60
                 + ts_pd.dt.second.to_numpy(np.int64))
                * SECOND_NS
            )
            avail_ns = bar_end_ns + FUTURES_1M_DELIVERY_LAG_NS
            op = bars["open"].to_numpy(np.float64)
            cl = bars["close"].to_numpy(np.float64)
            prev_cl = np.empty_like(cl)
            prev_cl[0] = op[0] if op[0] > 0 else cl[0]
            prev_cl[1:] = cl[:-1]
            ret_bp = np.where(prev_cl > 0, (cl / prev_cl - 1.0) * 1e4, 0.0)
            sym_series[str(row.symbol)] = (avail_ns, ret_bp)

        if "IF" in sym_series:
            ref_ts = sym_series["IF"][0]
            r_if = sym_series["IF"][1]

            def _align_sym(sym: str) -> np.ndarray:
                if sym not in sym_series:
                    return np.zeros(len(ref_ts), dtype=np.float64)
                s_ts, s_ret = sym_series[sym]
                if len(s_ts) == len(ref_ts) and np.array_equal(s_ts, ref_ts):
                    return s_ret
                mp = dict(zip(s_ts.tolist(), s_ret.tolist()))
                return np.array([mp.get(int(t_v), 0.0) for t_v in ref_ts.tolist()], dtype=np.float64)

            by_day[d] = {
                "avail_ns": ref_ts,
                "IF": r_if,
                "IH": _align_sym("IH"),
                "IM": _align_sym("IM"),
            }
        else:
            by_day[d] = {
                "avail_ns": np.zeros(0, dtype=np.int64),
                "IF": np.zeros(0, dtype=np.float64),
                "IH": np.zeros(0, dtype=np.float64),
                "IM": np.zeros(0, dtype=np.float64),
            }
    return by_day


def load_t1_industry_by_day(
    catalog: DevSealedCatalog,
    byte_reader: Callable[[dict[str, Any]], bytes],
    days: Sequence[str],
    prev_trading_day: Mapping[str, str],
) -> tuple[dict[str, dict[str, int]], list[str]]:
    """严格按 snapshot_date <= T-1 交易日 加载申万一级行业映射 (data-contracts.md II.1)。"""
    man_raw = byte_reader({
        "path": str(WENJIE_FC_REF_ROOT / "TRANSFER_MANIFEST.json"),
        "sha256": FC_REF_MANIFEST_SHA,
    })
    man = json.loads(man_raw)
    ind_entries: dict[str, dict[str, Any]] = {}
    for item in man["files"]:
        rel = str(item["path"])
        if rel.startswith("industry/") and rel.endswith(".parquet"):
            snap_d = rel.removeprefix("industry/").removesuffix(".parquet")
            if snap_d <= DEV_MAX_DATE:
                ind_entries[snap_d] = item

    avail_snaps = sorted(ind_entries)
    snap_for_day: dict[str, str] = {}
    for d in days:
        t1 = prev_trading_day[d]
        cands = [s for s in avail_snaps if s <= t1]
        if not cands:
            raise RuntimeError(f"{d} (T-1={t1}) 缺少前置申万行业快照")
        snap_for_day[d] = cands[-1]

    needed_snaps = sorted(set(snap_for_day.values()))
    raw_maps: dict[str, dict[str, str]] = {}
    all_names: set[str] = set()
    for s_d in needed_snaps:
        ent = ind_entries[s_d]
        tbl = catalog.read_parquet(
            {"path": str(WENJIE_FC_REF_ROOT / ent["path"]), "sha256": ent["sha256"], "bytes": ent["bytes"]},
            columns=["code", "industry_name"],
            partition_date=s_d if s_d >= DEV_MIN_DATE else None,
        )
        df = tbl.to_pandas()
        m: dict[str, str] = {}
        for c_raw, ind_raw in zip(df["code"].tolist(), df["industry_name"].tolist()):
            if ind_raw is not None and pd.notna(ind_raw) and str(ind_raw).strip():
                c6 = str(c_raw).strip().split(".", 1)[0].zfill(6)
                name = str(ind_raw).strip()
                m[c6] = name
                all_names.add(name)
        raw_maps[s_d] = m

    sorted_names = sorted(all_names)
    name_to_id = {nm: idx for idx, nm in enumerate(sorted_names)}
    snap_id_maps = {
        s_d: {c: name_to_id[nm] for c, nm in m.items()}
        for s_d, m in raw_maps.items()
    }
    return {d: snap_id_maps[snap_for_day[d]] for d in days}, sorted_names


def load_xshg_l1_reference_matrices(
    catalog: DevSealedCatalog,
    byte_reader: Callable[[dict[str, Any]], bytes],
    days: Sequence[str],
    xshg_codes: Sequence[str],
) -> dict[str, Any]:
    """仅读取 <= 2025-09 的 XSHG/v1/universe 月度分片，构造 T-1 对数流通市值、累积复权因子与退市终端估值。"""
    base_man = json.loads(
        byte_reader({
            "path": str(WENJIE_XSHG_REF_ROOT / "manifest.json"),
            "sha256": XSHG_REF_MANIFEST_SHA,
        })
    )
    cal_raw = json.loads(
        byte_reader({
            "path": str(WENJIE_FC_REF_ROOT / "calendar.json"),
            "sha256": FC_CALENDAR_SHA,
        })
    )
    cal_dates = cal_raw["dates"] if isinstance(cal_raw, dict) else cal_raw
    prior_candidates = [str(d)[:10] for d in cal_dates if str(d)[:10] < DEV_MIN_DATE]
    if not prior_candidates:
        raise RuntimeError("无法从签收日历解析 2024-01-02 的上一交易日")
    prior_trading_day = max(prior_candidates)

    days_list = list(days)
    codes_list = list(xshg_codes)
    n_days, n_codes = len(days_list), len(codes_list)
    day_to_t = {d: i for i, d in enumerate(days_list)}
    code_to_j = {c: j for j, c in enumerate(codes_list)}

    wanted_months = sorted({d[:7] for d in days_list})
    raw_close = np.full((n_days, n_codes), np.nan, dtype=np.float64)
    raw_prev = np.full((n_days, n_codes), np.nan, dtype=np.float64)
    raw_circ = np.full((n_days, n_codes), np.nan, dtype=np.float64)
    delisted = np.zeros((n_days, n_codes), dtype=bool)

    cols = ["date", "code", "prev_close", "close", "circulation_a", "de_listed_date", "name"]

    def _read_month(ym: str) -> pd.DataFrame:
        if ym > DEV_MAX_DATE[:7]:
            raise RuntimeError(f"严禁读取超开发期月份参考分片: {ym}")
        u_row = next(r for r in base_man["months"][ym]["files"] if r["dataset"] == "universe")
        rec_entry: dict[str, Any] = {
            "path": str(WENJIE_XSHG_REF_ROOT / u_row["path"]),
            "sha256": u_row["sha256"],
        }
        if "bytes" in u_row and u_row["bytes"] is not None:
            rec_entry["bytes"] = u_row["bytes"]
        tbl = catalog.read_parquet(rec_entry, columns=cols)
        df = tbl.to_pandas()
        df["date_s"] = df["date"].astype(str).str[:10]
        df["code6"] = df["code"].astype(str).str.split(".").str[0].str.zfill(6)
        return df.loc[df["code6"].isin(code_to_j)]

    with ThreadPoolExecutor(max_workers=8) as pool:
        month_dfs = list(pool.map(_read_month, wanted_months))

    for df in month_dfs:
        for dt_s, grp in df.groupby("date_s"):
            if dt_s not in day_to_t:
                continue
            t = day_to_t[dt_s]
            idx = [code_to_j[c] for c in grp["code6"]]
            raw_close[t, idx] = pd.to_numeric(grp["close"], errors="coerce").to_numpy(float)
            raw_prev[t, idx] = pd.to_numeric(grp["prev_close"], errors="coerce").to_numpy(float)
            raw_circ[t, idx] = pd.to_numeric(grp["circulation_a"], errors="coerce").to_numpy(float)
            de_hit = (
                grp["name"].fillna("").astype(str).str.contains("退", regex=False).to_numpy(bool)
                | (grp["de_listed_date"].fillna("").astype(str).str[:10] == dt_s).to_numpy(bool)
            )
            delisted[t, idx] = de_hit

    # 链式累积复权因子：首日 2024-01-02 的盘前已知收盘价与流通股本取自当日 prev_close 与盘前股本结构
    cum_adj = np.ones((n_days, n_codes), dtype=np.float64)
    econ_close = np.full((n_days, n_codes), np.nan, dtype=np.float64)
    cur_adj = np.ones(n_codes, dtype=np.float64)
    last_cl = raw_prev[0].copy()
    last_circ = raw_circ[0].copy()

    t1_log_mcap = np.full((n_days, n_codes), np.nan, dtype=np.float64)
    t1_close = np.full((n_days, n_codes), np.nan, dtype=np.float64)

    for t in range(n_days):
        mcap_t1 = last_cl * last_circ
        valid_mcap = np.isfinite(mcap_t1) & (mcap_t1 > 0)
        t1_log_mcap[t] = np.where(valid_mcap, np.log(np.maximum(mcap_t1, 1.0)), np.nan)
        t1_close[t] = last_cl

        obs = np.isfinite(raw_close[t]) & (raw_close[t] > 0)
        has_ratio = obs & np.isfinite(last_cl) & (last_cl > 0) & np.isfinite(raw_prev[t]) & (raw_prev[t] > 0)
        ratio = np.where(has_ratio, last_cl / np.where(has_ratio, raw_prev[t], 1.0), 1.0)
        ratio = np.where(np.abs(ratio - 1.0) < 1e-6, 1.0, ratio)
        cur_adj = np.where(has_ratio, cur_adj * ratio, cur_adj)
        cum_adj[t] = cur_adj
        econ_close[t] = np.where(obs, raw_close[t] * cur_adj, np.nan)

        last_cl = np.where(obs, raw_close[t], last_cl)
        obs_circ = np.isfinite(raw_circ[t]) & (raw_circ[t] > 0)
        last_circ = np.where(obs_circ, raw_circ[t], last_circ)

    term_econ = np.full(n_codes, np.nan, dtype=np.float64)
    for t in range(n_days - 1, -1, -1):
        fill = (~np.isfinite(term_econ)) & np.isfinite(econ_close[t]) & (econ_close[t] > 0)
        term_econ = np.where(fill, econ_close[t], term_econ)
    terminal_mark_unadj = term_econ[None, :] / np.maximum(cum_adj, 1e-12)

    prev_map = dict(zip(days_list, [prior_trading_day, *days_list[:-1]], strict=True))
    return {
        "prev_trading_day": prev_map,
        "cum_adj": cum_adj,
        "t1_log_mcap": t1_log_mcap,
        "t1_close": t1_close,
        "delisted": delisted,
        "terminal_mark_unadj": terminal_mark_unadj,
    }


def load_sse340_dev_factor_cube(
    catalog: DevSealedCatalog,
    byte_reader: Callable[[dict[str, Any]], bytes],
    days: Sequence[str],
    xshg_codes: Sequence[str],
) -> tuple[dict[str, tuple[np.ndarray, np.ndarray]], list[str]]:
    """仅读取 <= 2025-09-30 的已签收沪市 340 列早盘因子分片，绝不触碰任何 > 2025-09-30 批次。"""
    col_doc = json.loads(
        byte_reader({
            "path": str(WENJIE_SSE340_COLLECTION),
            "sha256": SSE340_COLLECTION_SHA,
        })
    )
    if col_doc.get("exchange") != "XSHG" or len(col_doc.get("columns", [])) != 340:
        raise RuntimeError("沪市 340 因子集合元数据异常")
    feat_cols = list(col_doc["columns"])
    days_set = set(days)
    code_to_j = {c: j for j, c in enumerate(xshg_codes)}

    day_to_bank_root: dict[str, Path] = {}
    for bank in col_doc["banks"]:
        b_dev_days = [d for d in bank["dates"] if d in days_set and d <= DEV_MAX_DATE]
        if not b_dev_days:
            continue
        b_root = Path(bank["root"])
        for d in b_dev_days:
            day_to_bank_root[d] = b_root

    if set(day_to_bank_root) != days_set:
        raise RuntimeError("沪市 340 因子集合未完整覆盖 425 个开发日")

    read_cols = ["code", *feat_cols]

    def _fetch_day(d: str) -> tuple[str, np.ndarray, np.ndarray]:
        b_root = day_to_bank_root[d]
        rec_raw = byte_reader({"path": str(b_root / "day_receipts" / d / "model328/receipt.json")})
        rec = json.loads(rec_raw)
        if rec.get("status") != "accepted" or rec.get("date") != d:
            raise RuntimeError(f"沪市 340 日收据未签收: {d}")
        panel_art = next(a for a in rec["artifacts"] if a["role"] == "panel")
        tbl = catalog.read_parquet(
            {"path": str(panel_art["path"]), "sha256": str(panel_art["sha256"])},
            columns=read_cols,
            partition_date=d,
        )
        df = tbl.to_pandas()
        c6 = df["code"].astype(str).str.zfill(6)
        keep = c6.isin(code_to_j).to_numpy(bool)
        c_ids = np.array([code_to_j[c] for c in c6[keep]], dtype=np.int32)
        mat = df.loc[keep, feat_cols].to_numpy(dtype=np.float32, copy=True)
        return d, c_ids, mat

    by_day: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        for d, c_ids, mat in pool.map(_fetch_day, days):
            by_day[d] = (c_ids, mat)
    return by_day, feat_cols


def run_3day_causal_invariance_proof(
    *,
    panel_by_probe_day: Mapping[str, pd.DataFrame],
    futures_by_day: Mapping[str, Mapping[str, np.ndarray]],
    industry_by_day: Mapping[str, Mapping[str, int]],
    sse340_by_day: Mapping[str, tuple[np.ndarray, np.ndarray]],
    code_to_j: Mapping[str, int],
) -> dict[str, Any]:
    """在 3 个分层代表日运行 eval_kernel.assert_causal_invariance 未来截断、扰动与 1-tick 投毒负控自检。"""
    probe_cutoffs = (
        ("09:31", (9 * 60 + 31) * MINUTE_NS),
        ("09:35", (9 * 60 + 35) * MINUTE_NS),
        ("10:35", (10 * 60 + 35) * MINUTE_NS),
        ("14:15", (14 * 60 + 15) * MINUTE_NS),
    )
    weights_21 = np.linspace(0.35, 1.40, len(WAVE1_XSHG_21_FEATURES), dtype=np.float64)
    weights_21[17] = 1.85  # fut_if_ih_im_lead_1m
    weights_21[18] = 1.65  # sector_peer_ret_1m
    weights_21[20] = 2.10  # morning_sse340_prior_score_decayed

    day_receipts: list[dict[str, Any]] = []
    for d in PROBES:
        df_p = panel_by_probe_day[d]
        xshg_df = df_p.loc[df_p["market_board"].isin([0, 1]) & (df_p["max_feature_available_at_ns"] > 0)].copy()
        codes_s = xshg_df["code"].astype(str).tolist()
        c_ids = np.array([code_to_j[c] for c in codes_s], dtype=np.int64)
        ind_map = industry_by_day[d]
        ind_ids = np.array([ind_map.get(c, -1) for c in codes_s], dtype=np.int64)

        n_snap = len(xshg_df)
        fut_d = futures_by_day[d]
        n_fut = len(fut_d["avail_ns"])
        sse_cids, sse_mat = sse340_by_day[d]
        sse_raw_proxy = np.nanmean(sse_mat[:, :16].astype(np.float64), axis=1)
        n_sse = len(sse_cids)

        tot = n_snap + n_fut + n_sse
        stream_cols: dict[str, np.ndarray] = {
            "available_at_ns": np.concatenate([
                xshg_df["max_feature_available_at_ns"].to_numpy(np.int64),
                fut_d["avail_ns"].astype(np.int64),
                np.full(n_sse, SSE340_ARM1B_AVAILABLE_AT_NS, dtype=np.int64),
            ]),
            "event_kind": np.concatenate([
                np.zeros(n_snap, dtype=np.int64),
                np.ones(n_fut, dtype=np.int64),
                np.full(n_sse, 2, dtype=np.int64),
            ]),
            "code_id": np.concatenate([
                c_ids,
                np.full(n_fut, -1, dtype=np.int64),
                sse_cids.astype(np.int64),
            ]),
            "ind_id": np.concatenate([
                ind_ids,
                np.full(n_fut + n_sse, -1, dtype=np.int64),
            ]),
            "board_is_star": np.concatenate([
                (xshg_df["market_board"].to_numpy(np.int64) == 1).astype(np.float64),
                np.zeros(n_fut + n_sse, dtype=np.float64),
            ]),
            "turnover_3m_rmb": np.concatenate([
                np.nan_to_num(xshg_df["turnover_3m_rmb"].to_numpy(np.float64), nan=0.0),
                np.zeros(n_fut + n_sse, dtype=np.float64),
            ]),
            "fut_if_bp": np.concatenate([np.zeros(n_snap), fut_d["IF"], np.zeros(n_sse)]),
            "fut_ih_bp": np.concatenate([np.zeros(n_snap), fut_d["IH"], np.zeros(n_sse)]),
            "fut_im_bp": np.concatenate([np.zeros(n_snap), fut_d["IM"], np.zeros(n_sse)]),
            "sse340_score": np.concatenate([np.zeros(n_snap + n_fut), np.nan_to_num(sse_raw_proxy, nan=0.0)]),
        }
        for f_col in CAUSAL_SNAPSHOT_FEATURE_COLS[:17]:
            nan_fill = NO_LIMIT_DIST_BP if f_col in ("dist_to_limit_up_bp", "dist_to_limit_down_bp") else 0.0
            stream_cols[f_col] = np.concatenate([
                np.nan_to_num(xshg_df[f_col].to_numpy(np.float64), nan=nan_fill),
                np.zeros(n_fut + n_sse, dtype=np.float64),
            ])

        order = np.argsort(stream_cols["available_at_ns"], kind="stable")
        market_data = {k: v[order].copy() for k, v in stream_cols.items()}
        target_codes = np.unique(c_ids)
        target_pos = {int(cid): idx for idx, cid in enumerate(target_codes.tolist())}
        n_targets = len(target_codes)

        value_cols_to_perturb = [
            "fut_if_bp", "fut_ih_bp", "fut_im_bp", "sse340_score", "turnover_3m_rmb",
            *CAUSAL_SNAPSHOT_FEATURE_COLS[:17],
        ]

        def _causal_predictor(data: Mapping[str, np.ndarray], cut_ns: int) -> np.ndarray:
            ts = np.asarray(data["available_at_ns"], dtype=np.int64)
            vis = ts <= cut_ns
            kind = np.asarray(data["event_kind"], dtype=np.int64)[vis]
            v_ts = ts[vis]

            s_mask = kind == 0
            s_codes = np.asarray(data["code_id"], dtype=np.int64)[vis][s_mask]
            s_ts = v_ts[s_mask]
            s_inds = np.asarray(data["ind_id"], dtype=np.int64)[vis][s_mask]
            s_star = np.asarray(data["board_is_star"], dtype=np.float64)[vis][s_mask]
            s_turn3m = np.asarray(data["turnover_3m_rmb"], dtype=np.float64)[vis][s_mask]
            s_feats = {
                fc: np.asarray(data[fc], dtype=np.float64)[vis][s_mask]
                for fc in CAUSAL_SNAPSHOT_FEATURE_COLS[:17]
            }

            latest_idx_by_code: dict[int, int] = {}
            for row_k, cid in enumerate(s_codes.tolist()):
                prev_k = latest_idx_by_code.get(cid)
                if prev_k is None or s_ts[row_k] >= s_ts[prev_k]:
                    latest_idx_by_code[cid] = row_k

            active_cids = sorted(latest_idx_by_code)
            k_sel = np.array([latest_idx_by_code[c] for c in active_cids], dtype=np.int64)
            cur_avail = s_ts[k_sel]
            cur_dec = np.full(len(k_sel), cut_ns, dtype=np.int64)
            cur_cids = np.array(active_cids, dtype=np.int32)
            cur_inds = s_inds[k_sel].astype(np.int32)
            cur_star = s_star[k_sel]
            cur_ret1m = s_feats["ret_1m_bp"][k_sel]

            peer_ret = compute_causal_sector_peer_ret_1m(
                cur_avail, cur_dec, cur_cids, cur_inds, cur_ret1m, is_grid=np.ones(len(k_sel), dtype=bool)
            )

            f_mask = kind == 1
            f_ts = v_ts[f_mask]
            f_if = np.asarray(data["fut_if_bp"], dtype=np.float64)[vis][f_mask]
            f_ih = np.asarray(data["fut_ih_bp"], dtype=np.float64)[vis][f_mask]
            f_im = np.asarray(data["fut_im_bp"], dtype=np.float64)[vis][f_mask]
            if len(f_ts):
                f_ord = np.argsort(f_ts, kind="stable")
                f_ts, f_if, f_ih, f_im = f_ts[f_ord], f_if[f_ord], f_ih[f_ord], f_im[f_ord]
            fut_lead = compute_causal_futures_lead_1m(
                cur_dec, cur_star, cur_ret1m, f_ts, f_if, f_ih, f_im
            )

            p_mask = kind == 2
            sse_map: dict[int, float] = {}
            if np.any(p_mask):
                p_cids = np.asarray(data["code_id"], dtype=np.int64)[vis][p_mask]
                p_vals = np.asarray(data["sse340_score"], dtype=np.float64)[vis][p_mask]
                for pc, pv in zip(p_cids.tolist(), p_vals.tolist()):
                    sse_map[pc] = pv
            raw_prior = np.array([sse_map.get(int(c), 0.0) for c in active_cids], dtype=np.float64)
            decayed_prior = compute_decayed_sse340_prior(
                cur_dec, raw_prior, available_at_ns=SSE340_ARM1B_AVAILABLE_AT_NS
            )

            feat_21 = np.column_stack([
                s_feats["snap_l1_imb"][k_sel],
                s_feats["snap_l3_imb"][k_sel],
                s_feats["snap_l5_imb"][k_sel],
                s_feats["snap_l10_imb"][k_sel],
                s_feats["snap_book_slope_buy"][k_sel],
                s_feats["snap_book_slope_sell"][k_sel],
                s_feats["snap_total_qty_overhang"][k_sel],
                s_feats["snap_microprice_dev_bp"][k_sel],
                s_feats["snap_spread_bp"][k_sel],
                s_feats["snap_flow_signed_15s"][k_sel],
                s_feats["snap_flow_signed_60s"][k_sel],
                s_feats["snap_flow_signed_300s"][k_sel],
                s_feats["snap_cancel_asym_15s"][k_sel],
                s_feats["snap_cancel_asym_60s"][k_sel],
                np.log1p(np.maximum(s_turn3m[k_sel], 0.0) / 100_000.0),
                s_feats["dist_to_limit_up_bp"][k_sel],
                s_feats["dist_to_limit_down_bp"][k_sel],
                fut_lead,
                peer_ret,
                cur_star,
                decayed_prior,
            ])
            scores_act = np.tanh(feat_21 / 50.0) @ weights_21
            full_out = np.zeros(n_targets, dtype=np.float64)
            for c_val, sc in zip(active_cids, scores_act.tolist()):
                full_out[target_pos[int(c_val)]] = sc
            return full_out

        cutoff_checks: list[dict[str, Any]] = []
        for hhmm, cut_ns in probe_cutoffs:
            res = assert_causal_invariance(
                _causal_predictor,
                market_data,
                int(cut_ns),
                time_col="available_at_ns",
                value_cols=value_cols_to_perturb,
                run_builtin_poison_negative_control=True,
            )
            cutoff_checks.append({
                "cutoff": hhmm,
                **res,
            })

        day_receipts.append({
            "date": d,
            "total_market_events": tot,
            "target_xshg_stocks": n_targets,
            "cutoffs_verified": cutoff_checks,
            "all_passed": all(c["passed"] and c["poison_1tick_negative_control_caught"] for c in cutoff_checks),
        })

    proof_doc = {
        "schema": "t0fp.wave1.causal_invariance_proof.v2",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "max_date": DEV_MAX_DATE,
        "futures_1m_delivery_lag_ns": FUTURES_1M_DELIVERY_LAG_NS,
        "arm1b_sse340_available_at_ns": SSE340_ARM1B_AVAILABLE_AT_NS,
        "probes": list(PROBES),
        "total_checks": sum(len(r["cutoffs_verified"]) for r in day_receipts),
        "all_passed": all(r["all_passed"] for r in day_receipts),
        "max_abs_diff_truncation": max(
            c["max_abs_diff_truncation"] for r in day_receipts for c in r["cutoffs_verified"]
        ),
        "max_abs_diff_perturbation": max(
            c["max_abs_diff_perturbation"] for r in day_receipts for c in r["cutoffs_verified"]
        ),
        "all_poison_1tick_negative_controls_caught": all(
            c["poison_1tick_negative_control_caught"] for r in day_receipts for c in r["cutoffs_verified"]
        ),
        "days": day_receipts,
    }
    if not proof_doc["all_passed"]:
        raise RuntimeError("三代表日因果截断不变性或 1-tick 投毒负控自检未通过")
    assert_zero_security_codes(proof_doc)
    return proof_doc


def build_f5_forward_checkpoint_tables(
    days: Sequence[str],
    ckpt_times_ns: np.ndarray,
    ckpt_bid1: np.ndarray,
    ckpt_ask1: np.ndarray,
    ckpt_halted: np.ndarray,
    cum_adj: np.ndarray,
    terminal_mark_unadj: np.ndarray,
) -> dict[str, np.ndarray]:
    """在 (n_days × n_ckpts × n_codes) 因果盘口网格上做单遍逆向扫描，生成含当前检查点自身 (>= (day, ckpt))
    的最早可平仓点表 `at_or_after`（彻底修复 R1-7 off-by-one 跳过同日 14:56 等合法开板点问题）。
    """
    n_days, n_ckpts, n_codes = ckpt_bid1.shape
    b_ok = (~ckpt_halted[:, None, :]) & np.isfinite(ckpt_bid1) & (ckpt_bid1 > 0.0)
    a_ok = (~ckpt_halted[:, None, :]) & np.isfinite(ckpt_ask1) & (ckpt_ask1 > 0.0)
    both_ok = b_ok & a_ok & (ckpt_ask1 >= ckpt_bid1)
    mid = np.where(both_ok, 0.5 * (ckpt_bid1 + ckpt_ask1), np.nan)

    adj_3d = cum_adj[:, None, :]
    out: dict[str, np.ndarray] = {}

    for side_tag, need_bid in (("buy", True), ("sell", False)):
        own_ok = b_ok if need_bid else a_ok
        touch = ckpt_bid1 if need_bid else ckpt_ask1
        clean_econ = np.where(both_ok, mid, np.where(own_ok, touch, np.nan)) * adj_3d
        exec_econ = np.where(own_ok, touch, np.nan) * adj_3d

        at_day = np.full((n_days, n_ckpts, n_codes), n_days, dtype=np.int16)
        at_clk = np.full((n_days, n_ckpts, n_codes), int(PM_EXIT_SESS_NS), dtype=np.int64)
        at_clean_econ = np.full((n_days, n_ckpts, n_codes), np.nan, dtype=np.float64)
        at_exec_econ = np.full((n_days, n_ckpts, n_codes), np.nan, dtype=np.float64)

        cur_d = np.full(n_codes, n_days, dtype=np.int16)
        cur_clk = np.full(n_codes, int(PM_EXIT_SESS_NS), dtype=np.int64)
        cur_cl = np.full(n_codes, np.nan, dtype=np.float64)
        cur_ex = np.full(n_codes, np.nan, dtype=np.float64)

        for t in range(n_days - 1, -1, -1):
            for c_i in range(n_ckpts - 1, -1, -1):
                hit = own_ok[t, c_i] & np.isfinite(exec_econ[t, c_i]) & (exec_econ[t, c_i] > 0.0)
                cur_d = np.where(hit, t, cur_d)
                cur_clk = np.where(hit, int(ckpt_times_ns[c_i]), cur_clk)
                cur_cl = np.where(hit, clean_econ[t, c_i], cur_cl)
                cur_ex = np.where(hit, exec_econ[t, c_i], cur_ex)

                at_day[t, c_i] = cur_d
                at_clk[t, c_i] = cur_clk
                at_clean_econ[t, c_i] = cur_cl
                at_exec_econ[t, c_i] = cur_ex

        out[f"{side_tag}_at_day_idx"] = at_day
        out[f"{side_tag}_at_clock_ns"] = at_clk
        out[f"{side_tag}_at_clean_econ"] = at_clean_econ
        out[f"{side_tag}_at_exec_econ"] = at_exec_econ

    return out


def lookup_f5_settlement(
    f5_tables: Mapping[str, np.ndarray],
    *,
    side_tag: str,
    day_idx: np.ndarray,
    t_exit_ns: np.ndarray,
    code_id: np.ndarray,
    ckpt_times_ns: np.ndarray,
    cum_adj: np.ndarray,
    terminal_mark_unadj: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """R1-7 精确 F5 顺延查表：
    取 t_earliest = t_exit_ns + MINUTE_NS，令 ck = searchsorted(ckpt_times_ns, t_earliest, side='left')；
    ck < n_ckpts 时查当日 (t, ck)，ck == n_ckpts（如 14:56 平仓窗自身失败）查次日 (t+1, 0)，
    并按建仓日 t 的 cum_adj[t, code] 折算回建仓日未复权等价价格。
    """
    at_day = f5_tables[f"{side_tag}_at_day_idx"]
    at_clk = f5_tables[f"{side_tag}_at_clock_ns"]
    at_cl = f5_tables[f"{side_tag}_at_clean_econ"]
    at_ex = f5_tables[f"{side_tag}_at_exec_econ"]
    n_days, n_ckpts, _ = at_day.shape

    d_arr = np.asarray(day_idx, dtype=np.int64)
    c_arr = np.asarray(code_id, dtype=np.int64)
    t_earliest = np.asarray(t_exit_ns, dtype=np.int64) + MINUTE_NS
    ck = np.searchsorted(ckpt_times_ns, t_earliest, side="left")

    same_day = ck < n_ckpts
    q_day = np.where(same_day, d_arr, d_arr + 1)
    q_ck = np.where(same_day, ck, 0)
    in_bounds = q_day < n_days
    safe_d = np.minimum(q_day, n_days - 1)

    res_day = np.where(in_bounds, at_day[safe_d, q_ck, c_arr], n_days).astype(np.int16)
    res_clk = np.where(in_bounds, at_clk[safe_d, q_ck, c_arr], int(PM_EXIT_SESS_NS)).astype(np.int64)

    has_res = res_day < n_days
    entry_adj = np.maximum(cum_adj[d_arr, c_arr], 1e-12)
    term_px = terminal_mark_unadj[d_arr, c_arr]

    res_clean = np.where(has_res, at_cl[safe_d, q_ck, c_arr] / entry_adj, term_px).astype(np.float64)
    res_exec = np.where(has_res, at_ex[safe_d, q_ck, c_arr] / entry_adj, term_px).astype(np.float64)
    return res_day, res_clk, res_clean, res_exec


def _compute_clean_label_for_bucket_task(task: dict[str, Any]) -> tuple[str, Any]:
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    b_key = str(task["bucket_key"])
    res = compute_clean_label(
        dates=task["dates"],
        entry_bid1=task["entry_bid1"],
        entry_ask1=task["entry_ask1"],
        exit_bid1=task["exit_bid1"],
        exit_ask1=task["exit_ask1"],
        exit_bid_ok=task["exit_bid_ok"],
        exit_ask_ok=task["exit_ask_ok"],
        side=task["side"],
        slot_keys=None,
        industry_codes=task["industry_codes"],
        log_mcap=task["log_mcap"],
        adj_ratio=None,
        f5_settlement_prices=task["f5_settlement_prices"],
        f5_maturity_dates=task["f5_maturity_dates"],
        through_date=DEV_MAX_DATE,
        delisted=task["delisted"],
        terminal_mark_prices=task["terminal_mark_prices"],
    )
    return b_key, res


def build_isolated_bucket_keys(slot_ids: np.ndarray, trigger_kind: np.ndarray | None = None) -> np.ndarray:
    """R1-2：固定 16 网格行分配 'grid_00'..'grid_15'，异时刻唤醒行分配 'wake_00'..'wake_15' 彻底隔离截面残差。"""
    s_arr = np.asarray(slot_ids, dtype=np.int32)
    if trigger_kind is None:
        return np.array([f"grid_{int(s):02d}" for s in s_arr.tolist()], dtype=object)
    t_arr = np.asarray(trigger_kind, dtype=np.uint8)
    return np.array(
        [f"grid_{int(s):02d}" if int(tk) == 0 else f"wake_{int(s):02d}" for s, tk in zip(s_arr.tolist(), t_arr.tolist())],
        dtype=object,
    )


def compute_clean_label_parallel_by_slot(
    *,
    dates: np.ndarray,
    slot_ids: np.ndarray,
    trigger_kind: np.ndarray | None = None,
    entry_bid1: np.ndarray,
    entry_ask1: np.ndarray,
    exit_bid1: np.ndarray,
    exit_ask1: np.ndarray,
    exit_bid_ok: np.ndarray,
    exit_ask_ok: np.ndarray,
    side: str,
    industry_codes: np.ndarray,
    log_mcap: np.ndarray,
    f5_settlement_prices: np.ndarray,
    f5_maturity_dates: np.ndarray,
    delisted: np.ndarray,
    terminal_mark_prices: np.ndarray,
    max_workers: int = 8,
) -> dict[str, np.ndarray]:
    """按固定网格 ('grid_00'..'grid_15') 与唤醒 ('wake_00'..'wake_15') 彻底隔离分桶调用冻结 compute_clean_label。"""
    n = len(dates)
    bucket_keys = build_isolated_bucket_keys(slot_ids, trigger_kind)

    gross_bp = np.empty(n, dtype=np.float64)
    resid_bp = np.empty(n, dtype=np.float64)
    vol_20d = np.empty(n, dtype=np.float64)
    std_label = np.empty(n, dtype=np.float64)
    maturity = np.empty(n, dtype=object)
    f5_def = np.zeros(n, dtype=bool)

    unique_buckets = sorted(set(bucket_keys.tolist()))
    tasks: list[dict[str, Any]] = []
    idx_by_bucket: dict[str, np.ndarray] = {}
    for b_key in unique_buckets:
        idx = np.flatnonzero(bucket_keys == b_key)
        if not len(idx):
            continue
        idx_by_bucket[b_key] = idx
        tasks.append({
            "bucket_key": b_key,
            "dates": dates[idx],
            "entry_bid1": entry_bid1[idx],
            "entry_ask1": entry_ask1[idx],
            "exit_bid1": exit_bid1[idx],
            "exit_ask1": exit_ask1[idx],
            "exit_bid_ok": exit_bid_ok[idx],
            "exit_ask_ok": exit_ask_ok[idx],
            "side": side,
            "industry_codes": industry_codes[idx],
            "log_mcap": log_mcap[idx],
            "f5_settlement_prices": f5_settlement_prices[idx],
            "f5_maturity_dates": f5_maturity_dates[idx],
            "delisted": delisted[idx],
            "terminal_mark_prices": terminal_mark_prices[idx],
        })

    if max_workers <= 1 or len(tasks) <= 2:
        results = [_compute_clean_label_for_bucket_task(t) for t in tasks]
    elif sys.platform == "linux" and n >= 200_000:
        repo_root = Path(__file__).resolve().parents[2]
        needed_paths = [str(repo_root), str(repo_root / "scripts"), str(repo_root / "因子/algobench/src")]
        cur_pp = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
        for np_item in reversed(needed_paths):
            if np_item not in cur_pp:
                cur_pp.insert(0, np_item)
        os.environ["PYTHONPATH"] = os.pathsep.join(cur_pp)
        mp_ctx = multiprocessing.get_context("spawn")
        with ProcessPoolExecutor(max_workers=min(max_workers, len(tasks)), mp_context=mp_ctx) as pool:
            results = list(pool.map(_compute_clean_label_for_bucket_task, tasks))
    else:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(tasks))) as pool:
            results = list(pool.map(_compute_clean_label_for_bucket_task, tasks))

    for b_key, res in results:
        idx = idx_by_bucket[b_key]
        gross_bp[idx] = res.gross_clean_bp
        resid_bp[idx] = res.residual_bp
        vol_20d[idx] = res.hist20d_slot_vol_bp
        std_label[idx] = res.standardized_label
        maturity[idx] = res.maturity_dates
        f5_def[idx] = res.f5_deferred

    return {
        "bucket_keys": bucket_keys,
        "gross_clean_bp": gross_bp,
        "residual_bp": resid_bp,
        "hist20d_slot_vol_bp": vol_20d,
        "standardized_label": std_label,
        "maturity_dates": maturity,
        "f5_deferred": f5_def,
    }


class FoldCausalLabelView:
    """R1-1：按预测折 first_day 隔离跨折未成熟 F5 样本，对含跨折 F5 的边界训练日仅用已成熟子集重算 OLS 截面残差。

    - 非边界历史日与基础 compute_clean_label 逐位恒等；
    - 边界历史日 (存在 maturity == 'open' 或 maturity >= first_day) 仅在 maturity < first_day 子集上重算
      _barra_residualize_section 与 standardized_label，杜绝折内未来清算价经行业/市值斜率泄漏至已成熟样本。
    """

    def __init__(
        self,
        *,
        dates: np.ndarray,
        bucket_keys: np.ndarray,
        gross_clean_bp: np.ndarray,
        base_residual_bp: np.ndarray,
        hist20d_slot_vol_bp: np.ndarray,
        base_std_label: np.ndarray,
        maturity_dates: np.ndarray,
        industry_codes: np.ndarray,
        log_mcap: np.ndarray,
    ) -> None:
        self.dates = np.asarray(dates, dtype=object)
        self.bucket_keys = np.asarray(bucket_keys, dtype=object)
        self.gross_clean_bp = np.asarray(gross_clean_bp, dtype=np.float64)
        self.base_residual_bp = np.asarray(base_residual_bp, dtype=np.float64)
        self.hist20d_slot_vol_bp = np.asarray(hist20d_slot_vol_bp, dtype=np.float64)
        self.base_std_label = np.asarray(base_std_label, dtype=np.float64)
        self.maturity_dates = np.asarray(maturity_dates, dtype=object)
        self.industry_codes = np.asarray(industry_codes, dtype=object)
        self.log_mcap = np.asarray(log_mcap, dtype=np.float64)
        self._cache: dict[str, tuple[np.ndarray, np.ndarray]] = {}

        # 仅预索引存在非当日成熟 (maturity != date) 的历史日分桶，极大加速全期 20 折重算
        self._groups_by_day: dict[str, list[np.ndarray]] = {}
        deferred_days = set(self.dates[self.maturity_dates != self.dates].tolist())
        if deferred_days:
            for d in sorted(deferred_days):
                d_idx = np.flatnonzero(self.dates == d)
                b_vals = self.bucket_keys[d_idx]
                grps: list[np.ndarray] = []
                for bk in sorted(set(b_vals.tolist())):
                    grps.append(d_idx[b_vals == bk])
                self._groups_by_day[d] = grps

    def for_fold(self, first_day: str) -> tuple[np.ndarray, np.ndarray]:
        cached = self._cache.get(first_day)
        if cached is not None:
            return cached

        boundary_days: list[str] = []
        for d, grps in self._groups_by_day.items():
            if d >= first_day:
                continue
            for grp_idx in grps:
                m_g = self.maturity_dates[grp_idx]
                if np.any((m_g == "open") | (m_g >= first_day)):
                    boundary_days.append(d)
                    break

        if not boundary_days:
            out = (self.base_residual_bp, self.base_std_label)
            self._cache[first_day] = out
            return out

        res = self.base_residual_bp.copy()
        std = self.base_std_label.copy()
        for d in boundary_days:
            for grp_idx in self._groups_by_day[d]:
                m_g = self.maturity_dates[grp_idx]
                if not np.any((m_g == "open") | (m_g >= first_day)):
                    continue
                matured = grp_idx[(m_g != "open") & (m_g < first_day)]
                if len(matured) == 0:
                    continue
                r_new = _barra_residualize_section(
                    self.gross_clean_bp[matured],
                    self.log_mcap[matured],
                    self.industry_codes[matured],
                )
                res[matured] = r_new
                std[matured] = r_new / self.hist20d_slot_vol_bp[matured]

        out = (res, std)
        self._cache[first_day] = out
        return out


def _assert_dates_nondecreasing(dates: np.ndarray) -> None:
    if len(dates) > 1 and not np.all(dates[:-1] <= dates[1:]):
        raise ValueError("输入 dates 必须按日期单调非递减排序")


def _monthly_blocks(dates_sorted: np.ndarray) -> list[tuple[str, str, np.ndarray]]:
    """按自然月份切分扩展训练/预测折，返回 [(ym, first_day, row_indices), ...]。"""
    _assert_dates_nondecreasing(dates_sorted)
    months = np.array([str(d)[:7] for d in dates_sorted], dtype=object)
    unique_yms = sorted(set(months.tolist()))
    blocks: list[tuple[str, str, np.ndarray]] = []
    for ym in unique_yms:
        idx = np.flatnonzero(months == ym)
        first_d = str(dates_sorted[idx[0]])
        blocks.append((ym, first_d, idx))
    return blocks


def pava_nondecreasing(values: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """加权单调非递减保序回归 (Pool-Adjacent-Violators)。"""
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


def calibrate_online_pava_and_net_edge(
    dates: np.ndarray,
    maturity: np.ndarray,
    raw_pred_bp: np.ndarray,
    clean_residual_bp: np.ndarray,
    prior_half_spread_bp: np.ndarray,
    *,
    n_bins: int = 100,
    min_history_rows: int = 200,
    fold_causal_residual_fn: Callable[[str], np.ndarray] | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """R1-5：严格逐点因果在线 PAVA 保序校准（与深市 wave1_xshe.py 完全同构，并支持 R1-1 折内因果残差）：
    1) 入口硬断言 dates 单调非递减；
    2) 仅使用 < first_day 且已成熟 (maturity < first_day) 的历史折外预测拟合分位边界 edges 与保序曲线 curve；
    3) 折内逐样本独立 searchsorted 查表，绝不读取当日未来时刻分位数；
    4) 扣除严格事前已知的 FEE_BP (6.8bp) + prior_half_spread_bp，输出预期净边际 net_edge_bp。
    """
    d_arr = np.asarray(dates, dtype=object)
    _assert_dates_nondecreasing(d_arr)
    m_arr = np.asarray(maturity, dtype=object)
    raw_p = np.asarray(raw_pred_bp, dtype=np.float64)
    base_res = np.asarray(clean_residual_bp, dtype=np.float64)
    hs_bp = np.maximum(np.asarray(prior_half_spread_bp, dtype=np.float64), 0.0)

    n = len(d_arr)
    pava_alpha_bp = np.full(n, np.nan, dtype=np.float64)
    if n == 0:
        return pava_alpha_bp, np.full(0, np.nan, dtype=np.float64)

    all_blocks = _monthly_blocks(d_arr)
    for _, first_day, va in all_blocks:
        if first_day < OOF:
            continue
        s_va = raw_p[va]
        hist = np.flatnonzero(
            (d_arr < first_day)
            & (m_arr != "open")
            & (m_arr < first_day)
            & np.isfinite(raw_p)
        )
        if len(hist) < min_history_rows:
            pava_alpha_bp[va] = s_va
            continue

        fold_res = fold_causal_residual_fn(first_day) if fold_causal_residual_fn is not None else base_res
        s_h = raw_p[hist]
        y_h = np.asarray(fold_res, dtype=np.float64)[hist]
        quantiles = np.linspace(0.0, 1.0, n_bins + 1)[1:-1]
        edges = np.quantile(s_h, quantiles)
        b_h = np.searchsorted(edges, s_h, side="right")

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

        b_va = np.clip(np.searchsorted(edges, np.nan_to_num(s_va, nan=-1e9), side="right"), 0, n_bins - 1)
        pava_alpha_bp[va] = curve[b_va] + 1e-4 * np.clip(np.nan_to_num(s_va, nan=0.0), -500.0, 500.0)

    net_edge_bp = pava_alpha_bp - (FEE_BP + hs_bp)
    return pava_alpha_bp, net_edge_bp


def fit_predict_heterogeneous_expanding(
    *,
    dates: np.ndarray,
    maturity_dates: np.ndarray,
    boards_is_star: np.ndarray,
    X: np.ndarray,
    y_std: np.ndarray,
    vol_bp: np.ndarray,
    start_predict_ym: str,
    num_threads: int = 16,
    num_boost_round: int = 90,
    min_data_in_leaf: int = 150,
    seed: int = 20261222,
    fold_causal_std_fn: Callable[[str], np.ndarray] | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """按 (60 主板 vs 688 科创板) 异构分板、按月扩展滚动训练 LightGBM。

    严格执行：
    1) 入口硬断言 dates 单调非递减；
    2) 仅使用 dates < first_day 且 maturity_dates < first_day 的已成熟样本；
    3) 当提供 fold_causal_std_fn 时，对含跨折 F5 的边界训练日使用仅由已成熟子集重算的 OLS 残差标签 (R1-1)。
    """
    import lightgbm as lgb

    d_arr = np.asarray(dates, dtype=object)
    _assert_dates_nondecreasing(d_arr)
    m_arr = np.asarray(maturity_dates, dtype=object)
    n = len(d_arr)
    pred_std = np.full(n, np.nan, dtype=np.float64)
    pred_bp = np.full(n, np.nan, dtype=np.float64)
    is_star = np.asarray(boards_is_star, dtype=bool)
    blocks = _monthly_blocks(d_arr)

    params = {
        "objective": "regression",
        "metric": "l2",
        "boosting_type": "gbdt",
        "num_leaves": 31,
        "max_depth": 6,
        "min_data_in_leaf": min_data_in_leaf,
        "learning_rate": 0.05,
        "feature_fraction": 0.75,
        "bagging_fraction": 0.80,
        "bagging_freq": 1,
        "lambda_l2": 15.0,
        "max_bin": 63,
        "bin_construct_sample_cnt": 200000,
        "force_col_wise": True,
        "verbose": -1,
        "num_threads": num_threads,
        "seed": seed,
        "deterministic": True,
    }

    not_open = m_arr != "open"

    for b_idx, (_, first_day, val_idx) in enumerate(blocks):
        if b_idx == 0 or first_day[:7] < start_predict_ym:
            continue
        matured_base = (d_arr < first_day) & not_open & (m_arr < first_day)
        y_fold = fold_causal_std_fn(first_day) if fold_causal_std_fn is not None else y_std

        for star_flag in (False, True):
            b_mask = is_star if star_flag else (~is_star)
            tr_idx = np.flatnonzero(matured_base & b_mask)
            va_sub = val_idx[b_mask[val_idx]]
            if not len(va_sub):
                continue
            if len(tr_idx) < 50:
                pred_std[va_sub] = 0.0
                pred_bp[va_sub] = 0.0
                continue
            p_cur = dict(params, min_data_in_leaf=min(min_data_in_leaf, max(10, len(tr_idx) // 10)))
            dtrain = lgb.Dataset(
                X[tr_idx],
                label=np.asarray(y_fold[tr_idx], dtype=np.float64),
                params=p_cur,
                free_raw_data=True,
            )
            bst = lgb.train(p_cur, dtrain, num_boost_round=num_boost_round)
            yh = bst.predict(X[va_sub], num_threads=num_threads).astype(np.float64)
            pred_std[va_sub] = yh
            pred_bp[va_sub] = yh * np.asarray(vol_bp[va_sub], dtype=np.float64)

    return pred_std, pred_bp


def calibrate_board_wise_online_pava(
    *,
    dates: np.ndarray,
    boards_is_star: np.ndarray,
    maturity_dates: np.ndarray,
    raw_pred_bp: np.ndarray,
    clean_residual_bp: np.ndarray,
    spread_bp: np.ndarray,
    fold_causal_residual_fn: Callable[[str], np.ndarray] | None = None,
    n_bins: int = 100,
    min_history_rows: int = 200,
) -> tuple[np.ndarray, np.ndarray]:
    """按 60 主板 vs 688 科创板独立执行逐点因果在线 PAVA 校准并返回 (pava_alpha_bp, net_edge_bp)。"""
    d_arr = np.asarray(dates, dtype=object)
    _assert_dates_nondecreasing(d_arr)
    is_star = np.asarray(boards_is_star, dtype=bool)
    n = len(d_arr)
    alpha_out = np.full(n, np.nan, dtype=np.float64)
    edge_out = np.full(n, np.nan, dtype=np.float64)
    prior_half_sp = 0.5 * np.maximum(np.asarray(spread_bp, dtype=np.float64), 0.0)

    for star_flag in (False, True):
        b_rows = np.flatnonzero(is_star == star_flag)
        if not len(b_rows):
            continue
        sub_fn = (
            (lambda fd, br=b_rows: fold_causal_residual_fn(fd)[br])
            if fold_causal_residual_fn is not None
            else None
        )
        a_b, e_b = calibrate_online_pava_and_net_edge(
            d_arr[b_rows],
            maturity_dates[b_rows],
            raw_pred_bp[b_rows],
            clean_residual_bp[b_rows],
            prior_half_sp[b_rows],
            n_bins=n_bins,
            min_history_rows=min_history_rows,
            fold_causal_residual_fn=sub_fn,
        )
        alpha_out[b_rows] = a_b
        edge_out[b_rows] = e_b
    return alpha_out, edge_out


def select_causal_signal_events_pava(
    *,
    oof_mask: np.ndarray,
    dates: np.ndarray,
    codes: np.ndarray,
    boards_is_star: np.ndarray,
    decision_at_ns: np.ndarray,
    actual_max_feat_avail_ns: np.ndarray,
    pre_bid1: np.ndarray,
    pre_ask1: np.ndarray,
    spread_bp: np.ndarray,
    prior20_3m_med_rmb: np.ndarray,
    entry_1m_vwap: np.ndarray,
    entry_1m_vol: np.ndarray,
    state_flags: np.ndarray,
    exit_decision_at_ns: np.ndarray,
    exit_bid1: np.ndarray,
    exit_ask1: np.ndarray,
    exit_vwap_1m: np.ndarray,
    exit_vol_1m: np.ndarray,
    exit_buy_locked: np.ndarray,
    exit_sell_locked: np.ndarray,
    f5_buy_day_idx: np.ndarray,
    f5_buy_clk_ns: np.ndarray,
    f5_buy_exec_px: np.ndarray,
    f5_sell_day_idx: np.ndarray,
    f5_sell_clk_ns: np.ndarray,
    f5_sell_exec_px: np.ndarray,
    delisted: np.ndarray,
    terminal_mark_unadj: np.ndarray,
    net_edge_buy_bp: np.ndarray,
    net_edge_sell_bp: np.ndarray,
    all_days_list: Sequence[str],
    gate_config: Mapping[str, Any] = SYMMETRIC_PAVA_GATE_CONFIG,
) -> list[SignalEvent]:
    """R1-5 对称逐点因果触发：Arm 1A 与 Arm 1B 100% 共享完全一致的 net_edge_bp > 0.0 与价差门控规则。"""
    if not bool(gate_config.get("require_positive_edge", True)):
        raise ValueError("严禁设置 require_positive_edge=False 人为压低基线")
    min_edge = float(gate_config.get("min_net_edge_bp", 0.0))
    if min_edge < 0.0:
        raise ValueError("min_net_edge_bp 不得为负")

    is_star = np.asarray(boards_is_star, dtype=bool)
    max_sp_60 = float(gate_config.get("max_spread_bp_board_60", 35.0))
    max_sp_688 = float(gate_config.get("max_spread_bp_board_688", 55.0))
    spread_ok = np.where(is_star, spread_bp <= max_sp_688, spread_bp <= max_sp_60)

    eb = np.asarray(net_edge_buy_bp, dtype=np.float64)
    es = np.asarray(net_edge_sell_bp, dtype=np.float64)
    eb_cmp = np.where(np.isfinite(eb), eb, -1e12)
    es_cmp = np.where(np.isfinite(es), es, -1e12)
    buy_wins = eb_cmp >= es_cmp

    trig_buy = np.flatnonzero(oof_mask & spread_ok & buy_wins & np.isfinite(eb) & (eb > min_edge))
    trig_sell = np.flatnonzero(oof_mask & spread_ok & (~buy_wins) & np.isfinite(es) & (es > min_edge))

    n_all_days = len(all_days_list)
    events: list[SignalEvent] = []

    for side_str, want_buy, row_ids, edge_arr in (
        ("buy", True, trig_buy, eb),
        ("sell", False, trig_sell, es),
    ):
        for r_i in row_ids.tolist():
            t_dec = int(decision_at_ns[r_i])
            t_feat = int(actual_max_feat_avail_ns[r_i])
            t_ex_dec = int(exit_decision_at_ns[r_i])
            fl = int(state_flags[r_i])
            in_locked = bool(fl & (FLAG_ENTRY_1M_BUY_LOCKED if want_buy else FLAG_ENTRY_1M_SELL_LOCKED))
            out_locked = bool(exit_sell_locked[r_i] if want_buy else exit_buy_locked[r_i])
            board_str = "688" if is_star[r_i] else "60"

            f5_d_idx = int(f5_buy_day_idx[r_i] if want_buy else f5_sell_day_idx[r_i])
            f5_clk = int(f5_buy_clk_ns[r_i] if want_buy else f5_sell_clk_ns[r_i])
            f5_px = float(f5_buy_exec_px[r_i] if want_buy else f5_sell_exec_px[r_i])
            f5_date_str = all_days_list[f5_d_idx] if f5_d_idx < n_all_days else "open"

            events.append(
                SignalEvent(
                    date=str(dates[r_i]),
                    code=str(codes[r_i]),
                    side=side_str,
                    score=float(edge_arr[r_i]),
                    max_feature_available_at_ns=t_feat,
                    decision_at_ns=t_dec,
                    exec_window_start_ns=t_dec + 1,
                    exec_window_end_ns=t_dec + MINUTE_NS,
                    exit_decision_at_ns=t_ex_dec,
                    pre_bid1=float(pre_bid1[r_i]),
                    pre_ask1=float(pre_ask1[r_i]),
                    prior_20d_3m_turnover_median_rmb=float(prior20_3m_med_rmb[r_i]),
                    pre_halted=False,
                    board=board_str,
                    entry_1m_vwap=float(entry_1m_vwap[r_i]),
                    entry_1m_volume=float(entry_1m_vol[r_i]),
                    entry_1m_locked=in_locked,
                    exit_1m_vwap=float(exit_vwap_1m[r_i]),
                    exit_1m_volume=float(exit_vol_1m[r_i]),
                    exit_1m_locked=out_locked,
                    exit_bid1=float(exit_bid1[r_i]),
                    exit_ask1=float(exit_ask1[r_i]),
                    exit_halted=False,
                    adj_ratio=1.0,
                    f5_exit_price=f5_px if math.isfinite(f5_px) and f5_px > 0 else None,
                    f5_exit_date=f5_date_str,
                    f5_exit_clock_ns=f5_clk,
                    delisted=bool(delisted[r_i]),
                    terminal_mark_price=float(terminal_mark_unadj[r_i])
                    if math.isfinite(terminal_mark_unadj[r_i]) and terminal_mark_unadj[r_i] > 0
                    else float(0.5 * (pre_bid1[r_i] + pre_ask1[r_i])),
                )
            )
    return events


def build_paired_attribution_breakdown(
    *,
    events_1a: Sequence[SignalEvent],
    events_1b: Sequence[SignalEvent],
    oof_dates: Sequence[str],
    book_depth: BookDepthTable,
    position_mode: str,
    initial_inventories: Mapping[tuple[str, str], T1StockInventory],
) -> tuple[DualAnchorReport, DualAnchorReport, dict[str, Any]]:
    """通过冻结 eval_kernel 计算整体、分板(60 vs 688)、分侧(buy vs sell)、四象限及最差 3 月的配对 HAC 归因表。"""
    rep_1a = evaluate_dual_anchor(
        events_1a,
        oof_dates=oof_dates,
        book_depth=book_depth,
        position_mode=position_mode,
        initial_inventories=initial_inventories,
    )
    rep_1b = evaluate_dual_anchor(
        events_1b,
        oof_dates=oof_dates,
        book_depth=book_depth,
        position_mode=position_mode,
        initial_inventories=initial_inventories,
    )
    overall_delta = compare_dual_anchor_reports(rep_1a, rep_1b)

    by_board_delta: dict[str, Any] = {}
    for b in ("60", "688"):
        r_a = evaluate_dual_anchor(
            [e for e in events_1a if e.board == b],
            oof_dates=oof_dates,
            book_depth=book_depth,
            position_mode=position_mode,
            initial_inventories=initial_inventories,
        )
        r_b = evaluate_dual_anchor(
            [e for e in events_1b if e.board == b],
            oof_dates=oof_dates,
            book_depth=book_depth,
            position_mode=position_mode,
            initial_inventories=initial_inventories,
        )
        by_board_delta[b] = {
            "arm1a": {
                "neutral_vwap": r_a.neutral_vwap.to_dict(),
                "pessimistic_touch": r_a.pessimistic_touch.to_dict(),
            },
            "arm1b": {
                "neutral_vwap": r_b.neutral_vwap.to_dict(),
                "pessimistic_touch": r_b.pessimistic_touch.to_dict(),
            },
            "paired_delta_hac": compare_dual_anchor_reports(r_a, r_b),
        }

    by_side_delta: dict[str, Any] = {}
    for s in ("buy", "sell"):
        r_a = evaluate_dual_anchor(
            [e for e in events_1a if e.side == s],
            oof_dates=oof_dates,
            book_depth=book_depth,
            position_mode=position_mode,
            initial_inventories=initial_inventories,
        )
        r_b = evaluate_dual_anchor(
            [e for e in events_1b if e.side == s],
            oof_dates=oof_dates,
            book_depth=book_depth,
            position_mode=position_mode,
            initial_inventories=initial_inventories,
        )
        by_side_delta[s] = {
            "arm1a": {
                "neutral_vwap": r_a.neutral_vwap.to_dict(),
                "pessimistic_touch": r_a.pessimistic_touch.to_dict(),
            },
            "arm1b": {
                "neutral_vwap": r_b.neutral_vwap.to_dict(),
                "pessimistic_touch": r_b.pessimistic_touch.to_dict(),
            },
            "paired_delta_hac": compare_dual_anchor_reports(r_a, r_b),
        }

    by_board_side_delta: dict[str, Any] = {}
    for b in ("60", "688"):
        for s in ("buy", "sell"):
            r_a = evaluate_dual_anchor(
                [e for e in events_1a if e.board == b and e.side == s],
                oof_dates=oof_dates,
                book_depth=book_depth,
                position_mode=position_mode,
                initial_inventories=initial_inventories,
            )
            r_b = evaluate_dual_anchor(
                [e for e in events_1b if e.board == b and e.side == s],
                oof_dates=oof_dates,
                book_depth=book_depth,
                position_mode=position_mode,
                initial_inventories=initial_inventories,
            )
            by_board_side_delta[f"board_{b}_{s}"] = {
                "arm1a_neutral_net_bp": float(r_a.neutral_vwap.daily_hac["mean_bp"]),
                "arm1b_neutral_net_bp": float(r_b.neutral_vwap.daily_hac["mean_bp"]),
                "arm1a_pessimistic_net_bp": float(r_a.pessimistic_touch.daily_hac["mean_bp"]),
                "arm1b_pessimistic_net_bp": float(r_b.pessimistic_touch.daily_hac["mean_bp"]),
                "arm1a_filled_trades": int(r_a.neutral_vwap.filled_trades),
                "arm1b_filled_trades": int(r_b.neutral_vwap.filled_trades),
                "paired_delta_hac": compare_dual_anchor_reports(r_a, r_b),
            }

    m_arr = np.array([str(d)[:7] for d in oof_dates], dtype=object)
    if position_mode == "stage2_unit":
        n_a = np.asarray(rep_1a.neutral_vwap.daily_net_bp, dtype=np.float64)
        n_b = np.asarray(rep_1b.neutral_vwap.daily_net_bp, dtype=np.float64)
        p_a = np.asarray(rep_1a.pessimistic_touch.daily_net_bp, dtype=np.float64)
        p_b = np.asarray(rep_1b.pessimistic_touch.daily_net_bp, dtype=np.float64)
    else:
        assert rep_1a.neutral_vwap.account_daily_pnl_bp is not None
        assert rep_1b.neutral_vwap.account_daily_pnl_bp is not None
        assert rep_1a.pessimistic_touch.account_daily_pnl_bp is not None
        assert rep_1b.pessimistic_touch.account_daily_pnl_bp is not None
        n_a = np.asarray(rep_1a.neutral_vwap.account_daily_pnl_bp, dtype=np.float64)
        n_b = np.asarray(rep_1b.neutral_vwap.account_daily_pnl_bp, dtype=np.float64)
        p_a = np.asarray(rep_1a.pessimistic_touch.account_daily_pnl_bp, dtype=np.float64)
        p_b = np.asarray(rep_1b.pessimistic_touch.account_daily_pnl_bp, dtype=np.float64)

    baseline_worst_3m_paired: dict[str, Any] = {}
    for ym in rep_1a.neutral_vwap.worst_3_months:
        m_mask = m_arr == ym
        baseline_worst_3m_paired[ym] = {
            "n_days": int(m_mask.sum()),
            "arm1a_neutral_mean_bp": float(n_a[m_mask].mean()),
            "arm1b_neutral_mean_bp": float(n_b[m_mask].mean()),
            "delta_neutral_mean_bp": float((n_b[m_mask] - n_a[m_mask]).mean()),
            "arm1a_pessimistic_mean_bp": float(p_a[m_mask].mean()),
            "arm1b_pessimistic_mean_bp": float(p_b[m_mask].mean()),
            "delta_pessimistic_mean_bp": float((p_b[m_mask] - p_a[m_mask]).mean()),
        }

    attribution = {
        "position_mode": position_mode,
        "oof_days": len(oof_dates),
        "overall_paired_delta": overall_delta,
        "by_board_60_vs_688": by_board_delta,
        "by_side_buy_vs_sell": by_side_delta,
        "by_board_x_side": by_board_side_delta,
        "worst_3_months": {
            "arm1a_neutral_worst_3_months": rep_1a.neutral_vwap.worst_3_months,
            "arm1b_neutral_worst_3_months": rep_1b.neutral_vwap.worst_3_months,
            "arm1a_pessimistic_worst_3_months": rep_1a.pessimistic_touch.worst_3_months,
            "arm1b_pessimistic_worst_3_months": rep_1b.pessimistic_touch.worst_3_months,
            "paired_on_arm1a_worst_3_months": baseline_worst_3m_paired,
        },
    }
    assert_zero_security_codes(attribution)
    return rep_1a, rep_1b, attribution


def run_xshg_wave1_empirical_evaluation(
    *,
    spec_path: Path,
    book_json_path: Path,
    sealed_dir: Path,
    out_dir: Path,
    num_threads: int = 16,
) -> dict[str, Any]:
    """在 wenjie 执行完整波次 1 沪市 XSHG 425 日准备 + N=308 OOF 日 Arm 1A vs Arm 1B 对称 PAVA 双锚点实证。"""
    t0_all = time.monotonic()
    spec, book_depth, book_sha = verify_frozen_contracts(spec_path, book_json_path)

    # 预冻结主台账身份硬校验 (R1-9)
    primary_horizon, primary_position_mode = validate_primary_ledger_contract(spec_path, spec)

    store = PayloadNativeS3("wenjie")
    byte_reader = make_wenjie_s3_byte_reader(store)

    # 1. 一次性物理截断物化跨期期货与基准整表 (<= 2025-09-30, database_queries == 0)
    catalog_manifest_doc = materialize_wenjie_sealed_inputs(sealed_dir, byte_reader=byte_reader)
    sealed_cat = DevSealedCatalog(
        max_date=DEV_MAX_DATE,
        manifest_path=Path(sealed_dir) / "catalog_manifest.json",
        byte_reader=byte_reader,
    )

    # 2. 读取已封存的沪市全天无损快照面板 S3 L1 分区 (425 日, database_queries == 0)
    from storage_lifecycle_cli import LEDGER, validate_ledger
    ledger_raw = store.get(PANEL_S3_PREFIX + LEDGER)
    if ledger_raw is None:
        raise RuntimeError(f"快照面板分区尚未封存 _ledger.json: {PANEL_S3_PREFIX}")
    validate_ledger(json.loads(ledger_raw), "wenjie", PANEL_S3_PREFIX)

    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import load_calendar
    days = calendar_check(load_calendar(store._ctrl))
    oof_dates = tuple(d for d in days if d >= OOF)
    if len(days) != 425 or len(oof_dates) != 308:
        raise RuntimeError(f"开发日历或 OOF 天数异常: dev={len(days)}, oof={len(oof_dates)}")

    def _read_day_xshg(d: str) -> tuple[str, pd.DataFrame]:
        blob = store.get(f"{PANEL_S3_PREFIX}{d}.parquet")
        if blob is None:
            raise FileNotFoundError(f"缺少快照面板分片: {d}")
        tbl = read_panel_parquet_bytes(sealed_cat, blob, day=d)
        df = tbl.to_pandas()
        df = df.loc[df["market_board"].isin([0, 1])].reset_index(drop=True)
        df["code"] = df["code"].astype(str)
        return d, df

    xshg_by_day: dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        for d, df_d in pool.map(_read_day_xshg, days):
            xshg_by_day[d] = df_d

    all_xshg_codes = sorted({c for df_d in xshg_by_day.values() for c in df_d["code"].tolist()})
    n_days, n_codes = len(days), len(all_xshg_codes)
    code_to_j = {c: j for j, c in enumerate(all_xshg_codes)}

    # 3. 加载 L1 参考、T-1 申万行业、已截断股指期货分钟线与沪市 340 早盘因子
    l1_ref = load_xshg_l1_reference_matrices(sealed_cat, byte_reader, days, all_xshg_codes)
    ind_by_day, ind_names = load_t1_industry_by_day(
        sealed_cat, byte_reader, days, l1_ref["prev_trading_day"]
    )
    fut_by_day = load_futures_1m_by_day(sealed_cat, days)
    sse340_by_day, sse340_cols = load_sse340_dev_factor_cube(
        sealed_cat, byte_reader, days, all_xshg_codes
    )

    # 4. 运行 3 代表日 eval_kernel.assert_causal_invariance 未来截断与 1-tick 投毒负控自检
    probe_frames = {d: xshg_by_day[d] for d in PROBES}
    causal_proof = run_3day_causal_invariance_proof(
        panel_by_probe_day=probe_frames,
        futures_by_day=fut_by_day,
        industry_by_day=ind_by_day,
        sse340_by_day=sse340_by_day,
        code_to_j=code_to_j,
    )

    # 5. 构建 425 日事前 20 日同 3 分钟时段中位成交额 & 18 截点跨日 F5 顺延清算表 (R1-7 含当前检查点)
    ckpt_times_ns = np.array(
        sorted([*DECISION_CUTOFFS_NS, AM_EXIT_SESS_NS, PM_EXIT_SESS_NS]),
        dtype=np.int64,
    )
    if len(ckpt_times_ns) != 18:
        raise AssertionError("日内 F5 检查点数量应为 18")
    cut_to_ckpt = {int(t): idx for idx, t in enumerate(ckpt_times_ns.tolist())}
    idx_1129 = cut_to_ckpt[int(AM_EXIT_SESS_NS)]
    idx_1456 = cut_to_ckpt[int(PM_EXIT_SESS_NS)]

    grid_turn3m = np.full((n_days, n_codes, 16), np.nan, dtype=np.float32)
    ckpt_bid1 = np.zeros((n_days, 18, n_codes), dtype=np.float32)
    ckpt_ask1 = np.zeros((n_days, 18, n_codes), dtype=np.float32)
    ckpt_halted = np.ones((n_days, n_codes), dtype=bool)

    for t_d, d in enumerate(days):
        df_d = xshg_by_day[d]
        c_idx = np.array([code_to_j[c] for c in df_d["code"].tolist()], dtype=np.int32)
        g_mask = df_d["trigger_kind"].to_numpy(np.uint8) == 0
        g_c = c_idx[g_mask]
        g_slot = df_d["slot_id"].to_numpy(np.uint8)[g_mask].astype(np.int32)
        g_t3m = df_d["turnover_3m_rmb"].to_numpy(np.float32)[g_mask]
        g_b1 = df_d["pre_bid1"].to_numpy(np.float32)[g_mask]
        g_a1 = df_d["pre_ask1"].to_numpy(np.float32)[g_mask]
        g_fl = df_d["state_flags"].to_numpy(np.uint8)[g_mask]

        grid_turn3m[t_d, g_c, g_slot] = g_t3m
        for s_k in range(16):
            sm = g_slot == s_k
            if not np.any(sm):
                continue
            ck_i = cut_to_ckpt[int(DECISION_CUTOFFS_NS[s_k])]
            ckpt_bid1[t_d, ck_i, g_c[sm]] = g_b1[sm]
            ckpt_ask1[t_d, ck_i, g_c[sm]] = g_a1[sm]
            if s_k == 0:
                ckpt_halted[t_d, g_c[sm]] = (g_fl[sm] & FLAG_L1_HALTED) != 0
                ckpt_bid1[t_d, idx_1129, g_c[sm]] = df_d["exit_session_bid1"].to_numpy(np.float32)[g_mask][sm]
                ckpt_ask1[t_d, idx_1129, g_c[sm]] = df_d["exit_session_ask1"].to_numpy(np.float32)[g_mask][sm]
                ckpt_bid1[t_d, idx_1456, g_c[sm]] = df_d["close_1456_bid1"].to_numpy(np.float32)[g_mask][sm]
                ckpt_ask1[t_d, idx_1456, g_c[sm]] = df_d["close_1456_ask1"].to_numpy(np.float32)[g_mask][sm]

    prior20_med = np.zeros((n_days, n_codes, 16), dtype=np.float32)
    for t_d in range(1, n_days):
        win = grid_turn3m[max(0, t_d - 20):t_d]
        with np.errstate(all="ignore"):
            med = np.nanmedian(win, axis=0)
        prior20_med[t_d] = np.nan_to_num(med, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)

    f5_tables = build_f5_forward_checkpoint_tables(
        days,
        ckpt_times_ns,
        ckpt_bid1,
        ckpt_ask1,
        ckpt_halted,
        l1_ref["cum_adj"],
        l1_ref["terminal_mark_unadj"],
    )

    # 6. 组装全部事前合法候选池 (~l1_halted & ~is_st & book_valid) 并精确记录多源最大可用时戳 (R1-4)
    eligible_parts: list[dict[str, np.ndarray]] = []
    for t_d, d in enumerate(days):
        df_d = xshg_by_day[d]
        fl = df_d["state_flags"].to_numpy(np.uint8)
        el = ((fl & FLAG_BOOK_VALID) != 0) & ((fl & FLAG_L1_HALTED) == 0) & ((fl & FLAG_IS_ST) == 0)
        b1 = df_d["pre_bid1"].to_numpy(np.float32)
        a1 = df_d["pre_ask1"].to_numpy(np.float32)
        el = el & np.isfinite(b1) & np.isfinite(a1) & (b1 > 0.0) & (a1 >= b1)
        if not np.any(el):
            continue

        sub = df_d.loc[el].reset_index(drop=True)
        n_s = len(sub)
        codes_s = [sys.intern(c) for c in sub["code"].tolist()]
        c_ids = np.array([code_to_j[c] for c in codes_s], dtype=np.int32)
        slots_s = sub["slot_id"].to_numpy(np.uint8).astype(np.int32)
        trig_s = sub["trigger_kind"].to_numpy(np.uint8)
        dec_ns = sub["decision_at_ns"].to_numpy(np.int64)
        snap_avail_ns = sub["max_feature_available_at_ns"].to_numpy(np.int64)
        is_star = (sub["market_board"].to_numpy(np.uint8) == 1).astype(np.float32)

        ind_map = ind_by_day[d]
        ind_ids = np.array([ind_map.get(c, -1) for c in codes_s], dtype=np.int32)
        ind_strs = np.array([ind_names[i] if i >= 0 else "MISSING" for i in ind_ids.tolist()], dtype=object)

        ret1m = sub["ret_1m_bp"].to_numpy(np.float64)
        peer_ret, peer_max_avail_ns = compute_causal_sector_peer_ret_1m(
            snap_avail_ns, dec_ns, c_ids, ind_ids, ret1m, is_grid=(trig_s == 0), return_max_avail=True
        )

        f_d = fut_by_day[d]
        fut_lead, fut_used_avail_ns = compute_causal_futures_lead_1m(
            dec_ns, is_star, ret1m, f_d["avail_ns"], f_d["IF"], f_d["IH"], f_d["IM"], return_used_avail=True
        )

        sse_avail_1b = np.where(dec_ns >= SSE340_ARM1B_AVAILABLE_AT_NS, SSE340_ARM1B_AVAILABLE_AT_NS, 0).astype(np.int64)
        actual_max_avail_1b = np.maximum.reduce([snap_avail_ns, peer_max_avail_ns, fut_used_avail_ns, sse_avail_1b])
        if np.any(actual_max_avail_1b > dec_ns):
            raise RuntimeError(f"{d} 检测到多源最大可用时戳晚于决策时点")

        p20_med = prior20_med[t_d, c_ids, slots_s]
        t3m = np.nan_to_num(sub["turnover_3m_rmb"].to_numpy(np.float32), nan=0.0)
        turn_ratio = np.log1p(np.maximum(t3m, 0.0) / (p20_med + 10_000.0)).astype(np.float32)

        part_dict: dict[str, np.ndarray] = {
            "day_idx": np.full(n_s, t_d, dtype=np.int16),
            "date": np.full(n_s, d, dtype=object),
            "code": np.asarray(codes_s, dtype=object),
            "code_id": c_ids,
            "slot_id": slots_s,
            "trigger_kind": trig_s,
            "is_star": is_star,
            "decision_at_ns": dec_ns,
            "snap_avail_ns": snap_avail_ns,
            "actual_max_avail_1b_ns": actual_max_avail_1b,
            "state_flags": sub["state_flags"].to_numpy(np.uint8),
            "exit_lock_flags": sub["exit_lock_flags"].to_numpy(np.uint16),
            "pre_bid1": sub["pre_bid1"].to_numpy(np.float32),
            "pre_ask1": sub["pre_ask1"].to_numpy(np.float32),
            "prior20_3m_med_rmb": p20_med,
            "industry_str": ind_strs,
            "log_mcap": l1_ref["t1_log_mcap"][t_d, c_ids].astype(np.float32),
            "delisted": l1_ref["delisted"][t_d, c_ids],
            "terminal_mark_unadj": l1_ref["terminal_mark_unadj"][t_d, c_ids].astype(np.float32),
            "entry_1m_vwap": sub["entry_1m_vwap"].to_numpy(np.float32),
            "entry_1m_volume": sub["entry_1m_volume"].to_numpy(np.float32),
            "snap_turnover_ratio_prior20d_slot": turn_ratio,
            "fut_if_ih_im_lead_1m": fut_lead.astype(np.float32),
            "sector_peer_ret_1m": peer_ret.astype(np.float32),
            "board_is_star688": is_star,
        }
        for fc in WAVE1_XSHG_21_FEATURES[:14] + ("dist_to_limit_up_bp", "dist_to_limit_down_bp"):
            arr_fc = sub[fc].to_numpy(np.float32)
            if fc in ("dist_to_limit_up_bp", "dist_to_limit_down_bp"):
                arr_fc = np.where(np.isfinite(arr_fc), arr_fc, np.float32(NO_LIMIT_DIST_BP))
            part_dict[fc] = arr_fc

        for h_name in HORIZON_NAMES:
            part_dict[f"exit_{h_name}_bid1"] = sub[f"exit_{h_name}_bid1"].to_numpy(np.float32)
            part_dict[f"exit_{h_name}_ask1"] = sub[f"exit_{h_name}_ask1"].to_numpy(np.float32)
            part_dict[f"exit_{h_name}_vwap_1m"] = sub[f"exit_{h_name}_vwap_1m"].to_numpy(np.float32)
            part_dict[f"exit_{h_name}_vol_1m"] = sub[f"exit_{h_name}_vol_1m"].to_numpy(np.float32)

        eligible_parts.append(part_dict)

    xshg_by_day.clear()

    P: dict[str, np.ndarray] = {
        k: np.concatenate([p[k] for p in eligible_parts], axis=0)
        for k in eligible_parts[0]
    }
    eligible_parts.clear()

    _assert_dates_nondecreasing(P["date"])
    n_total = len(P["day_idx"])
    oof_mask = P["date"] >= OOF

    # 定位 09:35 单截点干净基线子集 (Arm 1A: trigger_kind == 0 & slot_id == 1)
    mask_0935 = (P["trigger_kind"] == 0) & (P["slot_id"] == 1)
    idx_0935 = np.flatnonzero(mask_0935)
    actual_max_avail_1a = np.maximum(P["snap_avail_ns"][idx_0935], SSE340_ARM1A_AVAILABLE_AT_NS)
    if np.any(actual_max_avail_1a > P["decision_at_ns"][idx_0935]):
        raise RuntimeError("Arm 1A 特征可用时戳晚于 09:35:00 决策时点")

    X_1a = np.full((len(idx_0935), len(sse340_cols) + len(ARM1A_SNAP_EXTRA_FEATURES)), np.nan, dtype=np.float32)
    sse_lookup_by_day = {
        t_d: (dict(zip(sse340_by_day[d][0].tolist(), range(len(sse340_by_day[d][0])))), sse340_by_day[d][1])
        for t_d, d in enumerate(days)
    }
    d_0935 = P["day_idx"][idx_0935]
    c_0935 = P["code_id"][idx_0935]
    for pos_r in range(len(idx_0935)):
        cmap, smat = sse_lookup_by_day[int(d_0935[pos_r])]
        r_hit = cmap.get(int(c_0935[pos_r]))
        if r_hit is not None:
            X_1a[pos_r, :len(sse340_cols)] = smat[r_hit]
    for j_ex, col_ex in enumerate(ARM1A_SNAP_EXTRA_FEATURES):
        X_1a[:, len(sse340_cols) + j_ex] = P[col_ex][idx_0935]
    sse340_by_day.clear()
    sse_lookup_by_day.clear()

    # OOF 日 T+1 初始底仓表
    initial_inventories: dict[tuple[str, str], T1StockInventory] = {}
    for d in oof_dates:
        t_d = days.index(d)
        t1_c = l1_ref["t1_close"][t_d]
        for j_c, code_str in enumerate(all_xshg_codes):
            px_prev = float(t1_c[j_c])
            if math.isfinite(px_prev) and px_prev > 0.0:
                sh = max(200, (int(150_000.0 / px_prev) // 100) * 100)
            else:
                sh = 10_000
            initial_inventories[(d, code_str)] = T1StockInventory(
                sellable_shares=sh,
                buy_quota_rmb=100_000.0,
            )

    X_1b = np.column_stack([
        P[fc] if fc != "morning_sse340_prior_score_decayed" else np.zeros(n_total, dtype=np.float32)
        for fc in WAVE1_XSHG_21_FEATURES
    ]).astype(np.float32, copy=True)

    arm1a_reports_out: dict[str, Any] = {}
    arm1b_reports_out: dict[str, Any] = {}
    paired_attrib_out: dict[str, Any] = {}

    d_idx_arr = P["day_idx"]
    c_id_arr = P["code_id"]
    is_star_all = P["is_star"] > 0.5
    is_star_0935 = is_star_all[idx_0935]

    # 7. 遍历 4 个持有期 δ ∈ {15m, 30m, 60m, session(11:29/14:56)}
    for h_i, h_name in enumerate(HORIZON_NAMES):
        t_exit_ns = exit_decision_ns(P["decision_at_ns"], h_i)

        ex_b1 = P[f"exit_{h_name}_bid1"]
        ex_a1 = P[f"exit_{h_name}_ask1"]
        ex_vwap = P[f"exit_{h_name}_vwap_1m"]
        ex_vol = P[f"exit_{h_name}_vol_1m"]
        ex_b_ok = np.isfinite(ex_b1) & (ex_b1 > 0.0)
        ex_a_ok = np.isfinite(ex_a1) & (ex_a1 > 0.0)
        ex_buy_lock = (P["exit_lock_flags"] & (1 << (2 * h_i))) != 0
        ex_sell_lock = (P["exit_lock_flags"] & (1 << (2 * h_i + 1))) != 0

        # R1-7: 精确 F5 顺延查表 (t_earliest = t_exit_ns + 1m, 命中当日 14:56 等合法开板点)
        f5_b_d, f5_b_clk, f5_b_clean, f5_b_exec = lookup_f5_settlement(
            f5_tables,
            side_tag="buy",
            day_idx=d_idx_arr,
            t_exit_ns=t_exit_ns,
            code_id=c_id_arr,
            ckpt_times_ns=ckpt_times_ns,
            cum_adj=l1_ref["cum_adj"],
            terminal_mark_unadj=l1_ref["terminal_mark_unadj"],
        )
        f5_b_mat = np.array([days[int(di)] if int(di) < n_days else "open" for di in f5_b_d.tolist()], dtype=object)

        f5_s_d, f5_s_clk, f5_s_clean, f5_s_exec = lookup_f5_settlement(
            f5_tables,
            side_tag="sell",
            day_idx=d_idx_arr,
            t_exit_ns=t_exit_ns,
            code_id=c_id_arr,
            ckpt_times_ns=ckpt_times_ns,
            cum_adj=l1_ref["cum_adj"],
            terminal_mark_unadj=l1_ref["terminal_mark_unadj"],
        )
        f5_s_mat = np.array([days[int(di)] if int(di) < n_days else "open" for di in f5_s_d.tolist()], dtype=object)

        # R1-2: 固定 16 网格 ("grid_00".."grid_15") 与唤醒 ("wake_00".."wake_15") 彻底分桶隔离
        lbl_buy = compute_clean_label_parallel_by_slot(
            dates=P["date"],
            slot_ids=P["slot_id"],
            trigger_kind=P["trigger_kind"],
            entry_bid1=P["pre_bid1"],
            entry_ask1=P["pre_ask1"],
            exit_bid1=ex_b1,
            exit_ask1=ex_a1,
            exit_bid_ok=ex_b_ok,
            exit_ask_ok=ex_a_ok,
            side="buy",
            industry_codes=P["industry_str"],
            log_mcap=P["log_mcap"],
            f5_settlement_prices=f5_b_clean,
            f5_maturity_dates=f5_b_mat,
            delisted=P["delisted"],
            terminal_mark_prices=P["terminal_mark_unadj"],
            max_workers=12,
        )
        lbl_sell = compute_clean_label_parallel_by_slot(
            dates=P["date"],
            slot_ids=P["slot_id"],
            trigger_kind=P["trigger_kind"],
            entry_bid1=P["pre_bid1"],
            entry_ask1=P["pre_ask1"],
            exit_bid1=ex_b1,
            exit_ask1=ex_a1,
            exit_bid_ok=ex_b_ok,
            exit_ask_ok=ex_a_ok,
            side="sell",
            industry_codes=P["industry_str"],
            log_mcap=P["log_mcap"],
            f5_settlement_prices=f5_s_clean,
            f5_maturity_dates=f5_s_mat,
            delisted=P["delisted"],
            terminal_mark_prices=P["terminal_mark_unadj"],
            max_workers=12,
        )

        # R1-1: 构建按折因果残差视图，对边界训练日剔除跨折未成熟 F5 样本重算 OLS 残差
        view_buy = FoldCausalLabelView(
            dates=P["date"],
            bucket_keys=lbl_buy["bucket_keys"],
            gross_clean_bp=lbl_buy["gross_clean_bp"],
            base_residual_bp=lbl_buy["residual_bp"],
            hist20d_slot_vol_bp=lbl_buy["hist20d_slot_vol_bp"],
            base_std_label=lbl_buy["standardized_label"],
            maturity_dates=lbl_buy["maturity_dates"],
            industry_codes=P["industry_str"],
            log_mcap=P["log_mcap"],
        )
        view_sell = FoldCausalLabelView(
            dates=P["date"],
            bucket_keys=lbl_sell["bucket_keys"],
            gross_clean_bp=lbl_sell["gross_clean_bp"],
            base_residual_bp=lbl_sell["residual_bp"],
            hist20d_slot_vol_bp=lbl_sell["hist20d_slot_vol_bp"],
            base_std_label=lbl_sell["standardized_label"],
            maturity_dates=lbl_sell["maturity_dates"],
            industry_codes=P["industry_str"],
            log_mcap=P["log_mcap"],
        )

        # Step A: Arm 1A (09:35 单截点干净基线，自 2024-02 起滚动折外)
        p1a_buy_std, p1a_buy_bp_sub = fit_predict_heterogeneous_expanding(
            dates=P["date"][idx_0935],
            maturity_dates=lbl_buy["maturity_dates"][idx_0935],
            boards_is_star=is_star_0935,
            X=X_1a,
            y_std=lbl_buy["standardized_label"][idx_0935],
            vol_bp=lbl_buy["hist20d_slot_vol_bp"][idx_0935],
            start_predict_ym="2024-02",
            num_threads=num_threads,
            num_boost_round=90,
            min_data_in_leaf=80,
            seed=20261222 + h_i * 10 + 1,
            fold_causal_std_fn=lambda fd, vb=view_buy: vb.for_fold(fd)[1][idx_0935],
        )
        p1a_sell_std, p1a_sell_bp_sub = fit_predict_heterogeneous_expanding(
            dates=P["date"][idx_0935],
            maturity_dates=lbl_sell["maturity_dates"][idx_0935],
            boards_is_star=is_star_0935,
            X=X_1a,
            y_std=lbl_sell["standardized_label"][idx_0935],
            vol_bp=lbl_sell["hist20d_slot_vol_bp"][idx_0935],
            start_predict_ym="2024-02",
            num_threads=num_threads,
            num_boost_round=90,
            min_data_in_leaf=80,
            seed=20261222 + h_i * 10 + 2,
            fold_causal_std_fn=lambda fd, vs=view_sell: vs.for_fold(fd)[1][idx_0935],
        )

        # 将 09:35 折外早盘先验映射至 Arm 1B（R1-4: 09:35:05 可用，09:31 与 09:35:00 截点严格置 0）
        prior_buy_grid = np.zeros((n_days, n_codes), dtype=np.float32)
        prior_sell_grid = np.zeros((n_days, n_codes), dtype=np.float32)
        prior_buy_grid[d_0935, c_0935] = np.nan_to_num(p1a_buy_std, nan=0.0).astype(np.float32)
        prior_sell_grid[d_0935, c_0935] = np.nan_to_num(p1a_sell_std, nan=0.0).astype(np.float32)

        decayed_buy_prior = compute_decayed_sse340_prior(
            P["decision_at_ns"],
            prior_buy_grid[d_idx_arr, c_id_arr],
            available_at_ns=SSE340_ARM1B_AVAILABLE_AT_NS,
        ).astype(np.float32)
        decayed_sell_prior = compute_decayed_sse340_prior(
            P["decision_at_ns"],
            prior_sell_grid[d_idx_arr, c_id_arr],
            available_at_ns=SSE340_ARM1B_AVAILABLE_AT_NS,
        ).astype(np.float32)

        # Step B: Arm 1B (全天 16 截点 + 唤醒 21 特征异构建模，同口径自 2024-02 起滚动折外以供 PAVA 历史标定)
        X_1b[:, 20] = decayed_buy_prior
        _, p1b_buy_bp = fit_predict_heterogeneous_expanding(
            dates=P["date"],
            maturity_dates=lbl_buy["maturity_dates"],
            boards_is_star=is_star_all,
            X=X_1b,
            y_std=lbl_buy["standardized_label"],
            vol_bp=lbl_buy["hist20d_slot_vol_bp"],
            start_predict_ym="2024-02",
            num_threads=num_threads,
            num_boost_round=90,
            min_data_in_leaf=180,
            seed=20261222 + h_i * 10 + 3,
            fold_causal_std_fn=lambda fd, vb=view_buy: vb.for_fold(fd)[1],
        )

        X_1b[:, 20] = decayed_sell_prior
        _, p1b_sell_bp = fit_predict_heterogeneous_expanding(
            dates=P["date"],
            maturity_dates=lbl_sell["maturity_dates"],
            boards_is_star=is_star_all,
            X=X_1b,
            y_std=lbl_sell["standardized_label"],
            vol_bp=lbl_sell["hist20d_slot_vol_bp"],
            start_predict_ym="2024-02",
            num_threads=num_threads,
            num_boost_round=90,
            min_data_in_leaf=180,
            seed=20261222 + h_i * 10 + 4,
            fold_causal_std_fn=lambda fd, vs=view_sell: vs.for_fold(fd)[1],
        )

        # Step C (R1-5): 双臂 100% 对称执行逐点因果在线 PAVA 校准并按 net_edge_bp > 0.0 触发
        _, net_edge_1a_buy = calibrate_board_wise_online_pava(
            dates=P["date"][idx_0935],
            boards_is_star=is_star_0935,
            maturity_dates=lbl_buy["maturity_dates"][idx_0935],
            raw_pred_bp=p1a_buy_bp_sub,
            clean_residual_bp=lbl_buy["residual_bp"][idx_0935],
            spread_bp=P["snap_spread_bp"][idx_0935],
            fold_causal_residual_fn=lambda fd, vb=view_buy: vb.for_fold(fd)[0][idx_0935],
            n_bins=int(SYMMETRIC_PAVA_GATE_CONFIG["n_bins"]),
            min_history_rows=int(SYMMETRIC_PAVA_GATE_CONFIG["min_history_rows"]),
        )
        _, net_edge_1a_sell = calibrate_board_wise_online_pava(
            dates=P["date"][idx_0935],
            boards_is_star=is_star_0935,
            maturity_dates=lbl_sell["maturity_dates"][idx_0935],
            raw_pred_bp=p1a_sell_bp_sub,
            clean_residual_bp=lbl_sell["residual_bp"][idx_0935],
            spread_bp=P["snap_spread_bp"][idx_0935],
            fold_causal_residual_fn=lambda fd, vs=view_sell: vs.for_fold(fd)[0][idx_0935],
            n_bins=int(SYMMETRIC_PAVA_GATE_CONFIG["n_bins"]),
            min_history_rows=int(SYMMETRIC_PAVA_GATE_CONFIG["min_history_rows"]),
        )

        _, net_edge_1b_buy = calibrate_board_wise_online_pava(
            dates=P["date"],
            boards_is_star=is_star_all,
            maturity_dates=lbl_buy["maturity_dates"],
            raw_pred_bp=p1b_buy_bp,
            clean_residual_bp=lbl_buy["residual_bp"],
            spread_bp=P["snap_spread_bp"],
            fold_causal_residual_fn=lambda fd, vb=view_buy: vb.for_fold(fd)[0],
            n_bins=int(SYMMETRIC_PAVA_GATE_CONFIG["n_bins"]),
            min_history_rows=int(SYMMETRIC_PAVA_GATE_CONFIG["min_history_rows"]),
        )
        _, net_edge_1b_sell = calibrate_board_wise_online_pava(
            dates=P["date"],
            boards_is_star=is_star_all,
            maturity_dates=lbl_sell["maturity_dates"],
            raw_pred_bp=p1b_sell_bp,
            clean_residual_bp=lbl_sell["residual_bp"],
            spread_bp=P["snap_spread_bp"],
            fold_causal_residual_fn=lambda fd, vs=view_sell: vs.for_fold(fd)[0],
            n_bins=int(SYMMETRIC_PAVA_GATE_CONFIG["n_bins"]),
            min_history_rows=int(SYMMETRIC_PAVA_GATE_CONFIG["min_history_rows"]),
        )

        events_1a = select_causal_signal_events_pava(
            oof_mask=oof_mask[idx_0935],
            dates=P["date"][idx_0935],
            codes=P["code"][idx_0935],
            boards_is_star=is_star_0935,
            decision_at_ns=P["decision_at_ns"][idx_0935],
            actual_max_feat_avail_ns=actual_max_avail_1a,
            pre_bid1=P["pre_bid1"][idx_0935],
            pre_ask1=P["pre_ask1"][idx_0935],
            spread_bp=P["snap_spread_bp"][idx_0935],
            prior20_3m_med_rmb=P["prior20_3m_med_rmb"][idx_0935],
            entry_1m_vwap=P["entry_1m_vwap"][idx_0935],
            entry_1m_vol=P["entry_1m_volume"][idx_0935],
            state_flags=P["state_flags"][idx_0935],
            exit_decision_at_ns=t_exit_ns[idx_0935],
            exit_bid1=ex_b1[idx_0935],
            exit_ask1=ex_a1[idx_0935],
            exit_vwap_1m=ex_vwap[idx_0935],
            exit_vol_1m=ex_vol[idx_0935],
            exit_buy_locked=ex_buy_lock[idx_0935],
            exit_sell_locked=ex_sell_lock[idx_0935],
            f5_buy_day_idx=f5_b_d[idx_0935],
            f5_buy_clk_ns=f5_b_clk[idx_0935],
            f5_buy_exec_px=f5_b_exec[idx_0935],
            f5_sell_day_idx=f5_s_d[idx_0935],
            f5_sell_clk_ns=f5_s_clk[idx_0935],
            f5_sell_exec_px=f5_s_exec[idx_0935],
            delisted=P["delisted"][idx_0935],
            terminal_mark_unadj=P["terminal_mark_unadj"][idx_0935],
            net_edge_buy_bp=net_edge_1a_buy,
            net_edge_sell_bp=net_edge_1a_sell,
            all_days_list=days,
            gate_config=SYMMETRIC_PAVA_GATE_CONFIG,
        )

        events_1b = select_causal_signal_events_pava(
            oof_mask=oof_mask,
            dates=P["date"],
            codes=P["code"],
            boards_is_star=is_star_all,
            decision_at_ns=P["decision_at_ns"],
            actual_max_feat_avail_ns=P["actual_max_avail_1b_ns"],
            pre_bid1=P["pre_bid1"],
            pre_ask1=P["pre_ask1"],
            spread_bp=P["snap_spread_bp"],
            prior20_3m_med_rmb=P["prior20_3m_med_rmb"],
            entry_1m_vwap=P["entry_1m_vwap"],
            entry_1m_vol=P["entry_1m_volume"],
            state_flags=P["state_flags"],
            exit_decision_at_ns=t_exit_ns,
            exit_bid1=ex_b1,
            exit_ask1=ex_a1,
            exit_vwap_1m=ex_vwap,
            exit_vol_1m=ex_vol,
            exit_buy_locked=ex_buy_lock,
            exit_sell_locked=ex_sell_lock,
            f5_buy_day_idx=f5_b_d,
            f5_buy_clk_ns=f5_b_clk,
            f5_buy_exec_px=f5_b_exec,
            f5_sell_day_idx=f5_s_d,
            f5_sell_clk_ns=f5_s_clk,
            f5_sell_exec_px=f5_s_exec,
            delisted=P["delisted"],
            terminal_mark_unadj=P["terminal_mark_unadj"],
            net_edge_buy_bp=net_edge_1b_buy,
            net_edge_sell_bp=net_edge_1b_sell,
            all_days_list=days,
            gate_config=SYMMETRIC_PAVA_GATE_CONFIG,
        )

        wake_times_set = {
            (str(P["date"][idx_r]), str(P["code"][idx_r]), int(P["decision_at_ns"][idx_r]))
            for idx_r in np.flatnonzero(oof_mask & (P["trigger_kind"] > 0)).tolist()
        }
        wake_trigger_cnt = sum(
            1 for ev in events_1b if (ev.date, ev.code, int(ev.decision_at_ns)) in wake_times_set
        )

        arm1a_reports_out[h_name] = {
            "total_candidate_triggers": len(events_1a),
        }
        arm1b_reports_out[h_name] = {
            "total_candidate_triggers": len(events_1b),
            "wakeup_candidate_triggers": wake_trigger_cnt,
            "grid_candidate_triggers": len(events_1b) - wake_trigger_cnt,
        }
        paired_attrib_out[h_name] = {}

        for pos_mode in ("stage2_unit", "stage3_100k_compromise"):
            rep_a, rep_b, attrib = build_paired_attribution_breakdown(
                events_1a=events_1a,
                events_1b=events_1b,
                oof_dates=oof_dates,
                book_depth=book_depth,
                position_mode=pos_mode,
                initial_inventories=initial_inventories,
            )
            arm1a_reports_out[h_name][pos_mode] = rep_a.to_dict()
            arm1b_reports_out[h_name][pos_mode] = rep_b.to_dict()
            paired_attrib_out[h_name][pos_mode] = attrib

        print(
            json.dumps({
                "horizon": h_name,
                "events_1a": len(events_1a),
                "events_1b": len(events_1b),
                "wake_1b": wake_trigger_cnt,
                "stage2_neutral_delta_bp": round(
                    paired_attrib_out[h_name]["stage2_unit"]["overall_paired_delta"]["neutral_vwap_delta"]["mean_delta_bp"],
                    3,
                ),
                "stage3_acct_neutral_delta_bp": round(
                    paired_attrib_out[h_name]["stage3_100k_compromise"]["overall_paired_delta"]["neutral_vwap_delta"]["mean_delta_bp"],
                    4,
                ),
            }),
            flush=True,
        )

    # 8. R1-9: 诚实登记沪市 TrialLedger (严禁 unlink 重置，严格 0 -> 1，主台账固定 horizon='30m')
    out_dir.mkdir(parents=True, exist_ok=True)
    trial_ledger_path = out_dir / "trial_ledger.json"
    ledger = TrialLedger(
        trial_ledger_path,
        market="XSHG",
        initial_inherited_trials=spec.inherited_trial_count,
    )
    if ledger.trial_count != spec.inherited_trial_count:
        raise RuntimeError(
            f"启动前沪市 trial_ledger.json 计数 ({ledger.trial_count}) 与规格卡继承数 ({spec.inherited_trial_count}) 不符，拒绝覆盖"
        )
    primary_delta = paired_attrib_out[primary_horizon][primary_position_mode]["overall_paired_delta"]
    ledger.record_wave(
        wave_id=spec.wave_id or "wave1_xshg_fullday_snap_v1",
        hypothesis_family=spec.hypothesis_family,
        neutral_hac=primary_delta["neutral_vwap_delta"],
        pessimistic_hac=primary_delta["pessimistic_touch_delta"],
    )
    if ledger.trial_count != 1:
        raise RuntimeError(f"沪市 trial_ledger.json trial_count 必须为 1，当前为 {ledger.trial_count}")

    star_buy_cbook_mean = float(book_depth.table["688"]["buy"].mean())
    star_sell_cbook_mean = float(book_depth.table["688"]["sell"].mean())
    star_midday_mask = (book_depth.cutoffs_ns >= 600 * MINUTE_NS) & (book_depth.cutoffs_ns <= PM_EXIT_SESS_NS)
    star_midday_buy_bp = float(book_depth.table["688"]["buy"][star_midday_mask].mean())
    star_midday_sell_bp = float(book_depth.table["688"]["sell"][star_midday_mask].mean())

    common_meta = {
        "kernel_sha256": eval_kernel_sha256(),
        "book_json_sha256": book_sha,
        "wave_id": spec.wave_id,
        "hypothesis_family": spec.hypothesis_family,
        "market": "XSHG",
        "boards": ["60", "688"],
        "development_days": 425,
        "oof_days": 308,
        "oof_start_date": OOF,
        "max_date": DEV_MAX_DATE,
        "database_queries": 0,
        "primary_predeclared_horizon": primary_horizon,
        "primary_predeclared_position_mode": primary_position_mode,
        "futures_1m_delivery_lag_ns": FUTURES_1M_DELIVERY_LAG_NS,
        "arm1a_sse340_available_at_ns": SSE340_ARM1A_AVAILABLE_AT_NS,
        "arm1b_sse340_available_at_ns": SSE340_ARM1B_AVAILABLE_AT_NS,
        "symmetric_pava_gate_config": dict(SYMMETRIC_PAVA_GATE_CONFIG),
        "stage0_star688_c_book_100k_summary_bp": {
            "all_cutoffs_buy_mean_bp": star_buy_cbook_mean,
            "all_cutoffs_sell_mean_bp": star_sell_cbook_mean,
            "post_1000_buy_mean_bp": star_midday_buy_bp,
            "post_1000_sell_mean_bp": star_midday_sell_bp,
        },
    }

    arm1a_doc = {
        "schema": "t0fp.wave1.arm1a_xshg_baseline.v2",
        "arm": "1A_xshg_0935_single_cutoff_clean_baseline",
        **common_meta,
        "horizons": arm1a_reports_out,
    }
    arm1b_doc = {
        "schema": "t0fp.wave1.arm1b_xshg_fullday.v2",
        "arm": "1B_xshg_fullday_16cutoffs_plus_rclock_wakeup",
        **common_meta,
        "features_added": list(WAVE1_XSHG_21_FEATURES),
        "horizons": arm1b_reports_out,
    }
    paired_doc = {
        "schema": "t0fp.wave1.paired_delta_attribution.v2",
        **common_meta,
        "sealed_catalog_summary": {
            "observed_max_date": catalog_manifest_doc["observed_max_date"],
            "database_queries": catalog_manifest_doc["database_queries"],
            "futures_minute_partition_audit": catalog_manifest_doc["futures_minute_partition_audit"],
        },
        "eval_wall_seconds": time.monotonic() - t0_all,
        "horizons": paired_attrib_out,
    }

    for doc in (arm1a_doc, arm1b_doc, paired_doc, causal_proof, ledger.to_dict()):
        assert_zero_security_codes(doc)

    return {
        "arm1a": arm1a_doc,
        "arm1b": arm1b_doc,
        "paired_delta": paired_doc,
        "causal_proof": causal_proof,
        "trial_ledger": ledger.to_dict(),
    }
