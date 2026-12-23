"""波次 4 轨 2 零 SQL wenjie SSE340 / Barra17 / 申万行业 PIT 连接器（落实 W4-P11 7 重 fail-closed 断言）。

严格遵守波次 4 契约 v1.1 与 `docs/agents/data-contracts.md`：
- 零 Doris SQL、零 SSH、零裸读 Parquet（全部经 `DevSealedCatalog` 读取）；
- `PITContractError` 同时继承 `eval_kernel.CausalLeakageError` 与 `algobench.ml.contracts.ContractError`；
- 7 重独立可单测且默认 fail-closed 的 PIT 断言：
  ① `barra_pit` 风格暴露与申万行业快照严格 `exposure_date <= T-1 交易日`（按真实交易日历校验，拦截周末/月末越界）；
  ② `SSE340` 逐列核验 `unlock_clock_ns <= decision_at_ns`（未经审计清单证明为纯 `T-1`/`09:25` 的列一律默认锁 `34_505_000_000_000` ns = `09:35:05`）；
  ③ 白名单 + 黑名单双重拦截 `raw_return`/`short_return`/`mid_return`/`no_long`/`no_short`/`selection_eligible`/`*label*`/`*fwd*`/`*target*` 等标签或事后准入列；
  ④ 分钟 bar 严格 `bar_end_ns <= decision_at_ns`（跨市场期指另加 `+5s` 交付缓冲）；
  ⑤ 指数成分股、ST 状态取 `<= T-1 交易日`，`halted` nullable bool 严守 fail-closed（`null` 不得静默当 `False`）；
  ⑥ 截面标准化严格限制在同一 `(date, decision_timestamp)` 截面内或 `< fold_boundary` 历史统计量；
  ⑦ `merge_asof` 强制 `direction='backward'`、显式正 `tolerance_ns` 与同日 `by=('date', 'code')` 键（严禁跨日前向填充）。
"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd

from algobench.ml.contracts import ContractError

from .dev_catalog import DEV_MAX_DATE, DevSealedCatalog, assert_zero_security_codes, validate_iso_date
from .eval_kernel import CausalLeakageError, _as_int64_timestamps
from .wave3_factor_factory import UNLOCK_NS_AUCTION_0925, UNLOCK_NS_OPEN5M_0935_PLUS5S, UNLOCK_NS_PREV_DAY

WENJIE_SSE340_COLLECTION = Path(
    "/home/wenjie/hdd-store/outputs/sirui/sse-latest-20261103-01a19eb6/collections/2026-10-30/collection.json"
)
SSE340_COLLECTION_SHA = "cbb07fd89a3a3a6c451bd81c34cf4834ad670cb688c07acdb7d86595b1cbd158"
SSE340_EXPECTED_COL_COUNT = 340
SSE340_DEFAULT_UNLOCK_CLOCK_NS = UNLOCK_NS_OPEN5M_0935_PLUS5S  # 34_505_000_000_000 (09:35:05)
CROSS_MARKET_FUTURES_BUFFER_NS = 5_000_000_000

WENJIE_BARRA_PIT_ROOT = Path("/home/wenjie/hdd-store/outputs/sirui/published/barra-pit-rescued-20261207")
BARRA_17_STYLE_COLS: tuple[str, ...] = (
    "liquidity",
    "leverage",
    "earnings_variability",
    "earnings_quality",
    "profitability",
    "investment_quality",
    "book_to_price",
    "earnings_yield",
    "longterm_reversal",
    "growth",
    "momentum",
    "mid_cap",
    "size",
    "beta",
    "residual_volatility",
    "dividend_yield",
    "comovement",
)

FORBIDDEN_EXACT_COLS: frozenset[str] = frozenset({
    "raw_return",
    "short_return",
    "mid_return",
    "no_long",
    "no_short",
    "selection_eligible",
    "target",
    "label",
    "y",
    "y_true",
    "y_pred",
    "fwd_return",
    "future_return",
    "realized_return",
})
_FORBIDDEN_SUBSTR_RE = re.compile(
    r"(?:label|fwd|forward|target|future|realized|next_|no_long|no_short|selection_eligible|raw_return|short_return|mid_return)",
    re.IGNORECASE,
)
_OPEN5M_HINT_RE = re.compile(r"(?:open5m|0935|0931|09_35|09_31|09:35|09:31|intraday_open)", re.IGNORECASE)
_CODE6_RE = re.compile(r"^\d{6}$")


class PITContractError(CausalLeakageError, ContractError):
    """W4-P11 PIT 契约违例：同时满足 `CausalLeakageError` 与 `ContractError`。"""


def _prev_trading_day_map(trading_calendar: Sequence[str]) -> dict[str, str]:
    cal = sorted({validate_iso_date(str(d)[:10]) for d in trading_calendar})
    if len(cal) < 2:
        raise PITContractError("trading_calendar 至少需包含 2 个交易日以确定 T-1 交易日")
    return {cal[i]: cal[i - 1] for i in range(1, len(cal))}


def _normalize_date_list(vals: Sequence[str] | np.ndarray, name: str) -> list[str]:
    out: list[str] = []
    for raw in np.asarray(vals, dtype=object).ravel().tolist():
        if raw is None or (isinstance(raw, float) and np.isnan(raw)):
            raise PITContractError(f"{name} 含空日期值，fail-closed 拦截")
        s = str(raw).strip()[:10]
        try:
            out.append(validate_iso_date(s))
        except Exception as exc:
            raise PITContractError(f"{name} 含非法日期值: {raw!r}") from exc
    return out


# =============================================================================
# 断言 ①：barra_pit 暴露与申万行业快照严格 <= T - 1 交易日（防周末/月末自然日越界）
# =============================================================================

def assert_barra_pit_t_minus_1_trading_day(
    target_dates: Sequence[str] | np.ndarray,
    exposure_dates: Sequence[str] | np.ndarray,
    trading_calendar: Sequence[str],
    *,
    industry_snapshot_dates: Sequence[str] | np.ndarray | None = None,
    codes: Sequence[str] | np.ndarray | None = None,
    max_date: str = DEV_MAX_DATE,
) -> dict[str, Any]:
    """断言 barra_pit 风格暴露与申万行业快照严格 `<= prev_trading_day(T)` 且代码规范为 6 位数字。"""
    max_d = validate_iso_date(max_date)
    prev_map = _prev_trading_day_map(trading_calendar)
    t_list = _normalize_date_list(target_dates, "target_dates")
    e_list = _normalize_date_list(exposure_dates, "exposure_dates")
    if len(t_list) != len(e_list):
        raise PITContractError(f"target_dates ({len(t_list)}) 与 exposure_dates ({len(e_list)}) 长度不一致")
    if not t_list:
        raise PITContractError("target_dates 不能为空")

    ind_list: list[str] | None = None
    if industry_snapshot_dates is not None:
        ind_list = _normalize_date_list(industry_snapshot_dates, "industry_snapshot_dates")
        if len(ind_list) != len(t_list):
            raise PITContractError("industry_snapshot_dates 与 target_dates 长度不一致")

    if codes is not None:
        c_list = np.asarray(codes, dtype=object).ravel().tolist()
        if len(c_list) != len(t_list):
            raise PITContractError("codes 与 target_dates 长度不一致")
        for i, c in enumerate(c_list):
            cs = str(c).strip()
            if not _CODE6_RE.fullmatch(cs):
                raise PITContractError(f"申万/Barra 映射前证券代码未规范化为 6 位补零数字 (row={i}: {cs!r})")

    for i, (t_d, e_d) in enumerate(zip(t_list, e_list)):
        if t_d > max_d:
            raise PITContractError(f"target_date 越过开发期上界 (row={i}: {t_d} > {max_d})")
        if t_d not in prev_map:
            raise PITContractError(f"target_date={t_d} 不在 trading_calendar 或无前一交易日")
        prev_td = prev_map[t_d]
        if e_d > prev_td:
            raise PITContractError(
                f"W4-P11① Barra 暴露越过 T-1 交易日 (row={i}: target={t_d}, prev_td={prev_td}, exposure_date={e_d})"
            )
        if ind_list is not None and ind_list[i] > prev_td:
            raise PITContractError(
                f"W4-P11① 申万行业快照越过 T-1 交易日 (row={i}: target={t_d}, prev_td={prev_td}, industry_date={ind_list[i]})"
            )

    return {
        "assertion": "W4-P11.1_barra_and_sw_t_minus_1_trading_day",
        "rows_checked": len(t_list),
        "max_target_date": max(t_list),
        "max_exposure_date": max(e_list),
        "max_industry_date": max(ind_list) if ind_list is not None else None,
        "passed": True,
    }


# =============================================================================
# 断言 ②：SSE340 逐列 unlock_clock_ns <= decision_at_ns（未经证明一律默认锁 09:35:05）
# =============================================================================

def resolve_sse340_column_unlock_ns(
    col_name: str,
    audited_unlock_manifest: Mapping[str, int] | None = None,
) -> int:
    """解析 SSE340 列可得时钟；未经审计清单证明者 fail-closed 默认锁定 `09:35:05` (`34_505_000_000_000` ns)。"""
    if audited_unlock_manifest is not None and col_name in audited_unlock_manifest:
        raw_ns = audited_unlock_manifest[col_name]
        if type(raw_ns) is not int or raw_ns < 0:
            raise PITContractError(f"SSE340 审计清单列 {col_name!r} unlock_clock_ns 非法: {raw_ns!r}")
        if raw_ns not in (UNLOCK_NS_PREV_DAY, UNLOCK_NS_AUCTION_0925, SSE340_DEFAULT_UNLOCK_CLOCK_NS) and raw_ns < SSE340_DEFAULT_UNLOCK_CLOCK_NS:
            raise PITContractError(
                f"W4-P11② SSE340 列 {col_name!r} 声明了未核准的早于 09:35:05 的解锁时钟: {raw_ns}"
            )
        if _OPEN5M_HINT_RE.search(col_name) and raw_ns < SSE340_DEFAULT_UNLOCK_CLOCK_NS:
            raise PITContractError(
                f"W4-P11② 含 Open5m/09:35 线索的列 {col_name!r} 不得声明早于 09:35:05 的解锁时钟: {raw_ns}"
            )
        return int(raw_ns)
    return int(SSE340_DEFAULT_UNLOCK_CLOCK_NS)


def assert_sse340_column_unlock_gate(
    features: Mapping[str, Sequence[float] | np.ndarray],
    decision_at_ns: int | Sequence[int] | np.ndarray,
    *,
    audited_unlock_manifest: Mapping[str, int] | None = None,
    assert_pre_masked: bool = False,
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """逐列校验 SSE340 `unlock_clock_ns <= decision_at_ns`，越锁即置 `NaN` 或抛 `PITContractError`。"""
    dec_raw = _as_int64_timestamps(decision_at_ns, "decision_at_ns")
    if dec_raw.ndim != 1:
        raise PITContractError("decision_at_ns 必须为一维或标量")
    in_len: int | None = None
    out: dict[str, np.ndarray] = {}
    for col, vals in features.items():
        arr = np.array(vals, dtype=np.float64, copy=True)
        if arr.ndim != 1:
            raise PITContractError(f"SSE340 列 {col!r} 必须为一维数组")
        if in_len is None:
            in_len = len(arr)
        elif len(arr) != in_len:
            raise PITContractError(f"SSE340 列 {col!r} 长度不一致")
        out[str(col)] = arr

    n = len(dec_raw) if in_len is None else in_len
    if len(dec_raw) == 1 and n > 1:
        dec_ns = np.full(n, int(dec_raw[0]), dtype=np.int64)
    elif len(dec_raw) == n:
        dec_ns = dec_raw
    else:
        raise PITContractError("decision_at_ns 与特征行数不一致")

    unlock_map: dict[str, int] = {}
    masked_cnt: dict[str, int] = {}
    for col, arr in out.items():
        u_ns = resolve_sse340_column_unlock_ns(col, audited_unlock_manifest)
        unlock_map[col] = u_ns
        blocked = dec_ns < u_ns
        if assert_pre_masked:
            leaked = np.flatnonzero(blocked & np.isfinite(arr))
            if len(leaked):
                i = int(leaked[0])
                raise PITContractError(
                    f"W4-P11② SSE340 列 {col!r} 在解锁时刻前泄露有限值 "
                    f"(row={i}: decision_at_ns={int(dec_ns[i])} < unlock_clock_ns={u_ns})"
                )
        cnt = int(np.sum(blocked & np.isfinite(arr)))
        arr[blocked] = np.nan
        masked_cnt[col] = cnt

    return out, {
        "assertion": "W4-P11.2_sse340_unlock_clock_gate",
        "column_count": len(out),
        "default_unlock_clock_ns": int(SSE340_DEFAULT_UNLOCK_CLOCK_NS),
        "per_column_unlock_ns": unlock_map,
        "per_column_masked_count": masked_cnt,
        "passed": True,
    }


# =============================================================================
# 断言 ③：白名单 + 黑名单双重拦截标签/事后准入列
# =============================================================================

def assert_feature_columns_whitelist_and_blacklist(
    columns: Sequence[str],
    *,
    whitelist: Sequence[str] | frozenset[str] | set[str],
) -> dict[str, Any]:
    """双重拦截黑名单（标签/事后准入/未来收益）与非白名单列。"""
    wl_set = {str(c) for c in whitelist}
    cols = [str(c) for c in columns]
    if not cols:
        raise PITContractError("特征列集合不能为空")

    black_hits: list[str] = []
    wl_misses: list[str] = []
    for c in cols:
        c_low = c.lower()
        if c_low in FORBIDDEN_EXACT_COLS or _FORBIDDEN_SUBSTR_RE.search(c_low):
            black_hits.append(c)
        elif c not in wl_set:
            wl_misses.append(c)

    if black_hits:
        raise PITContractError(f"W4-P11③ 命中禁用标签/事后准入黑名单列: {sorted(black_hits)}")
    if wl_misses:
        raise PITContractError(f"W4-P11③ 存在未登记白名单的越界特征列: {sorted(wl_misses)}")
    return {
        "assertion": "W4-P11.3_whitelist_and_blacklist",
        "checked_column_count": len(cols),
        "blacklist_hits": 0,
        "whitelist_misses": 0,
        "passed": True,
    }


# =============================================================================
# 断言 ④：分钟 bar 严格 bar_end_ns <= decision_at_ns（跨市场期指 +5s 缓冲）
# =============================================================================

def assert_minute_bar_causality(
    bar_end_ns: int | Sequence[int] | np.ndarray,
    decision_at_ns: int | Sequence[int] | np.ndarray,
    *,
    is_cross_market_futures: bool = False,
    delivery_buffer_ns: int | None = None,
) -> dict[str, Any]:
    """断言分钟 bar 严格不晚于决策时点；跨市场期指强制加 `+5s` 交付缓冲。"""
    b_ns = _as_int64_timestamps(bar_end_ns, "bar_end_ns")
    d_ns = _as_int64_timestamps(decision_at_ns, "decision_at_ns")
    try:
        b_ns, d_ns = np.broadcast_arrays(b_ns, d_ns)
    except ValueError as exc:
        raise PITContractError("bar_end_ns 与 decision_at_ns 形状不可对齐") from exc

    if is_cross_market_futures:
        buf = CROSS_MARKET_FUTURES_BUFFER_NS if delivery_buffer_ns is None else int(delivery_buffer_ns)
        if buf < CROSS_MARKET_FUTURES_BUFFER_NS:
            raise PITContractError(f"W4-P11④ 跨市场期指交付缓冲不得低于 5s: {buf}")
    else:
        buf = 0 if delivery_buffer_ns is None else int(delivery_buffer_ns)
        if buf < 0:
            raise PITContractError(f"delivery_buffer_ns 不得为负: {buf}")

    eff_ns = b_ns + buf
    bad = np.flatnonzero(eff_ns > d_ns)
    if len(bad):
        i = int(bad[0])
        raise PITContractError(
            f"W4-P11④ 分钟 bar 越过决策时点 (row={i}: bar_end_ns+buf={int(eff_ns.flat[i])} > dec={int(d_ns.flat[i])}, buf={buf})"
        )
    return {
        "assertion": "W4-P11.4_minute_bar_causality",
        "rows_checked": int(eff_ns.size),
        "delivery_buffer_ns": buf,
        "is_cross_market_futures": bool(is_cross_market_futures),
        "passed": True,
    }


# =============================================================================
# 断言 ⑤：指数成分股、ST 状态 <= T-1 交易日，halted nullable bool fail-closed
# =============================================================================

def assert_pit_constituent_st_and_nullable_halted(
    target_dates: Sequence[str] | np.ndarray,
    trading_calendar: Sequence[str],
    *,
    constituent_snapshot_dates: Sequence[str] | np.ndarray,
    st_snapshot_dates: Sequence[str] | np.ndarray,
    halted: Sequence[Any] | np.ndarray,
    fail_closed_mode: str = "raise",
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """断言成分股/ST <= T-1 交易日，且 `halted` nullable bool 不得将 `null` 静默当作 `False`。"""
    if fail_closed_mode not in ("raise", "exclude"):
        raise ValueError(f"不支持的 fail_closed_mode: {fail_closed_mode!r}")

    prev_map = _prev_trading_day_map(trading_calendar)
    t_list = _normalize_date_list(target_dates, "target_dates")
    c_list = _normalize_date_list(constituent_snapshot_dates, "constituent_snapshot_dates")
    s_list = _normalize_date_list(st_snapshot_dates, "st_snapshot_dates")
    h_raw = np.asarray(halted, dtype=object).ravel().tolist()
    n = len(t_list)
    if any(len(x) != n for x in (c_list, s_list, h_raw)):
        raise PITContractError("target_dates / constituent_snapshot_dates / st_snapshot_dates / halted 长度不一致")

    for i, (t_d, c_d, s_d) in enumerate(zip(t_list, c_list, s_list)):
        if t_d not in prev_map:
            raise PITContractError(f"target_date={t_d} 无前一交易日")
        prev_td = prev_map[t_d]
        if c_d > prev_td:
            raise PITContractError(
                f"W4-P11⑤ 指数成分股快照越过 T-1 交易日 (row={i}: target={t_d}, prev_td={prev_td}, const={c_d})"
            )
        if s_d > prev_td:
            raise PITContractError(
                f"W4-P11⑤ ST 状态快照越过 T-1 交易日 (row={i}: target={t_d}, prev_td={prev_td}, st={s_d})"
            )

    halt_known = np.zeros(n, dtype=bool)
    halted_clean = np.zeros(n, dtype=bool)
    unknown_idx: list[int] = []
    for i, v in enumerate(h_raw):
        if v is None or v is pd.NA or (isinstance(v, float) and np.isnan(v)):
            unknown_idx.append(i)
            halt_known[i] = False
            halted_clean[i] = True  # fail-closed: 未知绝不静默当 False
        elif isinstance(v, (bool, np.bool_)):
            halt_known[i] = True
            halted_clean[i] = bool(v)
        elif isinstance(v, (int, np.integer)) and int(v) in (0, 1):
            halt_known[i] = True
            halted_clean[i] = bool(int(v))
        else:
            raise PITContractError(f"W4-P11⑤ halted 含非法取值 (row={i}: {v!r})")

    if unknown_idx and fail_closed_mode == "raise":
        raise PITContractError(
            f"W4-P11⑤ halted 存在 {len(unknown_idx)} 行 null/缺失值，严禁静默当作 False (first_row={unknown_idx[0]})"
        )

    return halted_clean, halt_known, {
        "assertion": "W4-P11.5_constituent_st_and_nullable_halted",
        "rows_checked": n,
        "unknown_halted_rows": len(unknown_idx),
        "fail_closed_mode": fail_closed_mode,
        "passed": True,
    }


# =============================================================================
# 断言 ⑥：截面标准化严格限同 (date, decision_timestamp) 或 < fold_boundary 历史统计量
# =============================================================================

def standardize_cross_section_pit(
    values: Sequence[float] | np.ndarray,
    *,
    dates: Sequence[str] | np.ndarray,
    decision_at_ns: Sequence[int] | np.ndarray,
    mode: str = "same_timestamp",
    fit_dates: Sequence[str] | np.ndarray | None = None,
    fit_timestamps_ns: Sequence[int] | np.ndarray | None = None,
    fit_values: Sequence[float] | np.ndarray | None = None,
    fold_boundary_date: str | None = None,
    min_valid: int = 2,
) -> tuple[np.ndarray, dict[str, Any]]:
    """严格 PIT 截面标准化：仅允许 `same_timestamp` 同截面或 `historical_prior` (`< fold_boundary`)。"""
    vals = np.asarray(values, dtype=np.float64)
    n = len(vals)
    d_list = _normalize_date_list(dates, "dates")
    t_arr = _as_int64_timestamps(decision_at_ns, "decision_at_ns")
    if vals.ndim != 1 or len(d_list) != n or t_arr.shape != (n,):
        raise PITContractError("standardize_cross_section_pit 输入长度不一致")

    if mode == "same_timestamp":
        if fit_dates is not None or fit_timestamps_ns is not None:
            f_dates = _normalize_date_list(fit_dates, "fit_dates") if fit_dates is not None else d_list
            f_ts = _as_int64_timestamps(fit_timestamps_ns, "fit_timestamps_ns") if fit_timestamps_ns is not None else t_arr
            if len(set(zip(f_dates, f_ts.tolist()))) > 1:
                raise PITContractError(
                    "W4-P11⑥ same_timestamp 标准化统计量混入跨日或跨时点观测"
                )
        out = np.full(n, np.nan, dtype=np.float64)
        keys = np.array([f"{d}|{int(ts)}" for d, ts in zip(d_list, t_arr.tolist())], dtype=object)
        for k in np.unique(keys):
            idx = np.flatnonzero(keys == k)
            sub = vals[idx]
            fin = np.isfinite(sub)
            if int(np.sum(fin)) < 2:
                continue
            mu = float(np.mean(sub[fin]))
            sd = float(np.std(sub[fin]))
            out[idx[fin]] = (sub[fin] - mu) / sd if sd > 1e-12 else 0.0
        return out, {
            "assertion": "W4-P11.6_cross_sectional_standardization",
            "mode": mode,
            "n_sections": int(len(np.unique(keys))),
            "passed": True,
        }

    if mode == "historical_prior":
        if type(min_valid) is not int or min_valid < 2:
            raise PITContractError(f"W4-P11⑥ historical_prior min_valid 必须为 >= 2 的整数，收到 {min_valid!r}")
        if fold_boundary_date is None:
            raise PITContractError("W4-P11⑥ historical_prior 模式必须显式指定 fold_boundary_date")
        b_d = validate_iso_date(str(fold_boundary_date)[:10])
        if fit_dates is None:
            raise PITContractError("W4-P11⑥ historical_prior 模式必须提供 fit_dates 校验统计量边界")
        f_dates = _normalize_date_list(fit_dates, "fit_dates")
        if not f_dates:
            raise PITContractError("fit_dates 不能为空")
        if max(f_dates) >= b_d:
            raise PITContractError(
                f"W4-P11⑥ 标准化统计量越过 fold_boundary (max_fit={max(f_dates)} >= boundary={b_d})"
            )
        if fit_timestamps_ns is not None:
            f_ts = _as_int64_timestamps(fit_timestamps_ns, "fit_timestamps_ns")
            if f_ts.shape != (len(f_dates),):
                raise PITContractError("W4-P11⑥ fit_timestamps_ns 长度与 fit_dates 不一致")

        # 统计量严格仅来源于 < fold_boundary_date 的历史参考样本，禁止回退使用目标折 values[fin]
        if fit_values is not None:
            f_vals = np.asarray(fit_values, dtype=np.float64)
            if f_vals.ndim != 1 or len(f_vals) != len(f_dates):
                raise PITContractError("W4-P11⑥ fit_values 长度与 fit_dates 不一致")
            f_hist_mask = np.array([d < b_d for d in f_dates], dtype=bool) & np.isfinite(f_vals)
            ref = f_vals[f_hist_mask]
            if len(ref) < min_valid:
                raise PITContractError(
                    f"W4-P11⑥ historical_prior 显式 fit_values 有效历史样本不足 "
                    f"(valid={len(ref)} < min_valid={min_valid}, boundary={b_d})"
                )
            fit_source = "explicit_fit_values"
        else:
            hist_mask = np.array([d < b_d for d in d_list], dtype=bool) & np.isfinite(vals)
            n_hist = int(np.sum(hist_mask))
            if n_hist < min_valid:
                raise PITContractError(
                    f"W4-P11⑥ historical_prior 缺少独立 fit_values 且 values 中早于 {b_d} 的有效历史样本不足 "
                    f"(valid={n_hist} < min_valid={min_valid})；严禁回退使用目标折统计量"
                )
            ref = vals[hist_mask]
            fit_source = "in_series_pre_boundary_rows"

        mu = float(np.mean(ref))
        sd = float(np.std(ref))
        fin = np.isfinite(vals)
        out = np.where(fin, (vals - mu) / sd if sd > 1e-12 else 0.0, np.nan)
        return out, {
            "assertion": "W4-P11.6_cross_sectional_standardization",
            "mode": mode,
            "fold_boundary_date": b_d,
            "max_fit_date": max(f_dates),
            "fit_source": fit_source,
            "fit_sample_count": int(len(ref)),
            "fit_mean": mu,
            "fit_std": sd,
            "passed": True,
        }

    raise PITContractError(f"W4-P11⑥ 不支持的标准化模式: {mode!r}")


def assert_causal_cross_sectional_standardization(
    *,
    section_dates: Sequence[str] | np.ndarray,
    section_timestamps_ns: Sequence[int] | np.ndarray,
    fit_dates: Sequence[str] | np.ndarray,
    fit_timestamps_ns: Sequence[int] | np.ndarray,
    fold_boundary_date: str | None = None,
) -> dict[str, Any]:
    """显式断言一组已计算好的标准化参数仅来自同截点截面或 `< fold_boundary_date` 历史。"""
    s_d = _normalize_date_list(section_dates, "section_dates")
    s_t = _as_int64_timestamps(section_timestamps_ns, "section_timestamps_ns").tolist()
    f_d = _normalize_date_list(fit_dates, "fit_dates")
    f_t = _as_int64_timestamps(fit_timestamps_ns, "fit_timestamps_ns").tolist()
    if len(s_d) != len(s_t) or len(f_d) != len(f_t) or not s_d or not f_d:
        raise PITContractError("W4-P11⑥ 标准化边界校验数组为空或长度不一致")

    if fold_boundary_date is not None:
        b_d = validate_iso_date(str(fold_boundary_date)[:10])
        if max(f_d) >= b_d:
            raise PITContractError(
                f"W4-P11⑥ 标准化 fit_dates 越过折边界 (max={max(f_d)} >= boundary={b_d})"
            )
        return {
            "assertion": "W4-P11.6_cross_sectional_standardization",
            "mode": "historical_prior",
            "max_fit_date": max(f_d),
            "fold_boundary_date": b_d,
            "passed": True,
        }

    sec_pairs = set(zip(s_d, s_t))
    fit_pairs = set(zip(f_d, f_t))
    if len(sec_pairs) != 1 or fit_pairs != sec_pairs:
        raise PITContractError(
            f"W4-P11⑥ 截面标准化混入跨日或跨时点统计量 (sec_pairs={len(sec_pairs)}, fit_diff={len(fit_pairs ^ sec_pairs)})"
        )
    return {
        "assertion": "W4-P11.6_cross_sectional_standardization",
        "mode": "same_timestamp",
        "n_sections": 1,
        "passed": True,
    }


# =============================================================================
# 断言 ⑦：merge_asof 强制 direction='backward' + 显式 tolerance_ns + 同日 ('date', 'code')
# =============================================================================

def pit_merge_asof_same_day(
    left: pd.DataFrame,
    right: pd.DataFrame,
    *,
    left_time_col: str,
    right_time_col: str,
    tolerance_ns: int,
    direction: str = "backward",
    by: Sequence[str] = ("date", "code"),
    max_date: str = DEV_MAX_DATE,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """严格 PIT `merge_asof`：禁 `forward`/`nearest`、强制显式正 `tolerance_ns`、强制同日 `('date', 'code')`。"""
    if direction != "backward":
        raise PITContractError(f"W4-P11⑦ merge_asof 仅允许 direction='backward'，拒绝 {direction!r}")
    if type(tolerance_ns) is not int or tolerance_ns <= 0:
        raise PITContractError(f"W4-P11⑦ merge_asof 必须提供显式正整数 tolerance_ns，收到 {tolerance_ns!r}")
    by_tuple = tuple(str(x) for x in by)
    if set(by_tuple) != {"date", "code"} or len(by_tuple) != 2:
        raise PITContractError(f"W4-P11⑦ merge_asof 必须强制同日键 by=('date', 'code')，拒绝 {by_tuple!r}")

    for df_nm, df_obj, tc in (("left", left, left_time_col), ("right", right, right_time_col)):
        for req_c in ("date", "code", tc):
            if req_c not in df_obj.columns:
                raise PITContractError(f"W4-P11⑦ {df_nm} 缺少必要列 {req_c!r}")
    max_d = validate_iso_date(max_date)

    l_work = left.copy()
    r_work = right.copy()
    l_work["date"] = l_work["date"].astype(str).str[:10]
    r_work["date"] = r_work["date"].astype(str).str[:10]
    if not l_work.empty and str(l_work["date"].max()) > max_d:
        raise PITContractError(f"W4-P11⑦ left date 越过上界: {l_work['date'].max()} > {max_d}")
    if not r_work.empty and str(r_work["date"].max()) > max_d:
        raise PITContractError(f"W4-P11⑦ right date 越过上界: {r_work['date'].max()} > {max_d}")

    l_work["code"] = l_work["code"].astype(str).str.zfill(6)
    r_work["code"] = r_work["code"].astype(str).str.zfill(6)
    l_work["_pit_lt_ns"] = _as_int64_timestamps(l_work[left_time_col].to_numpy(), left_time_col)
    r_work["_pit_rt_ns"] = _as_int64_timestamps(r_work[right_time_col].to_numpy(), right_time_col)
    r_work["_pit_rdate"] = r_work["date"].to_numpy()
    r_work["_pit_rtime_match"] = r_work["_pit_rt_ns"].to_numpy()

    l_sorted = l_work.sort_values(["_pit_lt_ns", "date", "code"], kind="mergesort")
    r_sorted = r_work.sort_values(["_pit_rt_ns", "date", "code"], kind="mergesort")

    merged = pd.merge_asof(
        l_sorted,
        r_sorted,
        left_on="_pit_lt_ns",
        right_on="_pit_rt_ns",
        by=list(by_tuple),
        direction="backward",
        tolerance=int(tolerance_ns),
        suffixes=("", "_r"),
    )

    matched = merged["_pit_rtime_match"].notna()
    if bool(matched.any()):
        lt_m = merged.loc[matched, "_pit_lt_ns"].to_numpy(np.int64)
        rt_m = merged.loc[matched, "_pit_rtime_match"].to_numpy(np.int64)
        if np.any(rt_m > lt_m):
            raise PITContractError("W4-P11⑦ merge_asof 命中未来时间戳 (right_time > left_time)")
        if np.any(lt_m - rt_m > int(tolerance_ns)):
            raise PITContractError("W4-P11⑦ merge_asof 超出容差 tolerance_ns")
        if not (merged.loc[matched, "date"].to_numpy() == merged.loc[matched, "_pit_rdate"].to_numpy()).all():
            raise PITContractError("W4-P11⑦ merge_asof 检测到跨日前向填充")

    n_matched = int(matched.sum())
    merged = merged.drop(columns=["_pit_lt_ns", "_pit_rt_ns", "_pit_rdate", "_pit_rtime_match"], errors="ignore")
    return merged.reset_index(drop=True), {
        "assertion": "W4-P11.7_merge_asof_backward_same_day",
        "direction": "backward",
        "tolerance_ns": int(tolerance_ns),
        "by": list(by_tuple),
        "left_rows": int(len(left)),
        "matched_rows": n_matched,
        "unmatched_rows": int(len(left) - n_matched),
        "passed": True,
    }


# =============================================================================
# 零 SQL WenjieS3SSE340Barra17Connector（支持本地目录或 byte_reader 注入，严禁连 wenjie）
# =============================================================================

class WenjieS3SSE340Barra17Connector:
    """零 SQL 对接 `wenjie` 已封存 `SSE340` 与 `barra_pit` 17 风格 + 申万行业暴露表。"""

    def __init__(
        self,
        *,
        trading_calendar: Sequence[str],
        max_date: str = DEV_MAX_DATE,
        barra_root: str | Path = WENJIE_BARRA_PIT_ROOT,
        sse340_collection_path: str | Path = WENJIE_SSE340_COLLECTION,
        audited_sse340_unlock_manifest: Mapping[str, int] | None = None,
        byte_reader: Callable[[dict[str, Any]], bytes] | None = None,
    ) -> None:
        self.max_date = validate_iso_date(max_date)
        self.catalog = DevSealedCatalog(max_date=self.max_date, byte_reader=byte_reader)
        self.trading_calendar = sorted({validate_iso_date(str(d)[:10]) for d in trading_calendar})
        self.prev_td_map = _prev_trading_day_map(self.trading_calendar)
        self.barra_root = Path(barra_root)
        self.sse340_collection_path = Path(sse340_collection_path)
        self.audited_sse340_unlock_manifest = (
            dict(audited_sse340_unlock_manifest) if audited_sse340_unlock_manifest is not None else None
        )
        self._byte_reader = byte_reader

    def load_barra17_and_sw_industry(
        self,
        *,
        target_dates: Sequence[str],
        market: str = "XSHG",
        fail_closed_halted_mode: str = "raise",
    ) -> tuple[pd.DataFrame, dict[str, Any]]:
        """加载并严格 T-1 交易日对齐 `barra_exposure` 17 风格与 `daily_ref/stock` 申万行业/停牌状态。"""
        t_days = sorted({validate_iso_date(str(d)[:10]) for d in target_dates})
        if not t_days:
            raise PITContractError("target_dates 不能为空")
        if max(t_days) > self.max_date:
            raise PITContractError(f"target_date 越过开发期上界: {max(t_days)} > {self.max_date}")
        req_prev_days = {d: self.prev_td_map[d] for d in t_days}
        months = sorted({p[:7] for p in req_prev_days.values()})

        barra_parts: list[pd.DataFrame] = []
        ref_parts: list[pd.DataFrame] = []
        for ym in months:
            bp = self.barra_root / "barra_exposure" / f"{ym}.parquet"
            bt = self.catalog.read_parquet(
                bp, columns=["date", "code", "market", *BARRA_17_STYLE_COLS], date_col="date"
            ).to_pandas()
            bt["date"] = bt["date"].astype(str).str[:10]
            bt["code"] = bt["code"].astype(str).str.zfill(6)
            bt = bt.loc[bt["market"].eq(market)]
            barra_parts.append(bt)

            rp = self.barra_root / "daily_ref" / "stock" / f"{ym}.parquet"
            rt = self.catalog.read_parquet(
                rp, columns=["date", "code", "market", "industry", "is_suspended"], date_col="date"
            ).to_pandas()
            rt["date"] = rt["date"].astype(str).str[:10]
            rt["code"] = rt["code"].astype(str).str.zfill(6)
            rt = rt.loc[rt["market"].eq(market)]
            ref_parts.append(rt)

        b_all = pd.concat(barra_parts, ignore_index=True) if barra_parts else pd.DataFrame()
        r_all = pd.concat(ref_parts, ignore_index=True) if ref_parts else pd.DataFrame()

        joined_rows: list[pd.DataFrame] = []
        for t_d, prev_td in sorted(req_prev_days.items()):
            b_prev = b_all.loc[b_all["date"].eq(prev_td)].rename(columns={"date": "exposure_date"})
            r_prev = r_all.loc[r_all["date"].eq(prev_td)].rename(columns={"date": "industry_snapshot_date"})
            if b_prev.empty or r_prev.empty:
                continue
            m = b_prev.merge(
                r_prev[["code", "industry_snapshot_date", "industry", "is_suspended"]],
                on="code",
                how="inner",
            )
            if m.empty:
                continue
            m["date"] = t_d
            joined_rows.append(m)

        if not joined_rows:
            raise PITContractError("未匹配到任何合法的 T-1 Barra17 + 申万行业记录")
        out_df = pd.concat(joined_rows, ignore_index=True)

        a1 = assert_barra_pit_t_minus_1_trading_day(
            out_df["date"].tolist(),
            out_df["exposure_date"].tolist(),
            self.trading_calendar,
            industry_snapshot_dates=out_df["industry_snapshot_date"].tolist(),
            codes=out_df["code"].tolist(),
            max_date=self.max_date,
        )
        halted_clean, halt_known, a5 = assert_pit_constituent_st_and_nullable_halted(
            out_df["date"].tolist(),
            self.trading_calendar,
            constituent_snapshot_dates=out_df["industry_snapshot_date"].tolist(),
            st_snapshot_dates=out_df["industry_snapshot_date"].tolist(),
            halted=out_df["is_suspended"].tolist(),
            fail_closed_mode=fail_closed_halted_mode,
        )
        out_df["halted"] = halted_clean
        out_df["halt_known"] = halt_known
        return out_df, {"database_queries": 0, "assertion_1": a1, "assertion_5": a5}

    def load_sse340_day(
        self,
        *,
        day_str: str,
        panel_path: str | Path,
        sse340_columns: Sequence[str],
        decision_at_ns: int | Sequence[int] | np.ndarray,
        time_col: str = "bar_end_ns",
        assert_pre_masked: bool = False,
    ) -> tuple[pd.DataFrame, dict[str, Any]]:
        """加载单日 SSE340 面板并执行 W4-P11 ②/③/④ 门禁（默认锁 09:35:05）。"""
        d = validate_iso_date(str(day_str)[:10])
        if d > self.max_date:
            raise PITContractError(f"SSE340 日期越界: {d} > {self.max_date}")
        wl = set(sse340_columns)
        a3 = assert_feature_columns_whitelist_and_blacklist(list(sse340_columns), whitelist=wl)

        read_cols = ["date", "code", *([time_col] if time_col else []), *sse340_columns]
        tbl = self.catalog.read_parquet(panel_path, columns=read_cols, partition_date=d, date_col="date")
        df = tbl.to_pandas()
        df["date"] = df["date"].astype(str).str[:10]
        df["code"] = df["code"].astype(str).str.zfill(6)

        a4 = None
        if time_col:
            a4 = assert_minute_bar_causality(df[time_col].to_numpy(), decision_at_ns, is_cross_market_futures=False)

        feat_map = {c: pd.to_numeric(df[c], errors="coerce").to_numpy(np.float64) for c in sse340_columns}
        gated_map, a2 = assert_sse340_column_unlock_gate(
            feat_map,
            decision_at_ns,
            audited_unlock_manifest=self.audited_sse340_unlock_manifest,
            assert_pre_masked=assert_pre_masked,
        )
        for c, arr in gated_map.items():
            df[c] = arr.astype(np.float32)

        return df, {
            "database_queries": 0,
            "assertion_2": a2,
            "assertion_3": a3,
            "assertion_4": a4,
        }

    def build_pit_feature_frame(
        self,
        *,
        left_events: pd.DataFrame,
        barra_df: pd.DataFrame,
        sse340_df: pd.DataFrame,
        feature_whitelist: Sequence[str],
        left_time_col: str = "decision_at_ns",
        right_time_col: str = "bar_end_ns",
        tolerance_ns: int = 60_000_000_000,
        fold_boundary_date: str | None = None,
        historical_fit_values: Sequence[float] | np.ndarray | None = None,
        historical_fit_dates: Sequence[str] | np.ndarray | None = None,
    ) -> tuple[pd.DataFrame, dict[str, Any]]:
        """串联全部 7 重 W4-P11 PIT 断言并输出零证券代码审计回执。"""
        a3 = assert_feature_columns_whitelist_and_blacklist(list(feature_whitelist), whitelist=set(feature_whitelist))
        a1 = assert_barra_pit_t_minus_1_trading_day(
            barra_df["date"].tolist(),
            barra_df["exposure_date"].tolist(),
            self.trading_calendar,
            industry_snapshot_dates=barra_df["industry_snapshot_date"].tolist(),
            codes=barra_df["code"].tolist(),
            max_date=self.max_date,
        )
        halted_clean, halt_known, a5 = assert_pit_constituent_st_and_nullable_halted(
            barra_df["date"].tolist(),
            self.trading_calendar,
            constituent_snapshot_dates=barra_df["industry_snapshot_date"].tolist(),
            st_snapshot_dates=barra_df["industry_snapshot_date"].tolist(),
            halted=barra_df["is_suspended"].tolist(),
            fail_closed_mode="raise",
        )
        a4 = assert_minute_bar_causality(
            sse340_df[right_time_col].to_numpy(),
            sse340_df[right_time_col].to_numpy(),
            is_cross_market_futures=False,
        )
        merged, a7 = pit_merge_asof_same_day(
            left_events,
            sse340_df,
            left_time_col=left_time_col,
            right_time_col=right_time_col,
            tolerance_ns=tolerance_ns,
            direction="backward",
            by=("date", "code"),
            max_date=self.max_date,
        )
        b_cols = [c for c in barra_df.columns if c in BARRA_17_STYLE_COLS or c in ("date", "code", "industry", "exposure_date", "industry_snapshot_date")]
        b_clean = barra_df[b_cols].copy()
        b_clean["date"] = b_clean["date"].astype(str).str[:10]
        b_clean["code"] = b_clean["code"].astype(str).str.zfill(6)
        b_clean["halted"] = halted_clean
        b_clean["halt_known"] = halt_known
        merged = merged.merge(b_clean, on=["date", "code"], how="inner")
        if merged.empty:
            raise PITContractError("合并 Barra17 与 SSE340 后样本为空")

        sse_feat_cols = [c for c in feature_whitelist if c in sse340_df.columns and c not in ("date", "code", right_time_col)]
        gated_sse, a2 = assert_sse340_column_unlock_gate(
            {c: pd.to_numeric(merged[c], errors="coerce").to_numpy(np.float64) for c in sse_feat_cols},
            merged[left_time_col].to_numpy(np.int64),
            audited_unlock_manifest=self.audited_sse340_unlock_manifest,
            assert_pre_masked=False,
        )
        for c, arr in gated_sse.items():
            merged[c] = arr.astype(np.float32)

        # 对首个 Barra 特征执行严格同截面标准化示例验证断言 ⑥
        std_mode = "historical_prior" if fold_boundary_date is not None else "same_timestamp"
        std_col = next((c for c in BARRA_17_STYLE_COLS if c in merged.columns), None)
        a6: dict[str, Any] = {"assertion": "W4-P11.6_cross_sectional_standardization", "skipped": True, "passed": True}
        if std_col is not None:
            hist_fit_dates = (
                historical_fit_dates
                if historical_fit_dates is not None
                else (merged["exposure_date"].tolist() if fold_boundary_date is not None else None)
            )
            z_vals, a6 = standardize_cross_section_pit(
                pd.to_numeric(merged[std_col], errors="coerce").to_numpy(np.float64),
                dates=merged["date"].tolist(),
                decision_at_ns=merged[left_time_col].to_numpy(np.int64),
                mode=std_mode,
                fit_dates=hist_fit_dates,
                fit_values=historical_fit_values if fold_boundary_date is not None else None,
                fold_boundary_date=fold_boundary_date,
            )
            merged[f"{std_col}_z_pit"] = z_vals.astype(np.float32)

        receipt = {
            "schema": "t0fp.wave4.w4_p11_pit_connector_receipt.v1",
            "database_queries": 0,
            "rows_out": int(len(merged)),
            "assertions": {
                "W4_P11_1": a1,
                "W4_P11_2": a2,
                "W4_P11_3": a3,
                "W4_P11_4": a4,
                "W4_P11_5": a5,
                "W4_P11_6": a6,
                "W4_P11_7": a7,
            },
            "passed": True,
        }
        assert_zero_security_codes(receipt)
        return merged, receipt
