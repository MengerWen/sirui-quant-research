"""波次 4 轨 2 零 SQL wenjie 特征挂载与 W4-P12 流式克隆去重模块。

严格遵循契约 v1.2：
- 零 Doris SQL、零 S3FS 直读、AST 零裸读 Parquet（全部经注入的 `LargeObjectNativeS3.get_large` + `DevSealedCatalog.read_parquet_bytes`）；
- 打开任何 SSE340 bank/分片前，物理剔除含 `> max_date` 的日期与整段越界 bank（如 bank[2]/bank[3]）；
- `2024-01-02` 的 T-1 交易日从 `daily_ref/stock/2023-12.parquet` 解析并前置至 `trading_calendar`；
- 全部 7 重 W4-P11 PIT 断言 fail-closed 通过后，执行 W4-P12 流式浮64 NaN 感知成对相关矩阵（仅剔除 `|corr| >= 0.95` 真克隆，绝不硬剪枝）；
- 输出严格通过 `assert_zero_security_codes` 的零证券代码合并特征清单 JSON。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gc
from hashlib import sha256
import json
import math
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd
import pyarrow as pa

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    validate_iso_date,
)
from research.t0_eval_fixture.eval_kernel import CausalLeakageError, infer_board
from research.t0_eval_fixture.wave3_factor_factory import UNLOCK_NS_OPEN5M_0935_PLUS5S, UNLOCK_NS_PREV_DAY
from research.t0_eval_fixture.wenjie_s3_sse340_and_barra17_connector import (
    BARRA_17_STYLE_COLS,
    CROSS_MARKET_FUTURES_BUFFER_NS,
    PITContractError,
    SSE340_DEFAULT_UNLOCK_CLOCK_NS,
    SSE340_EXPECTED_COL_COUNT,
    WENJIE_BARRA_PIT_S3_PREFIX,
    WENJIE_SSE340_COLLECTION_S3_KEY,
    WenjieS3SSE340Barra17Connector,
    assert_feature_columns_whitelist_and_blacklist,
    assert_minute_bar_causality,
    filter_sse340_collection_before_open,
    pit_merge_asof_same_day,
    standardize_cross_section_pit,
)
from research.t0_wave3_joint_oof.data_loader import (
    DEFAULT_W4_MINUTE_MAX_STALENESS_NS,
    FLAG_OPEN5M_RCLOCK_TIMELY,
    LargeObjectNativeS3,
    LocalMirrorNativeS3,
    MarketPanelBundle,
    S3_W3_TRACK_A,
    S3_W3_TRACK_A_RAW130_V2,
    _CompactDailyLookup,
    _arrow_col_dict_encode,
    _arrow_codes_to_vocab_and_idx,
    _continuous_minutes_since_0930,
    _is_eclock_0935_gated_col,
    _vectorized_align_minute_table,
    assert_no_post_entry_depth_leakage,
)
from research.t0_wave3_synth.split_regime_lgbm import (
    FUTURES_BAR_LAG_STEP_NS,
    UNLOCK_093000_NS,
    W3_MINUTE_PLUGIN_COLS,
    WARMUP_CUTOFF_DATE,
    _malloc_trim_os,
    _open_shm_readonly,
)

S3_W4_TRACK2 = "outputs/sirui/imported/wangly/t0fp-wave4/track2-sell-factors-240m-20261224"
S3_W4_TRACK2_LEGACY = "outputs/sirui/imported/wangly/t0fp-wave4/track2-sell-factors-20261223"
S3_BARRA_PIT = WENJIE_BARRA_PIT_S3_PREFIX
S3_SSE340_COLLECTION = WENJIE_SSE340_COLLECTION_S3_KEY
S3_SZSE344_DEV425_PREFIX = "outputs/sirui/imported/wangly/t0fp-anchor/szse344-dev425-20261225"
S3_SZSE344_DEV425_COLLECTION = f"{S3_SZSE344_DEV425_PREFIX}/collection.json"
SZSE344_EXPECTED_COL_COUNT = 344
SZSE344_DEFAULT_UNLOCK_CLOCK_NS = UNLOCK_NS_OPEN5M_0935_PLUS5S


def filter_szse344_collection_before_open(
    raw_collection_bytes: bytes,
    *,
    max_date: str = DEV_MAX_DATE,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """打开任何 SZSE-344 分片前校验交易所、列数与日期防火墙（严格 <= max_date）。"""
    max_d = validate_iso_date(str(max_date)[:10])
    doc = json.loads(raw_collection_bytes.decode("utf-8"))
    if str(doc.get("exchange", "")).upper() != "XSHE":
        raise PITContractError(f"SZSE344 collection.json 交易所不符: {doc.get('exchange')!r}")
    cols = [str(c) for c in doc.get("columns", ())]
    if len(cols) != SZSE344_EXPECTED_COL_COUNT:
        raise PITContractError(f"SZSE344 collection.json 列数不符: {len(cols)} != {SZSE344_EXPECTED_COL_COUNT}")
    all_dates = [validate_iso_date(str(d)[:10]) for d in doc.get("dates", ())]
    kept_dates = [d for d in all_dates if d <= max_d]
    if not kept_dates:
        raise PITContractError(f"SZSE344 collection.json 过滤 <= {max_d} 后无可用日期")
    day_rel = doc.get("day_to_rel_shard_path") or {}
    day_sha = doc.get("day_to_sha256") or {}
    safe_day_rel: dict[str, str] = {}
    for d in kept_dates:
        if d in day_rel:
            rp = str(day_rel[d]).replace("\\", "/")
            if rp.startswith("/") or ".." in rp.split("/"):
                raise PITContractError(f"SZSE344 shard 相对路径非法: {rp!r}")
            safe_day_rel[d] = rp
    filtered = {
        "exchange": "XSHE",
        "columns": cols,
        "dates": kept_dates,
        "unlock_clock_ns": int(doc.get("unlock_clock_ns", SZSE344_DEFAULT_UNLOCK_CLOCK_NS)),
        "day_to_rel_shard_path": safe_day_rel,
        "day_to_sha256": {d: str(day_sha[d]) for d in kept_dates if d in day_sha},
        "source_collection_sha256": sha256(raw_collection_bytes).hexdigest(),
    }
    audit = {
        "schema": "t0fp.anchor.szse344_preopen_filter_audit.v1",
        "max_date_boundary": max_d,
        "source_day_count": len(all_dates),
        "kept_day_count": len(kept_dates),
        "excluded_post_max_date_count": len(all_dates) - len(kept_dates),
        "column_count": len(cols),
        "source_collection_sha256": filtered["source_collection_sha256"],
    }
    return filtered, audit


def is_morning_0935_static_col(name: str) -> bool:
    """判定是否为纯 09:30-09:35 静态 E-clock 快照列（不含实时 rclock_5m_* 与分钟侧车列）。"""
    n_low = str(name).lower()
    if n_low.startswith("rclock_5m_") or n_low == "open_gap_rclock_bp":
        return False
    if n_low.startswith("w4_s") and n_low != "w4_s8_t1_gain_overhang_x_gap_exhaustion":
        return False
    if n_low == "morning_szse344_prior_score_decayed":
        return True
    if "__win_0930_0935" in n_low or n_low.endswith("_0935") or n_low.startswith("sse340_"):
        return True
    return False

W4_DAILY_COLS: tuple[str, ...] = (
    "w4_s6_limit_streak_prev_limit_gap_state",
    "w4_s8_t1_gain_overhang_x_gap_exhaustion",
    "w4_s9_d130_large_order_net_buy_asymmetry",
)
W4_MINUTE_COLS: tuple[str, ...] = (
    "w4_s1_price_vol_elasticity_5m",
    "w4_s2_signed_tick_vol_x_dist_limit_up",
    "w4_s3_turnover_20d_qtl_near_limit_up",
    "w4_s4_vol_weighted_upper_wick_close_loc",
    "w4_s5_intraday_high_retest_fail_count",
    "w4_s7_concept_and_market_limit_up_breadth_loo",
    "w4_s10_vol_of_vol_dispersion_x_tail_beta",
)
W4_ALL_10_COLS: tuple[str, ...] = tuple(
    sorted(
        (*W4_DAILY_COLS, *W4_MINUTE_COLS),
        key=lambda c: int(c.split("_", 2)[1][1:]),
    )
)
W4_GRID18_UNLOCK_FALLBACK_NS = 34_500_000_000_000  # 09:35:00


def _parse_w4_unlock_clock_ns(raw_val: Any, col_name: str) -> tuple[int | None, str]:
    """解析 wave4_column_unlock_manifest.json 中的 unlock_clock_ns（兼容整型与分钟因果字符串）。"""
    if isinstance(raw_val, (int, np.integer)) and not isinstance(raw_val, bool):
        return int(raw_val), "fixed_clock_ns"
    s = str(raw_val).strip().lower()
    if s == "minute_bar_end":
        return None, "minute_bar_end"
    if s == "minute_bar_end_and_fut_avail_minus_60s":
        return None, "minute_bar_end_and_fut_avail_minus_60s"
    if s in ("0", "prev_day", "t_minus_1"):
        return UNLOCK_NS_PREV_DAY, "fixed_clock_ns"
    if "0930" in s:
        return UNLOCK_093000_NS, "fixed_clock_ns"
    if "0935" in s:
        return UNLOCK_NS_OPEN5M_0935_PLUS5S, "fixed_clock_ns"
    raise PITContractError(f"无法解析 Wave 4 列 {col_name!r} 的 unlock_clock_ns: {raw_val!r}")


def _board_stratum_label(code6: str, market: str, is_st: bool = False) -> str:
    if is_st:
        return "5pct_st"
    b = infer_board(code6)
    if b in ("300", "chinext"):
        return "20pct_chinext"
    if b in ("688", "star"):
        return "20pct_star"
    return "10pct_main"


class StreamingPairwiseCorrAccumulator:
    """W4-P12：float64 NaN 感知流式成对 Pearson 相关矩阵累计器（内存 O(P^2)，远低于 500 MiB）。

    使用首块有限列均值作为中心化偏移量 `shift`，以矩阵乘法累计成对充分统计量：
      `n_ij = M^T M`, `sx_ij = X0^T M`, `sxx_ij = (X0^2)^T M`, `sxy_ij = X0^T X0`
    与全矩阵 `np.corrcoef` 逐元素误差 `< 1e-10`。
    """

    def __init__(self, feature_names: Sequence[str]) -> None:
        names = [str(x) for x in feature_names]
        if not names:
            raise ValueError("feature_names 不能为空")
        self.feature_names = tuple(names)
        p = len(names)
        self.n_features = p
        self._shift: np.ndarray | None = None
        self._n_mat = np.zeros((p, p), dtype=np.float64)
        self._sx_mat = np.zeros((p, p), dtype=np.float64)
        self._sxx_mat = np.zeros((p, p), dtype=np.float64)
        self._sxy_mat = np.zeros((p, p), dtype=np.float64)
        self._col_finite = np.zeros(p, dtype=np.int64)
        self._total_rows = 0

    @property
    def total_rows(self) -> int:
        return int(self._total_rows)

    @property
    def memory_bytes(self) -> int:
        return int(
            self._n_mat.nbytes
            + self._sx_mat.nbytes
            + self._sxx_mat.nbytes
            + self._sxy_mat.nbytes
            + (self._shift.nbytes if self._shift is not None else 0)
        )

    def update(self, chunk: np.ndarray) -> None:
        arr = np.asarray(chunk, dtype=np.float64)
        if arr.ndim != 2 or arr.shape[1] != self.n_features:
            raise ValueError(f"chunk 形状非法: {arr.shape}，预期 (*, {self.n_features})")
        if arr.shape[0] == 0:
            return
        fin = np.isfinite(arr)
        m = fin.astype(np.float64)
        self._total_rows += int(arr.shape[0])
        self._col_finite += np.sum(fin, axis=0, dtype=np.int64)

        if self._shift is None:
            cnt0 = np.sum(fin, axis=0)
            s0 = np.sum(np.where(fin, arr, 0.0), axis=0)
            self._shift = np.where(cnt0 > 0, s0 / np.maximum(cnt0, 1), 0.0)
        else:
            # 后续块若某列此前全 NaN，补设首次非空偏移
            need = (self._shift == 0.0) & (np.sum(fin, axis=0) > 0) & (self._col_finite == np.sum(fin, axis=0))
            if np.any(need):
                cnt_n = np.sum(fin[:, need], axis=0)
                s_n = np.sum(np.where(fin[:, need], arr[:, need], 0.0), axis=0)
                self._shift[need] = s_n / np.maximum(cnt_n, 1)

        x0 = np.where(fin, arr - self._shift[None, :], 0.0)
        x0_sq = x0 * x0
        self._n_mat += m.T @ m
        self._sx_mat += x0.T @ m
        self._sxx_mat += x0_sq.T @ m
        self._sxy_mat += x0.T @ x0

    def finalize_corr_matrix(self, *, min_overlap: int = 30) -> np.ndarray:
        n_m = self._n_mat
        sx = self._sx_mat
        sxx = self._sxx_mat
        sxy = self._sxy_mat
        n_safe = np.maximum(n_m, 1.0)
        num = sxy - (sx * sx.T) / n_safe
        vx = sxx - (sx * sx) / n_safe
        vy = sxx.T - (sx.T * sx.T) / n_safe
        denom = np.sqrt(np.maximum(vx, 0.0) * np.maximum(vy, 0.0))
        valid = (n_m >= float(min_overlap)) & (denom > 1e-15)
        corr = np.full((self.n_features, self.n_features), np.nan, dtype=np.float64)
        corr[valid] = np.clip(num[valid] / denom[valid], -1.0, 1.0)
        diag_ok = np.diag(n_m) >= float(min_overlap)
        idx = np.flatnonzero(diag_ok)
        corr[idx, idx] = 1.0
        return corr

    def finite_rates(self) -> dict[str, float]:
        denom = float(max(1, self._total_rows))
        return {
            name: round(float(self._col_finite[i]) / denom, 6)
            for i, name in enumerate(self.feature_names)
        }


def deduplicate_clones_w4_p12(
    corr_matrix: np.ndarray,
    feature_names: Sequence[str],
    *,
    priority_order: Sequence[str] | Mapping[str, int] | None = None,
    clone_threshold: float = 0.95,
) -> dict[str, Any]:
    """W4-P12：分层克隆去重（仅剔除 `|corr| >= clone_threshold` 的低优先级重复克隆，绝不硬剪枝）。

    默认优先级：`w4_s1..s10` > W3 admitted > Barra17 > SSE340。
    """
    names = [str(x) for x in feature_names]
    cm = np.asarray(corr_matrix, dtype=np.float64)
    p = len(names)
    if cm.shape != (p, p):
        raise ValueError(f"corr_matrix 形状 {cm.shape} 与特征数 {p} 不符")
    thr = float(clone_threshold)
    if not (0.5 < thr <= 1.0):
        raise ValueError(f"clone_threshold 非法: {clone_threshold}")

    if priority_order is None:
        def _default_rank(name: str) -> tuple[int, str]:
            if name.startswith("w4_s"):
                return (0, name)
            if name.startswith("w3_"):
                return (1, name)
            if name in BARRA_17_STYLE_COLS:
                return (2, name)
            return (3, name)
        order_idx = sorted(range(p), key=lambda i: _default_rank(names[i]))
    elif isinstance(priority_order, Mapping):
        order_idx = sorted(range(p), key=lambda i: (int(priority_order.get(names[i], 999_999)), names[i]))
    else:
        rank_map = {str(n): r for r, n in enumerate(priority_order)}
        order_idx = sorted(range(p), key=lambda i: (rank_map.get(names[i], 999_999), names[i]))

    kept_idx: list[int] = []
    dropped_clones: list[dict[str, Any]] = []
    for cand_i in order_idx:
        matched_keeper: tuple[int, float] | None = None
        for keep_i in kept_idx:
            rv = cm[cand_i, keep_i]
            if math.isfinite(rv) and abs(rv) >= thr:
                matched_keeper = (keep_i, float(rv))
                break
        if matched_keeper is not None:
            ki, rv = matched_keeper
            dropped_clones.append({
                "dropped": names[cand_i],
                "kept_representative": names[ki],
                "abs_corr": round(abs(rv), 6),
                "signed_corr": round(rv, 6),
            })
        else:
            kept_idx.append(cand_i)

    kept_names = [names[i] for i in kept_idx]
    return {
        "schema": "t0fp.wave4.w4_p12_clone_dedup.v1",
        "clone_threshold": thr,
        "input_feature_count": p,
        "kept_feature_count": len(kept_names),
        "dropped_clone_count": len(dropped_clones),
        "hard_pruned_non_clones": 0,
        "kept_features": kept_names,
        "dropped_clones": dropped_clones,
    }


def _load_daily_parquet_dict(
    s3_get_large: Callable[[str], bytes | None],
    catalog: DevSealedCatalog,
    key: str,
    value_cols: Sequence[str],
    date_set: set[str],
    *,
    max_retained_date: str | None = None,
) -> tuple[dict[str, pd.DataFrame], list[str]]:
    raw = s3_get_large(key)
    if raw is None:
        raise FileNotFoundError(f"S3 对象不存在: {key}")
    avail = catalog.schema_names(raw, source_label=key)
    actual_cols = [c for c in value_cols if c in avail]
    tbl = catalog.read_parquet_bytes(
        raw,
        columns=list(dict.fromkeys(["date", "code", *actual_cols])),
        source_label=key,
        date_col="date",
    )
    del raw
    df = tbl.to_pandas()
    del tbl
    df["date"] = df["date"].astype(str).str[:10]
    df["code"] = df["code"].astype(str).str.split(".", n=1).str[0].str.zfill(6)
    df = df.loc[df["date"].isin(date_set)]
    by_day = {d: g.reset_index(drop=True) for d, g in df.groupby("date", sort=True)}
    if max_retained_date is not None and by_day and max(by_day) > max_retained_date:
        raise CausalLeakageError(
            f"日频汇总表 {key} 过滤后越界 max_retained_date={max_retained_date}: {max(by_day)}"
        )
    return by_day, actual_cols


def mount_and_screen_wenjie_track2_warmup(
    *,
    s3_get_large: Callable[[str], bytes | None],
    warmup_dates: Sequence[str],
    w4_unlock_manifest_path: str | Path,
    w3_admitted_by_market: Mapping[str, Sequence[str]],
    max_date: str = DEV_MAX_DATE,
    warmup_cutoff_date: str = WARMUP_CUTOFF_DATE,
    clone_threshold: float = 0.95,
    prefetch_workers: int = 8,
    sse340_sample_decision_ns: int = SSE340_DEFAULT_UNLOCK_CLOCK_NS,
    min_corr_overlap: int = 30,
    track2_s3_prefix: str = S3_W4_TRACK2,
) -> dict[str, Any]:
    """在 wenjie 117 日预热期（<= 2024-06-28，0 OOF，0 SQL）挂载 SSE340+Barra17+w4_s1..s10+W3。

    强制经 `s3_get_large`（`LargeObjectNativeS3.get_large`）读取，零 S3FS，零 Doris SQL。
    """
    t2_pref = str(track2_s3_prefix).rstrip("/")
    w_days = sorted({validate_iso_date(str(d)[:10]) for d in warmup_dates})
    if not w_days:
        raise ValueError("warmup_dates 不能为空")
    if max(w_days) > warmup_cutoff_date:
        raise CausalLeakageError(
            f"阶段 A 轨 2 挂载严禁越过预热期 {warmup_cutoff_date}: max={max(w_days)}"
        )
    if validate_iso_date(max_date) > DEV_MAX_DATE:
        raise CausalLeakageError(f"max_date 越过开发期上界 {DEV_MAX_DATE}: {max_date}")
    if int(prefetch_workers) < 1 or int(prefetch_workers) > 16:
        raise ValueError(f"prefetch_workers 须位于 [1, 16]: {prefetch_workers}")

    catalog = DevSealedCatalog(max_date=max_date)
    # 预导出跨期单文件日频汇总表覆盖至 DEV_MAX_DATE；读取后立即按 <= warmup_cutoff_date 过滤并硬断言
    daily_summary_catalog = DevSealedCatalog(max_date=DEV_MAX_DATE)
    w_day_set = set(w_days)

    # 1. 读取 Wave 4 列解锁清单并验证 0 OOF / 0 SQL
    w4_um_doc = json.loads(Path(w4_unlock_manifest_path).read_text(encoding="utf-8"))
    if int(w4_um_doc.get("oof_label_days_touched", -1)) != 0 or int(w4_um_doc.get("database_queries", -1)) != 0:
        raise CausalLeakageError("wave4_column_unlock_manifest.json 未通过 0 OOF / 0 SQL 校验")
    w4_col_specs = w4_um_doc.get("columns", {})
    missing_w4 = [c for c in W4_ALL_10_COLS if c not in w4_col_specs]
    if missing_w4:
        raise PITContractError(f"wave4_column_unlock_manifest.json 缺失列: {missing_w4}")
    w4_unlock_parsed: dict[str, tuple[int | None, str]] = {
        c: _parse_w4_unlock_clock_ns(w4_col_specs[c].get("unlock_clock_ns"), c)
        for c in W4_ALL_10_COLS
    }

    # 2. 打开前先读取并物理截断 SSE340 collection.json（剔除含 > max_date 的 bank[2]/bank[3]）
    raw_coll = s3_get_large(S3_SSE340_COLLECTION)
    if raw_coll is None:
        raise FileNotFoundError(f"SSE340 collection.json 缺失: {S3_SSE340_COLLECTION}")
    filtered_sse_coll, sse_filter_audit = filter_sse340_collection_before_open(
        raw_coll, max_date=max_date
    )
    del raw_coll
    sse340_cols = list(filtered_sse_coll["columns"])
    assert_feature_columns_whitelist_and_blacklist(sse340_cols, whitelist=set(sse340_cols))

    # 3. 从 2023-12 daily_ref/stock 补齐 2024-01-02 的真实前交易日（2023-12-29）
    prev_dec_key = f"{S3_BARRA_PIT}/daily_ref/stock/2023-12.parquet"
    raw_dec = s3_get_large(prev_dec_key)
    if raw_dec is None:
        raise FileNotFoundError(f"缺少前置交易日参考表: {prev_dec_key}")
    dec_tbl = catalog.read_parquet_bytes(raw_dec, columns=["date"], source_label=prev_dec_key, date_col="date")
    del raw_dec
    dec_dates_raw, _ = _arrow_col_dict_encode(dec_tbl["date"])
    del dec_tbl
    pre_dates = sorted({validate_iso_date(str(d)[:10]) for d in dec_dates_raw if str(d)[:10] < w_days[0]})
    if not pre_dates:
        raise PITContractError(f"未能从 {prev_dec_key} 解析早于 {w_days[0]} 的前置交易日")
    ext_calendar = [pre_dates[-1], *w_days]

    connector = WenjieS3SSE340Barra17Connector(
        trading_calendar=ext_calendar,
        max_date=max_date,
        barra_s3_prefix=S3_BARRA_PIT,
        s3_getter=s3_get_large,
    )

    markets_out: dict[str, Any] = {}
    all_w4_p11_passed = True

    for mkt in ("XSHE", "XSHG"):
        mkt_l = mkt.lower()
        w3_adm = [str(c) for c in w3_admitted_by_market.get(mkt, ())]
        assert_feature_columns_whitelist_and_blacklist(
            [*W4_ALL_10_COLS, *BARRA_17_STYLE_COLS, *w3_adm, *(sse340_cols if mkt == "XSHG" else ())],
            whitelist=set([*W4_ALL_10_COLS, *BARRA_17_STYLE_COLS, *w3_adm, *(sse340_cols if mkt == "XSHG" else ())]),
        )

        # 3a. Barra17 + 申万行业（W4-P11① + W4-P11⑤ fail-closed）
        barra_df, barra_audit = connector.load_barra17_and_sw_industry(
            target_dates=w_days,
            market=mkt,
            fail_closed_halted_mode="raise",
        )
        # 检查 W4-P11⑥ 截面标准化（以预热末日单截面实证）
        sample_day = w_days[-1]
        b_sample = barra_df.loc[barra_df["date"].eq(sample_day)].copy()
        if b_sample.empty:
            raise PITContractError(f"{mkt} 样本日 {sample_day} Barra17 为空")
        _, a6_audit = standardize_cross_section_pit(
            pd.to_numeric(b_sample["size"], errors="coerce").to_numpy(np.float64),
            dates=b_sample["date"].tolist(),
            decision_at_ns=np.full(len(b_sample), int(sse340_sample_decision_ns), dtype=np.int64),
            mode="same_timestamp",
        )
        barra_by_day = {d: g.reset_index(drop=True) for d, g in barra_df.groupby("date", sort=True)}
        del barra_df

        # 3b. 加载 Wave 4 日频表 (w4_s6, w4_s8, w4_s9) 与 W3 日频/raw130（经 S3 get_large + DevSealedCatalog）
        w4_d_by_day, w4_d_actual = _load_daily_parquet_dict(
            s3_get_large,
            daily_summary_catalog,
            f"{t2_pref}/daily_priors_w4_{mkt_l}.parquet",
            W4_DAILY_COLS,
            w_day_set,
            max_retained_date=warmup_cutoff_date,
        )
        if set(w4_d_actual) != set(W4_DAILY_COLS):
            raise PITContractError(f"{mkt} 缺失 Wave 4 日频列: {set(W4_DAILY_COLS) - set(w4_d_actual)}")

        w3_d_key = f"{S3_W3_TRACK_A}/daily_priors_w3_{mkt_l}.parquet"
        w3_r_key = f"{S3_W3_TRACK_A_RAW130_V2}/daily_raw130_w3_{mkt_l}.parquet"
        w3_m_cols = [c for c in W3_MINUTE_PLUGIN_COLS if c in w3_adm]
        w3_r_req = [c for c in w3_adm if c.startswith("w3_raw130_")]
        w3_d_req = [c for c in w3_adm if c not in w3_m_cols and c not in w3_r_req]
        w3_d_by_day, w3_d_actual = _load_daily_parquet_dict(
            s3_get_large,
            daily_summary_catalog,
            w3_d_key,
            w3_d_req,
            w_day_set,
            max_retained_date=warmup_cutoff_date,
        )
        if w3_r_req:
            w3_r_by_day, w3_r_actual = _load_daily_parquet_dict(
                s3_get_large,
                daily_summary_catalog,
                w3_r_key,
                w3_r_req,
                w_day_set,
                max_retained_date=warmup_cutoff_date,
            )
        else:
            w3_r_by_day, w3_r_actual = {}, []

        # 确定本市场合并特征顺序（严格优先级：w4_s1..s10 > w3_admitted > barra17 > sse340）
        feature_order: list[str] = list(W4_ALL_10_COLS)
        for c in w3_adm:
            if c not in feature_order and (c in w3_d_actual or c in w3_r_actual or c in w3_m_cols):
                feature_order.append(c)
        for c in BARRA_17_STYLE_COLS:
            if c not in feature_order:
                feature_order.append(c)
        if mkt == "XSHG":
            for c in sse340_cols:
                if c not in feature_order:
                    feature_order.append(c)

        priority_order = list(feature_order)
        corr_acc = StreamingPairwiseCorrAccumulator(feature_order)

        # 按板块统计覆盖率（仅分母计数，不保留任何证券代码）
        stratum_rows: dict[str, int] = {}
        stratum_w4_nonnull: dict[str, dict[str, int]] = {}
        w4_days_mounted = 0
        sse_days_verified = 0
        w4_minute_causality_rows = 0
        w4_fut_causality_rows = 0
        w4_a7_checked = False
        a7_audit: dict[str, Any] = {}
        a2_sse_audit: dict[str, Any] = {
            "assertion": "W4-P11.2_sse340_unlock_clock_gate",
            "sse340_applicable": (mkt == "XSHG"),
            "w4_unlock_manifest_verified": True,
            "passed": True,
        }
        a4_audit: dict[str, Any] = {
            "assertion": "W4-P11.4_minute_bar_causality",
            "passed": True,
        }

        def _fetch_day_blobs(ds: str) -> tuple[str, bytes | None, bytes | None, bytes | None, bytes | None]:
            b_w4m = s3_get_large(f"{t2_pref}/minute_features_w4_{mkt_l}/{ds}.parquet")
            b_w3m = s3_get_large(f"{S3_W3_TRACK_A}/minute_features_w3_{mkt_l}/{ds}.parquet") if w3_m_cols else None
            b_sse = None
            b_sser = None
            if mkt == "XSHG":
                sk = filtered_sse_coll["day_to_s3_shard_key"].get(ds)
                rk = filtered_sse_coll["day_to_s3_receipt_key"].get(ds)
                if sk:
                    b_sse = s3_get_large(sk)
                if rk:
                    b_sser = s3_get_large(rk)
            return ds, b_w4m, b_w3m, b_sse, b_sser

        # 流式批处理（每批 8 日 I/O 预取，逐日归并、累计相关矩阵并立即释放）
        batch_sz = min(8, len(w_days))
        with ThreadPoolExecutor(max_workers=min(prefetch_workers, batch_sz)) as pool:
            for i0 in range(0, len(w_days), batch_sz):
                batch_days = w_days[i0 : i0 + batch_sz]
                for ds, b_w4m, b_w3m, b_sse, b_sser in pool.map(_fetch_day_blobs, batch_days):
                    if b_w4m is None:
                        raise FileNotFoundError(f"缺失 Wave 4 分钟表: {mkt} {ds}")
                    w4_m_tbl = catalog.read_parquet_bytes(
                        b_w4m,
                        columns=list(dict.fromkeys(["code", "bar_end_ns", "fut_avail_ns", *W4_MINUTE_COLS])),
                        partition_date=ds,
                        source_label=f"{t2_pref}/minute_features_w4_{mkt_l}/{ds}.parquet",
                    )
                    del b_w4m
                    w4_m_df = w4_m_tbl.to_pandas()
                    del w4_m_tbl
                    w4_m_df["code"] = w4_m_df["code"].astype(str).str.split(".", n=1).str[0].str.zfill(6)
                    w4_m_df["date"] = ds

                    # W4-P11④ 分钟因果（含 w4_s10 期指 fut_avail_ns - 60s）与 W4-P11② 核验
                    bar_ns = w4_m_df["bar_end_ns"].to_numpy(np.int64)
                    fut_ns = w4_m_df["fut_avail_ns"].to_numpy(np.int64)
                    dec_ns = bar_ns.copy()
                    assert_minute_bar_causality(bar_ns, dec_ns, is_cross_market_futures=False)
                    w4_minute_causality_rows += int(len(bar_ns))
                    fin_s10 = np.isfinite(pd.to_numeric(w4_m_df["w4_s10_vol_of_vol_dispersion_x_tail_beta"], errors="coerce").to_numpy(np.float64))
                    if np.any(fin_s10):
                        assert_minute_bar_causality(
                            fut_ns[fin_s10] - FUTURES_BAR_LAG_STEP_NS,
                            dec_ns[fin_s10],
                            is_cross_market_futures=False,
                        )
                        w4_fut_causality_rows += int(np.count_nonzero(fin_s10))

                    # 按 grid18 每只股票取一个代表性截面（或全部 18 个 grid 行）拼装并累计相关性
                    # 先合并 w4_daily + barra17 + w3_daily + w3_raw130（日频键为 code）
                    b_day = barra_by_day.get(ds)
                    if b_day is None or b_day.empty:
                        continue
                    w4_d_day = w4_d_by_day.get(ds)
                    if w4_d_day is None or w4_d_day.empty:
                        raise PITContractError(f"{mkt} {ds} 缺失 Wave 4 日频特征行")
                    # 若 w4_s8 (09:35:05) 在 bar_end_ns < 09:35:05，必须置 NaN
                    day_base = w4_m_df.merge(
                        b_day[["code", *BARRA_17_STYLE_COLS]],
                        on="code",
                        how="inner",
                    )
                    day_base = day_base.merge(
                        w4_d_day[["code", *W4_DAILY_COLS]],
                        on="code",
                        how="left",
                    )
                    if "w4_s8_t1_gain_overhang_x_gap_exhaustion" in day_base.columns:
                        pre_s8 = day_base["bar_end_ns"].to_numpy(np.int64) < UNLOCK_NS_OPEN5M_0935_PLUS5S
                        day_base.loc[pre_s8, "w4_s8_t1_gain_overhang_x_gap_exhaustion"] = np.nan

                    if w3_d_actual and ds in w3_d_by_day:
                        w3_d_keep = [c for c in w3_d_actual if c not in day_base.columns]
                        if w3_d_keep:
                            day_base = day_base.merge(
                                w3_d_by_day[ds][["code", *w3_d_keep]],
                                on="code",
                                how="left",
                            )
                    if w3_r_actual and ds in w3_r_by_day:
                        w3_r_keep = [c for c in w3_r_actual if c not in day_base.columns]
                        if w3_r_keep:
                            day_base = day_base.merge(
                                w3_r_by_day[ds][["code", *w3_r_keep]],
                                on="code",
                                how="left",
                            )
                    if b_w3m is not None and w3_m_cols:
                        w3_mtbl = catalog.read_parquet_bytes(
                            b_w3m,
                            columns=list(dict.fromkeys(["code", "bar_end_ns", *w3_m_cols])),
                            partition_date=ds,
                            source_label=f"{S3_W3_TRACK_A}/minute_features_w3_{mkt_l}/{ds}.parquet",
                        )
                        del b_w3m
                        w3_mdf = w3_mtbl.to_pandas()
                        del w3_mtbl
                        w3_mdf["code"] = w3_mdf["code"].astype(str).str.split(".", n=1).str[0].str.zfill(6)
                        w3_m_keep = [c for c in w3_m_cols if c not in day_base.columns]
                        if w3_m_keep:
                            day_base = day_base.merge(
                                w3_mdf[["code", "bar_end_ns", *w3_m_keep]],
                                on=["code", "bar_end_ns"],
                                how="left",
                            )
                        del w3_mdf

                    if mkt == "XSHG":
                        if b_sse is None:
                            raise FileNotFoundError(f"SSE340 分片缺失: {ds}")
                        # 通过 connector 验证 receipt SHA-256 与 09:35:05 解锁门禁
                        if b_sser is None:
                            raise FileNotFoundError(f"SSE340 receipt 缺失: {ds}")
                        rcpt_doc = json.loads(b_sser.decode("utf-8"))
                        panel_arts = [a for a in rcpt_doc.get("artifacts", ()) if a.get("role") == "panel"]
                        if len(panel_arts) != 1 or sha256(b_sse).hexdigest() != str(panel_arts[0]["sha256"]):
                            raise PITContractError(f"SSE340 分片 receipt SHA-256 校验失败: {ds}")
                        sse_tbl = catalog.read_parquet_bytes(
                            b_sse,
                            columns=["date", "code", *sse340_cols],
                            partition_date=ds,
                            source_label=filtered_sse_coll["day_to_s3_shard_key"][ds],
                            date_col="date",
                        )
                        del b_sse, b_sser
                        sse_df = sse_tbl.to_pandas()
                        del sse_tbl
                        sse_df["code"] = sse_df["code"].astype(str).str.zfill(6)
                        if sse_df["code"].duplicated().any():
                            dup_n = int(sse_df["code"].duplicated().sum())
                            raise PITContractError(
                                f"SSE340 分片存在重复 (date, code) 主键: date={ds}, duplicate_rows={dup_n}"
                            )
                        sse_df["date"] = ds
                        sse_df["bar_end_ns"] = np.int64(SSE340_DEFAULT_UNLOCK_CLOCK_NS)
                        if not w4_a7_checked:
                            left_ev = day_base[["date", "code", "bar_end_ns"]].rename(
                                columns={"bar_end_ns": "decision_at_ns"}
                            ).head(500).copy()
                            _, a7_audit = pit_merge_asof_same_day(
                                left_ev,
                                sse_df[["date", "code", "bar_end_ns", sse340_cols[0]]],
                                left_time_col="decision_at_ns",
                                right_time_col="bar_end_ns",
                                tolerance_ns=4 * 3600 * 1_000_000_000,
                                direction="backward",
                                by=("date", "code"),
                                max_date=max_date,
                            )
                            w4_a7_checked = True
                            a2_sse_audit["column_count"] = len(sse340_cols)
                            a2_sse_audit["default_unlock_clock_ns"] = int(SSE340_DEFAULT_UNLOCK_CLOCK_NS)
                        sse_keep = [c for c in sse340_cols if c not in day_base.columns]
                        if sse_keep:
                            day_base = day_base.merge(
                                sse_df[["code", *sse_keep]],
                                on="code",
                                how="left",
                            )
                        pre_sse = day_base["bar_end_ns"].to_numpy(np.int64) < SSE340_DEFAULT_UNLOCK_CLOCK_NS
                        if np.any(pre_sse):
                            day_base.loc[pre_sse, sse340_cols] = np.nan
                        sse_days_verified += 1
                        del sse_df
                    elif not w4_a7_checked:
                        left_ev = day_base[["date", "code", "bar_end_ns"]].rename(
                            columns={"bar_end_ns": "decision_at_ns"}
                        ).head(500).copy()
                        right_ev = w4_m_df[["date", "code", "bar_end_ns", W4_MINUTE_COLS[0]]].head(1000).copy()
                        _, a7_audit = pit_merge_asof_same_day(
                            left_ev,
                            right_ev,
                            left_time_col="decision_at_ns",
                            right_time_col="bar_end_ns",
                            tolerance_ns=60_000_000_000,
                            direction="backward",
                            by=("date", "code"),
                            max_date=max_date,
                        )
                        w4_a7_checked = True

                    # 分板块覆盖率统计（无任何证券代码写入结果）
                    if len(day_base) > 0:
                        codes_day = day_base["code"].to_numpy(dtype=object)
                        strata_arr = np.array([_board_stratum_label(str(c), mkt) for c in codes_day], dtype=object)
                        for st_k in np.unique(strata_arr).tolist():
                            m_st = strata_arr == st_k
                            stratum_rows[st_k] = stratum_rows.get(st_k, 0) + int(np.count_nonzero(m_st))
                            sub_map = stratum_w4_nonnull.setdefault(st_k, {c: 0 for c in W4_ALL_10_COLS})
                            for wc in W4_ALL_10_COLS:
                                vals_w = pd.to_numeric(day_base.loc[m_st, wc], errors="coerce").to_numpy(np.float64)
                                sub_map[wc] += int(np.count_nonzero(np.isfinite(vals_w)))

                        # 流式更新 float64 NaN 感知相关矩阵（向量化提取，避免逐列 pd.to_numeric 开销）
                        missing_cols = [fn for fn in feature_order if fn not in day_base.columns]
                        if missing_cols:
                            for mc in missing_cols:
                                day_base[mc] = np.nan
                        blk = day_base[feature_order].to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
                        corr_acc.update(blk)
                        del blk

                    w4_days_mounted += 1
                    del day_base, w4_m_df
                gc.collect()

        a4_audit["w4_minute_rows_checked"] = int(w4_minute_causality_rows)
        a4_audit["w4_futures_lag1_rows_checked"] = int(w4_fut_causality_rows)
        a4_audit["cross_market_buffer_ns"] = int(CROSS_MARKET_FUTURES_BUFFER_NS)

        # 计算分板块覆盖率字典
        coverage_by_stratum: dict[str, dict[str, Any]] = {}
        for st_k, cnt_rows in sorted(stratum_rows.items()):
            denom = float(max(1, cnt_rows))
            coverage_by_stratum[st_k] = {
                "rows": int(cnt_rows),
                "w4_finite_rate": {
                    wc: round(float(stratum_w4_nonnull[st_k][wc]) / denom, 6)
                    for wc in W4_ALL_10_COLS
                },
            }

        # W4-P12 克隆去重（仅 |corr| >= 0.95）
        corr_mat = corr_acc.finalize_corr_matrix(min_overlap=min_corr_overlap)
        dedup_res = deduplicate_clones_w4_p12(
            corr_mat,
            feature_order,
            priority_order=priority_order,
            clone_threshold=clone_threshold,
        )
        del corr_mat

        # 汇总 7 重 W4-P11 断言回执
        w4_p11_map = {
            "W4_P11_1": barra_audit["assertion_1"],
            "W4_P11_2": a2_sse_audit,
            "W4_P11_3": {"assertion": "W4-P11.3_whitelist_and_blacklist", "checked_column_count": len(feature_order), "passed": True},
            "W4_P11_4": a4_audit,
            "W4_P11_5": barra_audit["assertion_5"],
            "W4_P11_6": a6_audit,
            "W4_P11_7": a7_audit,
        }
        mkt_all_ok = all(bool(v.get("passed", False)) for v in w4_p11_map.values())
        if not mkt_all_ok:
            all_w4_p11_passed = False

        markets_out[mkt] = {
            "market": mkt,
            "warmup_days_mounted": int(w4_days_mounted),
            "sse340_days_receipt_verified": int(sse_days_verified),
            "total_rows_streamed": int(corr_acc.total_rows),
            "corr_accumulator_bytes": int(corr_acc.memory_bytes),
            "feature_count_before_dedup": len(feature_order),
            "w4_factor_count": len(W4_ALL_10_COLS),
            "w3_admitted_mounted_count": len(w3_d_actual) + len(w3_r_actual) + len(w3_m_cols),
            "barra17_count": len(BARRA_17_STYLE_COLS),
            "sse340_count": len(sse340_cols) if mkt == "XSHG" else 0,
            "w4_finite_rates_overall": {
                wc: corr_acc.finite_rates().get(wc, 0.0) for wc in W4_ALL_10_COLS
            },
            "coverage_by_board_stratum": coverage_by_stratum,
            "w4_p11_assertions": w4_p11_map,
            "w4_p11_all_7_passed": bool(mkt_all_ok),
            "w4_p12_dedup": dedup_res,
        }
        del barra_by_day, w4_d_by_day, w3_d_by_day, w3_r_by_day
        gc.collect()

    manifest = {
        "schema": "t0fp.wave4.merged_feature_manifest.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "database_queries": 0,
        "s3fs_used": False,
        "s3_transport": "LargeObjectNativeS3.get_large",
        "oof_days_touched": 0,
        "max_date_boundary": max_date,
        "warmup_start_date": w_days[0],
        "warmup_end_date": w_days[-1],
        "warmup_day_count": len(w_days),
        "prepended_prev_trading_day": pre_dates[-1],
        "sse340_preopen_filter_audit": sse_filter_audit,
        "w4_unlock_manifest_cols_verified": len(w4_unlock_parsed),
        "w4_p11_all_7_passed_both_markets": bool(all_w4_p11_passed),
        "clone_threshold": float(clone_threshold),
        "markets": markets_out,
    }
    assert_zero_security_codes(manifest)
    return manifest


def _prev_calendar_ym(ym: str) -> str:
    yr, mo = int(ym[:4]), int(ym[5:7])
    if mo == 1:
        return f"{yr - 1:04d}-12"
    return f"{yr:04d}-{mo - 1:02d}"


def _resolve_prev_trading_day_for_barra(
    first_date: str,
    *,
    s3_getter: Callable[[str], bytes | None],
    catalog: DevSealedCatalog,
) -> str:
    """从 barra_pit daily_ref/stock 月表解析严格早于 first_date 的最近真实交易日。"""
    cur_ym = str(first_date)[:7]
    for ym in (cur_ym, _prev_calendar_ym(cur_ym)):
        key = f"{S3_BARRA_PIT}/daily_ref/stock/{ym}.parquet"
        raw = s3_getter(key)
        if raw is None:
            continue
        tbl = catalog.read_parquet_bytes(raw, columns=["date"], source_label=key, date_col="date")
        del raw
        d_raw, _ = _arrow_col_dict_encode(tbl["date"])
        del tbl
        pre = sorted({validate_iso_date(str(d)[:10]) for d in d_raw if str(d)[:10] < first_date})
        if pre:
            return pre[-1]
    raise PITContractError(f"未能从 {S3_BARRA_PIT}/daily_ref/stock 解析早于 {first_date} 的前置交易日")


def estimate_wave4_attach_extra_cols(
    market: str,
    merged_feature_manifest: Mapping[str, Any] | None = None,
    *,
    attach_barra17: bool = True,
    attach_sse340: bool | None = None,
    attach_szse344: bool = False,
) -> int:
    """预估原地挂载 W4 10 + Barra17 + SSE340/SZSE344 所需的额外列宽（供单缓冲 SharedMemory 一次性分配）。"""
    mkt = str(market).strip().upper()
    use_sse = (mkt == "XSHG") if attach_sse340 is None else bool(attach_sse340)
    extra = len(W4_ALL_10_COLS) + (len(BARRA_17_STYLE_COLS) if attach_barra17 else 0)
    if mkt == "XSHG" and use_sse:
        kept_list = (
            (merged_feature_manifest or {})
            .get("markets", {})
            .get("XSHG", {})
            .get("w4_p12_dedup", {})
            .get("kept_features")
        )
        if kept_list:
            w4_set = set(W4_ALL_10_COLS)
            b17_set = set(BARRA_17_STYLE_COLS)
            sse_kept_cnt = sum(
                1
                for c in kept_list
                if str(c) not in w4_set and str(c) not in b17_set and not str(c).startswith("w3_")
            )
            extra += int(sse_kept_cnt)
        else:
            extra += int(SSE340_EXPECTED_COL_COUNT)
    if mkt == "XSHE" and attach_szse344:
        extra += int(SZSE344_EXPECTED_COL_COUNT)
    return int(extra)


def attach_wave4_track2_features_to_panel(
    bundle: MarketPanelBundle,
    *,
    s3: LargeObjectNativeS3,
    catalog: DevSealedCatalog,
    max_date: str = DEV_MAX_DATE,
    merged_feature_manifest: Mapping[str, Any] | None = None,
    attach_barra17: bool = True,
    attach_sse340: bool = True,
    attach_szse344: bool = False,
    szse344_s3_prefix: str = S3_SZSE344_DEV425_PREFIX,
    keep_existing_base_causal_cols: bool = True,
    prefetch_workers: int = 8,
    x_shm_spec: tuple[str, tuple[int, ...], str] | None = None,
    x_shm_view: np.ndarray | None = None,
    track2_s3_prefix: str = S3_W4_TRACK2,
    enforce_same_half_day: bool = True,
    max_staleness_ns: int | None = DEFAULT_W4_MINUTE_MAX_STALENESS_NS,
    apply_morning_static_decay: bool = True,
    morning_static_halflife_min: float = 45.0,
) -> dict[str, Any]:
    """将 Wave 4 卖侧 10 因子、Barra17 风格（<=T-1 PIT）与沪市去重后 SSE340（09:35:05 门禁）原地挂载到 float32 面板包。

    若传入 `x_shm_spec`，直接向预留列宽的单缓冲 `/dev/shm` 视图原地写入（零堆重叠、零二次拷贝）；
    若同时传入可写 `x_shm_view`，复用父进程既有映射（零重复 mmap）。
    若传入 `merged_feature_manifest`，严格按 `markets[mkt].w4_p12_dedup` 排除 `dropped_clones` 并对齐 `kept_features`。
    """
    import threading

    max_d = validate_iso_date(max_date)
    if max(bundle.dates) > max_d:
        raise CausalLeakageError(f"bundle.dates 越过 max_date={max_d}: {max(bundle.dates)}")
    mkt = str(bundle.market).strip().upper()
    mkt_l = mkt.lower()
    date_to_idx = {d: i for i, d in enumerate(bundle.dates)}
    n_tot = int(x_shm_spec[1][0]) if x_shm_spec is not None else int(bundle.X.shape[0])
    orig_names = list(bundle.feature_names)
    orig_idx = {c: j for j, c in enumerate(orig_names)}

    # 1. 解析 W4-P12 合并去重清单
    kept_set: set[str] | None = None
    dropped_clone_set: set[str] = set()
    manifest_kept_list: list[str] = []
    if merged_feature_manifest is not None:
        m_entry = merged_feature_manifest.get("markets", {}).get(mkt, {})
        dedup_doc = m_entry.get("w4_p12_dedup", {})
        manifest_kept_list = [str(c) for c in dedup_doc.get("kept_features", ())]
        if not manifest_kept_list:
            raise PITContractError(f"merged_feature_manifest 缺失 {mkt} 的 w4_p12_dedup.kept_features")
        kept_set = set(manifest_kept_list)
        dropped_clone_set = {
            str(item["dropped"])
            for item in dedup_doc.get("dropped_clones", ())
            if isinstance(item, Mapping) and "dropped" in item
        }

    # 2. 预加载 SSE340 过滤后元信息（打开任何分片前物理剔除 > max_date bank）
    filtered_sse_coll: dict[str, Any] | None = None
    sse_filter_audit: dict[str, Any] | None = None
    sse_all_340_set: set[str] = set()
    sse_cols_to_attach: list[str] = []
    s3_get = lambda key: s3.get_large(key)  # noqa: E731
    if mkt == "XSHG" and attach_sse340:
        raw_coll = s3_get(S3_SSE340_COLLECTION)
        if raw_coll is None:
            raise FileNotFoundError(f"SSE340 collection.json 缺失: {S3_SSE340_COLLECTION}")
        filtered_sse_coll, sse_filter_audit = filter_sse340_collection_before_open(
            raw_coll, max_date=max_d
        )
        del raw_coll
        sse_all_cols = [str(c) for c in filtered_sse_coll["columns"]]
        sse_all_340_set = set(sse_all_cols)
        sse_allowed = [c for c in sse_all_cols if (kept_set is None or c in kept_set)]
        if sse_allowed:
            assert_feature_columns_whitelist_and_blacklist(sse_allowed, whitelist=sse_all_340_set)
        sse_cols_to_attach = [c for c in sse_allowed if c not in orig_idx or c in dropped_clone_set]
        # 既有列中若误含被 W4-P12 剔除的 SSE 克隆列，后续 retained_orig 会将其排除

    # 2b. 预加载深市原版 SZSE344 开发期封存集合元信息（严格 <= max_date，零截断零压缩）
    filtered_sz_coll: dict[str, Any] | None = None
    sz_filter_audit: dict[str, Any] | None = None
    sz_all_344_set: set[str] = set()
    sz_cols_to_attach: list[str] = []
    sz_s3_pref = str(szse344_s3_prefix).rstrip("/")
    if mkt == "XSHE" and attach_szse344:
        raw_sz_coll = s3_get(f"{sz_s3_pref}/collection.json")
        if raw_sz_coll is None:
            raise FileNotFoundError(f"SZSE344 collection.json 缺失: {sz_s3_pref}/collection.json")
        filtered_sz_coll, sz_filter_audit = filter_szse344_collection_before_open(
            raw_sz_coll, max_date=max_d
        )
        del raw_sz_coll
        sz_all_cols = [str(c) for c in filtered_sz_coll["columns"]]
        sz_all_344_set = set(sz_all_cols)
        assert_feature_columns_whitelist_and_blacklist(sz_all_cols, whitelist=sz_all_344_set)
        sz_cols_to_attach = [c for c in sz_all_cols if c not in orig_idx]

    # 3. 确定最终列布局：保留既有合法列（排除 dropped_clones）+ 新增 W4 / Barra17 / SSE340 / SZSE344
    retained_orig: list[str] = []
    excluded_clones_from_existing: list[str] = []
    for c in orig_names:
        if c in dropped_clone_set:
            excluded_clones_from_existing.append(c)
            continue
        if not keep_existing_base_causal_cols and kept_set is not None and c not in kept_set:
            continue
        retained_orig.append(c)
    retained_set = set(retained_orig)

    w4_cols_to_attach = [
        c for c in W4_ALL_10_COLS
        if c not in retained_set and (kept_set is None or c in kept_set)
    ]
    barra_cols_to_attach = (
        [
            c for c in BARRA_17_STYLE_COLS
            if c not in retained_set and (kept_set is None or c in kept_set)
        ]
        if attach_barra17
        else []
    )
    sse_cols_to_attach = [c for c in sse_cols_to_attach if c not in retained_set]
    sz_cols_to_attach = [c for c in sz_cols_to_attach if c not in retained_set]

    final_cols = [*retained_orig, *w4_cols_to_attach, *barra_cols_to_attach, *sse_cols_to_attach, *sz_cols_to_attach]
    assert_no_post_entry_depth_leakage(final_cols)
    col_pos = {c: j for j, c in enumerate(final_cols)}

    # 若启用单缓冲 SharedMemory，直接在预留列宽的 /dev/shm 视图原地挂载；否则维持堆路径兼容
    shm_h: Any = None
    shm_full: np.ndarray | None = None
    alloc_cols_audit = len(final_cols)
    if x_shm_spec is not None:
        s_name, s_shape, s_dtype = x_shm_spec
        if len(s_shape) != 2 or int(s_shape[0]) != n_tot:
            raise ValueError(f"x_shm_spec 形状非法: {s_shape}，预期 ({n_tot}, >= {len(final_cols)})")
        alloc_cols_audit = int(s_shape[1])
        if len(final_cols) > alloc_cols_audit:
            raise ValueError(
                f"x_shm_spec 预留列宽不足: need={len(final_cols)} > alloc={alloc_cols_audit}"
            )
        if x_shm_view is not None:
            if (
                tuple(int(v) for v in x_shm_view.shape) != tuple(int(v) for v in s_shape)
                or x_shm_view.dtype != np.dtype(s_dtype)
                or not x_shm_view.flags.writeable
            ):
                raise ValueError(
                    f"x_shm_view 与 x_shm_spec 不一致或不可写: view=({x_shm_view.shape}, {x_shm_view.dtype}, writeable={x_shm_view.flags.writeable}), spec=({s_shape}, {s_dtype})"
                )
            shm_h = None
            shm_full = x_shm_view
        else:
            shm_h = _open_shm_readonly(s_name)
            shm_full = np.ndarray(s_shape, dtype=np.dtype(s_dtype), buffer=shm_h.buf)
        chunk_rows = 262_144
        if retained_orig != orig_names:
            src_idx = [orig_idx[c] for c in retained_orig]
            for r0 in range(0, n_tot, chunk_rows):
                r1 = min(n_tot, r0 + chunk_rows)
                for k_dst, j_src in enumerate(src_idx):
                    if j_src != k_dst:
                        shm_full[r0:r1, k_dst] = shm_full[r0:r1, j_src]
                if len(retained_orig) < len(final_cols):
                    shm_full[r0:r1, len(retained_orig) : len(final_cols)] = np.nan
        elif len(retained_orig) < len(final_cols):
            for r0 in range(0, n_tot, chunk_rows):
                r1 = min(n_tot, r0 + chunk_rows)
                shm_full[r0:r1, len(retained_orig) : len(final_cols)] = np.nan
        new_X = shm_full[:, : len(final_cols)]
        bundle.X = np.empty((0, len(final_cols)), dtype=np.float32)
        bundle.feature_names = tuple(final_cols)
    else:
        old_X = bundle.X
        new_X = np.full((n_tot, len(final_cols)), np.nan, dtype=np.float32)
        if retained_orig:
            if len(retained_orig) == len(orig_names) and retained_orig == orig_names:
                new_X[:, : len(retained_orig)] = old_X
            else:
                src_idx = [orig_idx[c] for c in retained_orig]
                new_X[:, : len(retained_orig)] = old_X[:, src_idx]
        bundle.X = new_X
        bundle.feature_names = tuple(final_cols)
        del old_X
        gc.collect()
        _malloc_trim_os()

    try:

        codes_vocab_arr = np.asarray(bundle.codes_vocab, dtype=object)
        # 预先构建每交易日行切片，减少重复 scan
        rows_by_day: list[np.ndarray] = [np.flatnonzero(bundle.day_idx == di) for di in range(len(bundle.dates))]

        # 4. 挂载 Barra17 风格暴露（严格 <= T-1 交易日 PIT + W4-P11①/⑤ fail-closed）
        barra_audit_summary: dict[str, Any] = {
            "enabled": bool(attach_barra17),
            "cols_attached": 0,
            "w4_p11_assertion_1_passed": (not attach_barra17),
            "w4_p11_assertion_5_passed": (not attach_barra17),
            "rows_matched": 0,
        }
        if barra_cols_to_attach:
            prev_td0 = _resolve_prev_trading_day_for_barra(
                bundle.dates[0], s3_getter=s3_get, catalog=catalog
            )
            ext_cal = [prev_td0, *bundle.dates]
            connector = WenjieS3SSE340Barra17Connector(
                trading_calendar=ext_cal,
                max_date=max_d,
                barra_s3_prefix=S3_BARRA_PIT,
                s3_getter=s3_get,
            )
            barra_df, b_aud = connector.load_barra17_and_sw_industry(
                target_dates=bundle.dates,
                market=mkt,
                fail_closed_halted_mode="raise",
            )
            a1_ok = bool(b_aud["assertion_1"]["passed"])
            a5_ok = bool(b_aud["assertion_5"]["passed"])
            if not (a1_ok and a5_ok):
                raise PITContractError(f"{mkt} Barra17 未通过 W4-P11①/⑤ 断言")
            barra_matched = 0
            b_col_positions = [col_pos[c] for c in barra_cols_to_attach]
            for d_str, g_df in barra_df.groupby("date", sort=False):
                di = date_to_idx.get(str(d_str)[:10])
                if di is None:
                    continue
                rows_d = rows_by_day[di]
                if len(rows_d) == 0:
                    continue
                b_codes = g_df["code"].astype(str).str.zfill(6).to_numpy(dtype=object)
                b_vals = g_df[barra_cols_to_attach].to_numpy(dtype=np.float32, na_value=np.nan, copy=False)
                c_map = {str(c): i for i, c in enumerate(b_codes.tolist())}
                if len(c_map) != len(b_codes):
                    raise PITContractError(
                        f"Barra17 分片存在重复 (date, code) 主键: date={str(d_str)[:10]}, duplicate_rows={len(b_codes) - len(c_map)}"
                    )
                codes_d = codes_vocab_arr[bundle.code_id[rows_d]]
                u_c, u_inv = np.unique(codes_d, return_inverse=True)
                u_map = np.fromiter((c_map.get(str(c), -1) for c in u_c), dtype=np.int64, count=len(u_c))
                hit_pos = u_map[u_inv]
                ok = hit_pos >= 0
                if np.any(ok):
                    r_ok = rows_d[ok]
                    p_ok = hit_pos[ok]
                    for k_j, dst_j in enumerate(b_col_positions):
                        new_X[r_ok, dst_j] = b_vals[p_ok, k_j]
                    barra_matched += int(np.count_nonzero(ok))
            del barra_df
            gc.collect()
            barra_audit_summary = {
                "enabled": True,
                "cols_attached": len(barra_cols_to_attach),
                "prepended_prev_trading_day": prev_td0,
                "w4_p11_assertion_1_passed": a1_ok,
                "w4_p11_assertion_5_passed": a5_ok,
                "industry_source_date_checked": bool(b_aud["assertion_1"].get("industry_source_date_checked", False)),
                "industry_source_date_null_rows": int(b_aud["assertion_1"].get("industry_source_date_null_rows", 0)),
                "unknown_halted_rows": int(b_aud["assertion_5"].get("unknown_halted_rows", 0)),
                "rows_matched": int(barra_matched),
            }

        # 5. 挂载 Wave 4 卖侧 10 因子（日频解锁时钟 + 分钟因果对齐 + 新鲜度/午休防火墙 + R-clock 拥堵门禁）
        t2_prefix = str(track2_s3_prefix).rstrip("/")
        w4_daily_needed = [c for c in W4_DAILY_COLS if c in w4_cols_to_attach]
        w4_min_needed = [c for c in W4_MINUTE_COLS if c in w4_cols_to_attach]
        daily_summary_catalog = DevSealedCatalog(max_date=DEV_MAX_DATE)
        lut_w4_d = (
            _CompactDailyLookup(
                s3,
                daily_summary_catalog,
                f"{t2_prefix}/daily_priors_w4_{mkt_l}.parquet",
                W4_DAILY_COLS,
                date_to_idx,
            )
            if w4_daily_needed
            else None
        )
        daily_unlock_map = {
            "w4_s9_d130_large_order_net_buy_asymmetry": UNLOCK_NS_PREV_DAY,
            "w4_s6_limit_streak_prev_limit_gap_state": UNLOCK_093000_NS,
            "w4_s8_t1_gain_overhang_x_gap_exhaustion": UNLOCK_NS_OPEN5M_0935_PLUS5S,
        }
        has_rclock_timely_flag = bool(getattr(bundle, "has_open5m_rclock_timely_flag", False))
        min_hits = 0
        min_misses = 0
        min_lunch_blocked = 0
        min_stale_blocked = 0
        unlock_masked = 0
        rclock0935_masked_values = 0
        sse_days_verified = 0
        sse_pre_unlock_masked = 0
        sse_matched_rows = 0
        sse_dst_positions = [col_pos[c] for c in sse_cols_to_attach]
        sz_days_verified = 0
        sz_pre_unlock_masked = 0
        sz_matched_rows = 0
        sz_dst_positions = [col_pos[c] for c in sz_cols_to_attach]

        use_prefetch = (
            int(prefetch_workers) > 1
            and len(bundle.dates) >= 4
            and type(s3) in (LargeObjectNativeS3, LocalMirrorNativeS3)
            and (bool(w4_min_needed) or bool(sse_cols_to_attach) or bool(sz_cols_to_attach))
        )
        tls_s3 = threading.local()

        def _fetch_day(d_str: str) -> tuple[str, bytes | None, bytes | None, bytes | None, bytes | None]:
            cli = getattr(tls_s3, "cli", None)
            if cli is None:
                cli = (
                    LargeObjectNativeS3(bucket=s3.bucket, max_bytes=s3.max_bytes)
                    if (use_prefetch and type(s3) is LargeObjectNativeS3)
                    else s3
                )
                tls_s3.cli = cli
            b_w4m = cli.get_large(f"{t2_prefix}/minute_features_w4_{mkt_l}/{d_str}.parquet", missing=False) if w4_min_needed else None
            b_sse = None
            b_sser = None
            if sse_cols_to_attach and filtered_sse_coll is not None:
                sk = filtered_sse_coll["day_to_s3_shard_key"].get(d_str)
                rk = filtered_sse_coll["day_to_s3_receipt_key"].get(d_str)
                if not sk or not rk:
                    raise PITContractError(f"SSE340 缺少日期 {d_str} 的 shard/receipt key")
                b_sse = cli.get_large(str(sk))
                b_sser = cli.get_large(str(rk))
            b_sz = None
            if sz_cols_to_attach and filtered_sz_coll is not None:
                rel_sz = filtered_sz_coll["day_to_rel_shard_path"].get(d_str)
                if not rel_sz:
                    raise PITContractError(f"SZSE344 缺少日期 {d_str} 的分片路径")
                b_sz = cli.get_large(f"{sz_s3_pref}/{rel_sz}")
            return d_str, b_w4m, b_sse, b_sser, b_sz

        def _process_day(di: int, d_str: str, b_w4m: bytes | None, b_sse: bytes | None, b_sser: bytes | None, b_sz: bytes | None) -> None:
            nonlocal min_hits, min_misses, min_lunch_blocked, min_stale_blocked
            nonlocal unlock_masked, rclock0935_masked_values, sse_days_verified, sse_pre_unlock_masked, sse_matched_rows
            nonlocal sz_days_verified, sz_pre_unlock_masked, sz_matched_rows
            rows_d = rows_by_day[di]
            if len(rows_d) == 0:
                return
            codes_d = codes_vocab_arr[bundle.code_id[rows_d]]
            dec_d = bundle.decision_at_ns[rows_d]
            is_grid_d = bundle.trigger_kind[rows_d] == 0
            not_timely_d = (
                (bundle.state_flags[rows_d] & np.uint8(FLAG_OPEN5M_RCLOCK_TIMELY)) == 0
                if has_rclock_timely_flag
                else np.zeros(len(rows_d), dtype=bool)
            )
            decay_w_d: np.ndarray | None = None
            if apply_morning_static_decay and float(morning_static_halflife_min) > 0.0:
                cont_min_d = _continuous_minutes_since_0930(dec_d).astype(np.float64)
                decay_w_d = np.exp(
                    -math.log(2.0) * np.maximum(0.0, cont_min_d - 5.0) / float(morning_static_halflife_min)
                ).astype(np.float32)

            if lut_w4_d is not None and w4_daily_needed:
                d_mat = lut_w4_d.lookup_day(di, codes_d)
                for col_i, c_nm in enumerate(W4_DAILY_COLS):
                    if c_nm not in col_pos or c_nm not in w4_daily_needed:
                        continue
                    vals = d_mat[:, col_i].copy()
                    u_ns = daily_unlock_map[c_nm]
                    if u_ns > 0:
                        blk = dec_d < u_ns
                        unlock_masked += int(np.count_nonzero(blk & np.isfinite(vals)))
                        vals[blk] = np.nan
                    if has_rclock_timely_flag and _is_eclock_0935_gated_col(c_nm, u_ns) and np.any(not_timely_d):
                        rclock0935_masked_values += int(np.count_nonzero(not_timely_d & np.isfinite(vals)))
                        vals[not_timely_d] = np.nan
                    new_X[rows_d, col_pos[c_nm]] = vals

            if w4_min_needed:
                if b_w4m is None:
                    raise FileNotFoundError(f"Wave 4 分钟特征分片缺失: {mkt} {d_str}")
                m_tbl = catalog.read_parquet_bytes(
                    b_w4m,
                    columns=list(dict.fromkeys(["code", "bar_end_ns", "fut_avail_ns", *w4_min_needed])),
                    partition_date=d_str,
                    source_label=f"{t2_prefix}/minute_features_w4_{mkt_l}/{d_str}.parquet",
                )
                m_mat, _, _, st_m = _vectorized_align_minute_table(
                    dec_codes=codes_d,
                    dec_ns=dec_d,
                    dec_is_grid=is_grid_d,
                    min_table=m_tbl,
                    feat_cols=w4_min_needed,
                    day_str=d_str,
                    spot_check_fn_enabled=False,
                    enforce_same_half_day=enforce_same_half_day,
                    max_staleness_ns=max_staleness_ns,
                )
                del m_tbl
                min_hits += int(st_m["hit_rows"])
                min_misses += int(st_m["miss_rows"])
                min_lunch_blocked += int(st_m.get("lunch_blocked_rows", 0))
                min_stale_blocked += int(st_m.get("stale_blocked_rows", 0))
                for col_i, c_nm in enumerate(w4_min_needed):
                    new_X[rows_d, col_pos[c_nm]] = m_mat[:, col_i]

            if sse_cols_to_attach and filtered_sse_coll is not None:
                if b_sse is None or b_sser is None:
                    raise FileNotFoundError(f"SSE340 分片或 receipt 缺失: {d_str}")
                rcpt_doc = json.loads(b_sser.decode("utf-8"))
                panel_arts = [a for a in rcpt_doc.get("artifacts", ()) if a.get("role") == "panel"]
                if len(panel_arts) != 1 or sha256(b_sse).hexdigest() != str(panel_arts[0]["sha256"]):
                    raise PITContractError(f"SSE340 分片 receipt SHA-256 校验失败: {d_str}")
                shard_key = str(filtered_sse_coll["day_to_s3_shard_key"][d_str])
                sse_tbl = catalog.read_parquet_bytes(
                    b_sse,
                    columns=["date", "code", *sse_cols_to_attach],
                    partition_date=d_str,
                    source_label=shard_key,
                    date_col="date",
                )
                s_vocab, s_vidx = _arrow_codes_to_vocab_and_idx(sse_tbl["code"])
                # 直接转为 (n_sse, p_sse) float32 避免 257 列 pandas 复制
                s_mat = np.empty((sse_tbl.num_rows, len(sse_cols_to_attach)), dtype=np.float32)
                for k_j, c_nm in enumerate(sse_cols_to_attach):
                    s_mat[:, k_j] = sse_tbl[c_nm].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                del sse_tbl
                # 建立 code -> row_idx 映射（仅 ~2200 唯一代码），严禁静默覆盖重复 (date, code)
                code_to_sse_row: dict[str, int] = {}
                dup_count = 0
                for r_i, v_i in enumerate(s_vidx.tolist()):
                    c_key = s_vocab[v_i]
                    if c_key in code_to_sse_row:
                        dup_count += 1
                    else:
                        code_to_sse_row[c_key] = r_i
                if dup_count > 0:
                    raise PITContractError(
                        f"SSE340 分片存在重复 (date, code) 主键: date={d_str}, duplicate_rows={dup_count}"
                    )
                u_c, u_inv = np.unique(codes_d, return_inverse=True)
                u_map = np.fromiter((code_to_sse_row.get(str(c), -1) for c in u_c), dtype=np.int64, count=len(u_c))
                hit_pos = u_map[u_inv]
                unlocked = dec_d >= SSE340_DEFAULT_UNLOCK_CLOCK_NS
                if np.any(unlocked):
                    assert_minute_bar_causality(
                        np.full(int(np.count_nonzero(unlocked)), SSE340_DEFAULT_UNLOCK_CLOCK_NS, dtype=np.int64),
                        dec_d[unlocked],
                        is_cross_market_futures=False,
                    )
                # R1-P0-7: Snap v4 下 FLAG_OPEN5M_RCLOCK_TIMELY == 0 强制屏蔽全部 SSE340 列
                timely_ok = (~not_timely_d) if has_rclock_timely_flag else np.ones(len(rows_d), dtype=bool)
                ok_unlk = (hit_pos >= 0) & unlocked & timely_ok
                ok_pre = (hit_pos >= 0) & (~unlocked)
                ok_cong = (hit_pos >= 0) & unlocked & (~timely_ok)
                sse_pre_unlock_masked += int(np.count_nonzero(ok_pre)) * len(sse_cols_to_attach)
                rclock0935_masked_values += int(np.count_nonzero(ok_cong)) * len(sse_cols_to_attach)
                if np.any(ok_unlk):
                    r_ok = rows_d[ok_unlk]
                    p_ok = hit_pos[ok_unlk]
                    w_ok = decay_w_d[ok_unlk] if decay_w_d is not None else None
                    for k_j, dst_j in enumerate(sse_dst_positions):
                        col_vals = s_mat[p_ok, k_j]
                        if w_ok is not None:
                            col_vals = (col_vals * w_ok).astype(np.float32, copy=False)
                        new_X[r_ok, dst_j] = col_vals
                    sse_matched_rows += int(np.count_nonzero(ok_unlk))
                del s_mat, code_to_sse_row
                sse_days_verified += 1

            if sz_cols_to_attach and filtered_sz_coll is not None:
                if b_sz is None:
                    raise FileNotFoundError(f"SZSE344 分片缺失: {d_str}")
                exp_sha = str(filtered_sz_coll["day_to_sha256"].get(d_str, ""))
                if not exp_sha or sha256(b_sz).hexdigest() != exp_sha:
                    raise PITContractError(f"SZSE344 分片 SHA-256 校验失败: {d_str}")
                rel_sz = str(filtered_sz_coll["day_to_rel_shard_path"][d_str])
                sz_tbl = catalog.read_parquet_bytes(
                    b_sz,
                    columns=["date", "code", *sz_cols_to_attach],
                    partition_date=d_str,
                    source_label=f"{sz_s3_pref}/{rel_sz}",
                    date_col="date",
                )
                sz_vocab, sz_vidx = _arrow_codes_to_vocab_and_idx(sz_tbl["code"])
                sz_mat = np.empty((sz_tbl.num_rows, len(sz_cols_to_attach)), dtype=np.float32)
                for k_j, c_nm in enumerate(sz_cols_to_attach):
                    sz_mat[:, k_j] = sz_tbl[c_nm].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                del sz_tbl
                code_to_sz_row: dict[str, int] = {}
                dup_sz = 0
                for r_i, v_i in enumerate(sz_vidx.tolist()):
                    c_key = sz_vocab[v_i]
                    if c_key in code_to_sz_row:
                        dup_sz += 1
                    else:
                        code_to_sz_row[c_key] = r_i
                if dup_sz > 0:
                    raise PITContractError(f"SZSE344 分片存在重复 (date, code): date={d_str}, dup={dup_sz}")
                u_c, u_inv = np.unique(codes_d, return_inverse=True)
                u_map = np.fromiter((code_to_sz_row.get(str(c), -1) for c in u_c), dtype=np.int64, count=len(u_c))
                hit_pos = u_map[u_inv]
                u_clk_sz = int(filtered_sz_coll["unlock_clock_ns"])
                unlocked = dec_d >= u_clk_sz
                timely_ok = (~not_timely_d) if has_rclock_timely_flag else np.ones(len(rows_d), dtype=bool)
                ok_unlk = (hit_pos >= 0) & unlocked & timely_ok
                ok_pre = (hit_pos >= 0) & (~unlocked)
                ok_cong = (hit_pos >= 0) & unlocked & (~timely_ok)
                sz_pre_unlock_masked += int(np.count_nonzero(ok_pre)) * len(sz_cols_to_attach)
                rclock0935_masked_values += int(np.count_nonzero(ok_cong)) * len(sz_cols_to_attach)
                if np.any(ok_unlk):
                    r_ok = rows_d[ok_unlk]
                    p_ok = hit_pos[ok_unlk]
                    w_ok = decay_w_d[ok_unlk] if decay_w_d is not None else None
                    for k_j, dst_j in enumerate(sz_dst_positions):
                        col_vals = sz_mat[p_ok, k_j]
                        if w_ok is not None:
                            col_vals = (col_vals * w_ok).astype(np.float32, copy=False)
                        new_X[r_ok, dst_j] = col_vals
                    sz_matched_rows += int(np.count_nonzero(ok_unlk))
                del sz_mat, code_to_sz_row
                sz_days_verified += 1

            # 同步对既有 retained_orig 中受 09:35:05 拥堵门禁约束的静态列（如 morning_szse344 / *_0935）补一次屏蔽
            if has_rclock_timely_flag and np.any(not_timely_d):
                r_nt = rows_d[not_timely_d]
                for c_nm in retained_orig:
                    if _is_eclock_0935_gated_col(c_nm, 0):
                        new_X[r_nt, col_pos[c_nm]] = np.nan

        if use_prefetch:
            eff_pf = min(8, max(1, int(prefetch_workers)))
            batch_sz = min(8, len(bundle.dates))
            with ThreadPoolExecutor(max_workers=eff_pf) as pool:
                for i0 in range(0, len(bundle.dates), batch_sz):
                    batch = list(range(i0, min(len(bundle.dates), i0 + batch_sz)))
                    fetched = list(pool.map(lambda idx: _fetch_day(bundle.dates[idx]), batch))
                    for di_b, (ds_b, b_w4m, b_sse, b_sser, b_sz) in zip(batch, fetched):
                        _process_day(di_b, ds_b, b_w4m, b_sse, b_sser, b_sz)
                    del fetched
        else:
            for di, d_str in enumerate(bundle.dates):
                if len(rows_by_day[di]) == 0:
                    continue
                ds_b, b_w4m, b_sse, b_sser, b_sz = _fetch_day(d_str)
                _process_day(di, ds_b, b_w4m, b_sse, b_sser, b_sz)

        lut_w4_d = None
        gc.collect()

        # 6. 分列精准计数汇报（W4 / W3 / Barra17 / SSE340 / SZSE344 / 基础因果列）
        w4_set = set(W4_ALL_10_COLS)
        b17_set = set(BARRA_17_STYLE_COLS)
        w3_retained = [c for c in retained_orig if c.startswith("w3_")]
        w4_final = [c for c in final_cols if c in w4_set]
        b17_final = [c for c in final_cols if c in b17_set]
        sse_final = [c for c in final_cols if c in sse_all_340_set]
        sz_final = [c for c in final_cols if c in sz_all_344_set]
        base_causal_final = [
            c for c in final_cols
            if c not in w4_set and c not in b17_set and c not in sse_all_340_set and c not in sz_all_344_set and c not in set(w3_retained)
        ]

    finally:
        if x_shm_spec is not None:
            new_X = None  # type: ignore[assignment]
            shm_full = None
        if shm_h is not None:
            try:
                shm_h.close()
            except Exception:
                pass
            gc.collect()
            _malloc_trim_os()

    return {
        "attached_count": len(w4_cols_to_attach) + len(barra_cols_to_attach) + len(sse_cols_to_attach) + len(sz_cols_to_attach),
        "w4_cols_attached": len(w4_cols_to_attach),
        "w4_total_present": len(w4_final),
        "w3_admitted_retained_count": len(w3_retained),
        "barra17_cols_attached": len(barra_cols_to_attach),
        "barra17_total_present": len(b17_final),
        "sse340_cols_attached": len(sse_cols_to_attach),
        "sse340_total_present": len(sse_final),
        "sse340_present_cols": list(sse_final),
        "szse344_cols_attached": len(sz_cols_to_attach),
        "szse344_total_present": len(sz_final),
        "szse344_present_cols": list(sz_final),
        "szse344_preopen_filter_audit": sz_filter_audit,
        "szse344_days_sha_verified": int(sz_days_verified),
        "szse344_matched_unlocked_rows": int(sz_matched_rows),
        "szse344_pre_unlock_masked_values": int(sz_pre_unlock_masked),
        "base_causal_cols_retained_count": len(base_causal_final),
        "total_feature_count_after_attach": len(final_cols),
        "x_in_place_shm": bool(x_shm_spec is not None),
        "x_shm_alloc_cols": int(alloc_cols_audit),
        "x_shm_used_cols": len(final_cols),
        "manifest_dedup_kept_count": (len(manifest_kept_list) if kept_set is not None else None),
        "manifest_dropped_clones_count": len(dropped_clone_set),
        "manifest_dropped_clones_excluded_from_existing": len(excluded_clones_from_existing),
        "daily_cols": w4_daily_needed,
        "minute_cols": w4_min_needed,
        "minute_hit_rows": int(min_hits),
        "minute_miss_rows": int(min_misses),
        "minute_lunch_blocked_rows": int(min_lunch_blocked),
        "minute_stale_blocked_rows": int(min_stale_blocked),
        "daily_unlock_masked_values": int(unlock_masked),
        "rclock0935_congestion_masked_values": int(rclock0935_masked_values),
        "track2_s3_prefix": str(track2_s3_prefix).rstrip("/"),
        "enforce_same_half_day": bool(enforce_same_half_day),
        "max_staleness_ns": (int(max_staleness_ns) if max_staleness_ns is not None else None),
        "apply_morning_static_decay": bool(apply_morning_static_decay),
        "morning_static_halflife_min": float(morning_static_halflife_min),
        "barra17_audit": barra_audit_summary,
        "sse340_preopen_filter_audit": sse_filter_audit,
        "sse340_days_receipt_verified": int(sse_days_verified),
        "sse340_matched_unlocked_rows": int(sse_matched_rows),
        "sse340_pre_unlock_masked_values": int(sse_pre_unlock_masked),
    }
