"""波次 3 轨 B（P6）：2~10 万元分档拆单冲击曲线、四重容量封顶与整手拒单监控。

核心契约：
1. 严格适配冻结 Stage0 `book.json` 的真实 20 组（4 板块 × {csi300, csi500, csi1000, csi2000, other}）
   与 `q_yuan = [50k, 100k, 200k, 500k, 1000k]`，对 20k/30k 在 `(0 -> half_spread)` 与 `(50k -> impact_50k)`
   之间做单调分段线性插值，修复高档位幸存者偏差导致的非单调反转，并守住 `0.5 * tick_size / pre_mid * 1e4` 地板；
2. 完成 7 大股票池切片到 20 组的精确映射（CSI1800 -> 原生 csi500/csi1000 或合并池；NON_INDEX_LIQUID -> other；
   CUSTOM_VOL_DEPTH_TOP_BASKET -> 成分股原生池或全 5 池合并）；
3. 严格按 `events.json` 的 `trade.latency.0..22` / `clock.json` 的 `clock.latency.0..22` 直方图频数计算时延分位数，
   严禁对 23 档桶边界数组直接求 `np.percentile`；缺独立 R-clock 时强制回退保守正值 `>= 50ms`；
4. 实现波次 3 四重封顶拆单公式与整手合规取整，支持 `sliced_20k_30k`（min_notional=10_000）与
   `legacy_100k_parity`（min_notional=20_000）双模式对照，按 `pool_slice × 5 档股价桶` 统计 `lot_reject_rate`。
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from research.t0_eval_fixture.dev_catalog import assert_zero_security_codes
from research.t0_eval_fixture.eval_kernel import (
    CHINEXT_LIMIT_MAX_SHARES,
    MAIN_LIMIT_MAX_SHARES,
    MAIN_LOT_SHARES,
    SIDES,
    STAR_LIMIT_MAX_SHARES,
    STAR_MIN_SHARES,
    T1StockInventory,
)
from research.t0_eval_fixture.execution import DAY, FEE_BP
from research.t0_track_b.panel_v2_schema import DECISION_CUTOFFS_NS_V2, SECOND_NS

EXPECTED_EVAL_KERNEL_SHA256 = "1728417014945be80085d13959eeef0c4a22d1ad7d0b2bd494bb50e7fac43ff0"
EXPECTED_DEV_CATALOG_SHA256 = "a98f634ab1449a8e4e185d0d2b67e40e85229e21d5177f053a64e668e4885d4b"
EXPECTED_WAVE_SPEC_SCHEMA_SHA256 = "89dd32f37ef3ce0f15505067f18adf17671be6c3b582fa4414f8b3085811d279"
EXPECTED_BOOK_JSON_SHA256 = "de830979fc4de7cbc0f0aca21ed5be1f1572a8b37e95f26b6cc93056e6540682"

TARGET_TICKET_BUCKETS_RMB: tuple[float, ...] = (20_000.0, 30_000.0, 50_000.0, 100_000.0)
TARGET_TICKET_BUCKETS_V2_RMB: tuple[float, ...] = (
    20_000.0,
    30_000.0,
    50_000.0,
    100_000.0,
    200_000.0,
    300_000.0,
)
MIN_NOTIONAL_SLICED_RMB = 10_000.0
MIN_NOTIONAL_LEGACY_RMB = 20_000.0
PRIOR_TURNOVER_CAP_RATIO = 0.10
OPP_L2_DEPTH_CAP_RATIO = 0.25
DEFAULT_TICK_SIZE_RMB = 0.01

DEFAULT_ACK_LAG_NS = 50_000_000
STRESS_ACK_LAG_NS = 500_000_000
DEFAULT_SEND_LAT_NS = 50_000_000

MANDATORY_POOL_SLICES: tuple[str, ...] = (
    "CSI300",
    "CSI500",
    "CSI1000",
    "CSI2000",
    "CSI1800",
    "NON_INDEX_LIQUID",
    "CUSTOM_VOL_DEPTH_TOP_BASKET",
)
BOOK_POOLS: tuple[str, ...] = ("csi300", "csi500", "csi1000", "csi2000", "other")
BOOK_MARKET_BOARDS: tuple[tuple[str, str], ...] = (
    ("XSHE", "chinext"),
    ("XSHE", "main"),
    ("XSHG", "main"),
    ("XSHG", "star"),
)
PRICE_BUCKET_LABELS: tuple[str, ...] = ("<=10", "10-30", "30-50", "50-100", ">100")

_MARKET_ALIASES: dict[str, str] = {
    "XSHE": "XSHE",
    "SZ": "XSHE",
    "SZSE": "XSHE",
    "XSHG": "XSHG",
    "SH": "XSHG",
    "SSE": "XSHG",
}

_POOL_DIRECT_MAP: dict[str, str] = {
    "CSI300": "csi300",
    "CSI500": "csi500",
    "CSI1000": "csi1000",
    "CSI2000": "csi2000",
    "NON_INDEX_LIQUID": "other",
    "OTHER": "other",
}

_BOARD_MAX_ORDER_SHARES: dict[str, int] = {
    "688": STAR_LIMIT_MAX_SHARES,
    "300": CHINEXT_LIMIT_MAX_SHARES,
    "60": MAIN_LIMIT_MAX_SHARES,
    "00": MAIN_LIMIT_MAX_SHARES,
}

_DEFAULT_Q_YUAN: tuple[int, ...] = (50_000, 100_000, 200_000, 500_000, 1_000_000)


def _hhmm_to_ns(hhmm: str) -> int:
    parts = str(hhmm).strip().split(":")
    if len(parts) not in (2, 3):
        raise ValueError(f"非法时刻字符串: {hhmm!r}")
    h, m = int(parts[0]), int(parts[1])
    s = int(parts[2]) if len(parts) == 3 else 0
    if not (0 <= h < 24 and 0 <= m < 60 and 0 <= s < 60):
        raise ValueError(f"时刻越界: {hhmm!r}")
    return ((h * 60 + m) * 60 + s) * SECOND_NS


def price_to_bucket(ref_price: float) -> str:
    """将参考股价映射到 5 档监控桶。"""
    if not (math.isfinite(ref_price) and ref_price > 0.0):
        raise ValueError(f"参考股价必须有限且为正: {ref_price!r}")
    if ref_price <= 10.0:
        return "<=10"
    if ref_price <= 30.0:
        return "10-30"
    if ref_price <= 50.0:
        return "30-50"
    if ref_price <= 100.0:
        return "50-100"
    return ">100"


def normalize_market_board(market: str, board: str) -> tuple[str, str, str]:
    """规范化 `(market, board)` 并校验交易所与板块组合合法性。

    返回 `(market_code, book_board, kernel_board)`：
    - `("XSHG", "main", "60")`
    - `("XSHG", "star", "688")`
    - `("XSHE", "main", "00")`
    - `("XSHE", "chinext", "300")`
    """
    m_raw = str(market).strip().upper()
    if m_raw not in _MARKET_ALIASES:
        raise ValueError(f"未知交易所标识: {market!r}")
    m = _MARKET_ALIASES[m_raw]

    b_raw = str(board).strip().lower()
    if b_raw in ("60", "sse_main"):
        if m != "XSHG":
            raise ValueError(f"冲突的交易所/板块组合: market={market!r}, board={board!r}")
        return "XSHG", "main", "60"
    if b_raw in ("688", "star"):
        if m != "XSHG":
            raise ValueError(f"冲突的交易所/板块组合: market={market!r}, board={board!r}")
        return "XSHG", "star", "688"
    if b_raw in ("00", "szse_main"):
        if m != "XSHE":
            raise ValueError(f"冲突的交易所/板块组合: market={market!r}, board={board!r}")
        return "XSHE", "main", "00"
    if b_raw in ("300", "chinext"):
        if m != "XSHE":
            raise ValueError(f"冲突的交易所/板块组合: market={market!r}, board={board!r}")
        return "XSHE", "chinext", "300"
    if b_raw == "main":
        return (m, "main", "60") if m == "XSHG" else (m, "main", "00")
    raise ValueError(f"未知板块标识: {board!r}")


def _normalize_pool_token(token: str) -> str:
    t = str(token).strip().upper()
    if t in _POOL_DIRECT_MAP:
        return _POOL_DIRECT_MAP[t]
    low = t.lower()
    if low in BOOK_POOLS:
        return low
    raise ValueError(f"未知原生指数池标识: {token!r}")


def resolve_book_group_keys(
    market: str,
    board: str,
    pool_slice: str,
    native_pool: str | None = None,
) -> tuple[str, ...]:
    """将 7 大股票池切片精确映射到 `book.json` 的 20 个分组键。"""
    m, b, _ = normalize_market_board(market, board)
    p = str(pool_slice).strip().upper()

    if p in _POOL_DIRECT_MAP:
        pool_key = _POOL_DIRECT_MAP[p]
        if native_pool is not None and _normalize_pool_token(native_pool) != pool_key:
            raise ValueError(f"切片 {pool_slice!r} 与 native_pool={native_pool!r} 冲突")
        return (f"{m}.{b}.{pool_key}",)

    if p == "CSI1800":
        if native_pool is not None:
            np_key = _normalize_pool_token(native_pool)
            if np_key not in ("csi500", "csi1000"):
                raise ValueError(f"CSI1800 成分股原生池必须为 csi500 或 csi1000，实收: {native_pool!r}")
            return (f"{m}.{b}.{np_key}",)
        return (f"{m}.{b}.csi500", f"{m}.{b}.csi1000")

    if p == "CUSTOM_VOL_DEPTH_TOP_BASKET":
        if native_pool is not None:
            np_key = _normalize_pool_token(native_pool)
            return (f"{m}.{b}.{np_key}",)
        return tuple(f"{m}.{b}.{pk}" for pk in BOOK_POOLS)

    raise ValueError(f"未知股票池切片: {pool_slice!r}，允许值为 {MANDATORY_POOL_SLICES}")


def _fill_empty_cutoffs(arr: np.ndarray) -> np.ndarray:
    finite = np.flatnonzero(np.isfinite(arr))
    if len(finite) == 0:
        raise ValueError("分组所有时段均无有效盘口统计观测")
    idx = np.arange(len(arr))
    return np.maximum(0.0, np.interp(idx, finite, arr[finite]))


@dataclass(frozen=True)
class LatencyProfile:
    """从 Stage0 `events.json` / `clock.json` 23 档直方图提取的保守时延画像。"""

    group_key: str
    quantile: float
    raw_trade_p95_ns: int | None
    clock_p50_ns: int | None
    clock_p95_ns: int | None
    effective_ack_lag_ns: int
    stress_ack_lag_ns: int
    source_has_independent_r_clock: bool
    floor_applied: bool

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "group_key": self.group_key,
            "quantile": float(self.quantile),
            "raw_trade_p95_ns": self.raw_trade_p95_ns,
            "clock_p50_ns": self.clock_p50_ns,
            "clock_p95_ns": self.clock_p95_ns,
            "effective_ack_lag_ns": int(self.effective_ack_lag_ns),
            "stress_ack_lag_ns": int(self.stress_ack_lag_ns),
            "source_has_independent_r_clock": bool(self.source_has_independent_r_clock),
            "floor_applied": bool(self.floor_applied),
        }
        assert_zero_security_codes(payload)
        return payload


def extract_latency_quantile_ns(
    latency_upper_ns: Sequence[int],
    counts: Sequence[float],
    quantile: float = 0.95,
) -> int:
    """基于 23 档纳秒桶上界与对应频数计算真实分位上界，严禁直接对桶边界数组求百分位。"""
    if not (0.0 < quantile <= 1.0):
        raise ValueError(f"分位数必须位于 (0, 1]: {quantile!r}")
    edges = np.asarray(latency_upper_ns, dtype=np.int64)
    cnt = np.asarray(counts, dtype=np.float64)
    if edges.ndim != 1 or cnt.ndim != 1 or len(edges) != 23 or len(cnt) != 23:
        raise ValueError(f"latency_upper_ns 与频数必须均为长度 23 的一维数组，实收 {edges.shape}/{cnt.shape}")
    if np.any(np.diff(edges) < 0):
        raise ValueError("latency_upper_ns 必须单调非递减")
    if not np.all(np.isfinite(cnt)) or np.any(cnt < 0.0):
        raise ValueError("时延直方图频数必须有限且非负")
    total = float(cnt.sum())
    if total <= 0.0:
        raise ValueError("时延直方图总样本量为 0")
    cdf = np.cumsum(cnt) / total
    idx = int(np.searchsorted(cdf, quantile, side="left"))
    idx = min(max(idx, 0), 22)
    return int(edges[idx])


def _sum_histogram_column_counts(
    doc: Mapping[str, Any],
    *,
    prefix: str,
    group_key: str | None,
) -> tuple[np.ndarray, int]:
    groups = doc.get("groups", {})
    if group_key is not None:
        if group_key not in groups:
            return np.zeros(23, dtype=np.float64), 0
        target_keys = (group_key,)
    else:
        target_keys = tuple(sorted(groups.keys()))

    tot = np.zeros(23, dtype=np.float64)
    used_groups = 0
    for gk in target_keys:
        g = groups[gk]
        cols = list(g["columns"])
        if f"{prefix}.0" not in cols:
            continue
        c_idx = [cols.index(f"{prefix}.{i}") for i in range(23)]
        arr = np.asarray(
            [[0.0 if v is None else float(v) for v in row] for row in g["values"]],
            dtype=np.float64,
        )
        if arr.size == 0:
            continue
        tot += np.nan_to_num(arr[:, c_idx], nan=0.0).sum(axis=0)
        used_groups += 1
    return tot, used_groups


def load_stage0_latency_profile(
    stage0_dir: Path | None = None,
    *,
    events_doc: Mapping[str, Any] | None = None,
    clock_doc: Mapping[str, Any] | None = None,
    group_key: str | None = None,
    quantile: float = 0.95,
    min_positive_floor_ns: int = DEFAULT_ACK_LAG_NS,
    stress_lag_ns: int = STRESS_ACK_LAG_NS,
) -> LatencyProfile:
    """读取 Stage0 `events.json` 与 `clock.json` 直方图并生成严格正值的 `ack_lag_ns` 画像。"""
    if min_positive_floor_ns <= 0 or stress_lag_ns <= 0:
        raise ValueError("保守回执延迟地板与压力延迟必须严格为正")

    if events_doc is None and stage0_dir is not None:
        ev_p = Path(stage0_dir) / "events.json"
        if ev_p.is_file():
            events_doc = json.loads(ev_p.read_text(encoding="utf-8"))
    if clock_doc is None and stage0_dir is not None:
        ck_p = Path(stage0_dir) / "clock.json"
        if ck_p.is_file():
            clock_doc = json.loads(ck_p.read_text(encoding="utf-8"))

    raw_trade_p95: int | None = None
    if events_doc is not None:
        edges = events_doc["latency_upper_ns"]
        counts, n_used = _sum_histogram_column_counts(events_doc, prefix="trade.latency", group_key=group_key)
        if n_used > 0 and float(counts.sum()) > 0.0:
            raw_trade_p95 = extract_latency_quantile_ns(edges, counts, quantile=quantile)

    clock_p50: int | None = None
    clock_p95: int | None = None
    if clock_doc is not None:
        edges_c = clock_doc["latency_upper_ns"]
        counts_c, n_used_c = _sum_histogram_column_counts(clock_doc, prefix="clock.latency", group_key=group_key)
        if n_used_c > 0 and float(counts_c.sum()) > 0.0:
            clock_p50 = extract_latency_quantile_ns(edges_c, counts_c, quantile=0.50)
            clock_p95 = extract_latency_quantile_ns(edges_c, counts_c, quantile=quantile)

    # 沪市逐笔 received_time == data_time（全部落在桶 0 即 0ns），深市 events.json 缺省；均必须守住正地板
    has_indep_r = raw_trade_p95 is not None and raw_trade_p95 > 0
    if has_indep_r and raw_trade_p95 is not None:
        eff_lag = max(int(raw_trade_p95), int(min_positive_floor_ns))
        floor_applied = raw_trade_p95 < int(min_positive_floor_ns)
    else:
        eff_lag = int(min_positive_floor_ns)
        floor_applied = True

    return LatencyProfile(
        group_key=group_key or "ALL_GROUPS",
        quantile=float(quantile),
        raw_trade_p95_ns=raw_trade_p95,
        clock_p50_ns=clock_p50,
        clock_p95_ns=clock_p95,
        effective_ack_lag_ns=eff_lag,
        stress_ack_lag_ns=max(eff_lag, int(stress_lag_ns)),
        source_has_independent_r_clock=has_indep_r,
        floor_applied=floor_applied,
    )


class SlicedBookImpactModel:
    """精确适配 Stage0 `book.json` 20 组与亚 5 万元单调插值的分档开仓冲击查询器。"""

    def __init__(
        self,
        *,
        cutoffs: Sequence[str],
        cutoffs_ns: Sequence[int],
        q_yuan: Sequence[float],
        half_spread_by_key: Mapping[str, np.ndarray],
        extra_knots_by_key: Mapping[str, Mapping[str, np.ndarray]],
        group_keys_present: Sequence[str],
        book_date_count: int = 0,
    ) -> None:
        self.cutoffs = tuple(str(c) for c in cutoffs)
        self.cutoffs_ns = np.asarray(cutoffs_ns, dtype=np.int64)
        self.q_yuan = tuple(float(q) for q in q_yuan)
        self.q_knots = np.concatenate(([0.0], np.asarray(self.q_yuan, dtype=np.float64)))
        if len(self.cutoffs_ns) == 0 or np.any(np.diff(self.cutoffs_ns) <= 0):
            raise ValueError("cutoffs_ns 必须严格递增且非空")
        if len(self.q_yuan) == 0 or np.any(np.diff(self.q_knots) <= 0):
            raise ValueError("q_yuan 必须严格递增且为正")
        self._cutoff_to_idx = {c: i for i, c in enumerate(self.cutoffs)}
        self.half_spread_by_key = dict(half_spread_by_key)
        self.extra_knots_by_key = dict(extra_knots_by_key)
        self.group_keys_present = tuple(sorted(group_keys_present))
        self.book_date_count = int(book_date_count)

    @classmethod
    def _build_curve_from_stats(
        cls,
        *,
        acc_half: np.ndarray,
        acc_valid: np.ndarray,
        acc_cost: Mapping[str, np.ndarray],
        acc_cnt: Mapping[str, np.ndarray],
        scale: float,
        n_bins: int,
        n_q: int,
    ) -> tuple[np.ndarray, dict[str, np.ndarray]]:
        # 盘前集合竞价前无有效双边快照（valid==0 或 half_spread<=0）记为 NaN，再用有效时段线性填充
        raw_hs = np.divide(
            acc_half,
            acc_valid * scale,
            out=np.full(n_bins, np.nan, dtype=np.float64),
            where=(acc_valid > 0.0) & (acc_half > 0.0),
        )
        hs_bp = _fill_empty_cutoffs(raw_hs)
        extra_by_side: dict[str, np.ndarray] = {}

        for s in SIDES:
            raw_imp = np.full((n_bins, n_q), np.nan, dtype=np.float64)
            for k in range(n_q):
                raw_imp[:, k] = np.divide(
                    acc_cost[s][:, k],
                    acc_cnt[s][:, k] * scale,
                    out=np.full(n_bins, np.nan, dtype=np.float64),
                    where=(acc_cnt[s][:, k] > 0.0) & (acc_cost[s][:, k] > 0.0),
                )
            # 先按列填补空时段，再按票面档位做累积极大单调化，修复幸存者偏差引发的 500k->1000k 反转
            imp_filled = np.empty_like(raw_imp)
            for k in range(n_q):
                if np.any(np.isfinite(raw_imp[:, k])):
                    imp_filled[:, k] = _fill_empty_cutoffs(raw_imp[:, k])
                elif k > 0:
                    imp_filled[:, k] = imp_filled[:, k - 1]
                else:
                    imp_filled[:, k] = hs_bp

            knots = np.zeros((n_bins, n_q + 1), dtype=np.float64)
            knots[:, 0] = hs_bp
            for k in range(n_q):
                knots[:, k + 1] = np.maximum(knots[:, k], imp_filled[:, k])
            extra = knots - knots[:, :1]
            extra[:, 0] = 0.0
            extra_by_side[s] = extra

        return hs_bp, extra_by_side

    @classmethod
    def from_book_json(cls, book_doc: Mapping[str, Any]) -> SlicedBookImpactModel:
        cutoffs = list(book_doc["cutoffs"])
        cutoffs_ns = [_hhmm_to_ns(c) for c in cutoffs]
        q_yuan = list(book_doc.get("q_yuan", _DEFAULT_Q_YUAN))
        scale = float(book_doc.get("scale", 1_000_000))
        groups = book_doc.get("groups", {})

        expected_groups = {f"{m}.{b}.{p}" for m, b in BOOK_MARKET_BOARDS for p in BOOK_POOLS}
        missing = sorted(expected_groups - set(groups.keys()))
        if missing:
            raise ValueError(f"book.json 缺少必需分组（预期 20 组）: {missing}")

        n_bins = len(cutoffs_ns)
        n_q = len(q_yuan)
        raw_stats: dict[str, tuple[np.ndarray, np.ndarray, dict[str, np.ndarray], dict[str, np.ndarray]]] = {}
        hs_by_key: dict[str, np.ndarray] = {}
        extra_by_key: dict[str, dict[str, np.ndarray]] = {}

        for g_key in sorted(groups.keys()):
            g = groups[g_key]
            cols = list(g["columns"])
            vals = np.asarray(
                [[np.nan if v is None else float(v) for v in row] for row in g["values"]],
                dtype=np.float64,
            )
            if vals.shape != (n_bins, len(cols)):
                raise ValueError(f"book.json 分组 {g_key} 矩阵维度不符: {vals.shape}")
            c_map = {c: idx for idx, c in enumerate(cols)}

            if "book.half_spread" in c_map and "book.valid" in c_map:
                acc_half = np.nan_to_num(vals[:, c_map["book.half_spread"]], nan=0.0)
                acc_valid = np.nan_to_num(vals[:, c_map["book.valid"]], nan=0.0)
                acc_cost = {}
                acc_cnt = {}
                for s in SIDES:
                    acc_cost[s] = np.column_stack(
                        [np.nan_to_num(vals[:, c_map[f"{s}.cost.{k}"]], nan=0.0) for k in range(n_q)]
                    )
                    acc_cnt[s] = np.column_stack(
                        [np.nan_to_num(vals[:, c_map[f"{s}.count.{k}"]], nan=0.0) for k in range(n_q)]
                    )
            else:
                # 兼容仅含 bp 列的合成夹具
                acc_valid = np.ones(n_bins, dtype=np.float64)
                acc_half = np.nan_to_num(vals[:, c_map["book.half_spread_bp"]], nan=0.0) * scale
                acc_cost = {}
                acc_cnt = {}
                for s in SIDES:
                    acc_cnt[s] = np.ones((n_bins, n_q), dtype=np.float64)
                    acc_cost[s] = np.column_stack(
                        [
                            np.nan_to_num(vals[:, c_map[f"{s}.impact_bp.{int(q)}"]], nan=0.0) * scale
                            for q in q_yuan
                        ]
                    )

            raw_stats[g_key] = (acc_half, acc_valid, acc_cost, acc_cnt)
            hs_bp, extra = cls._build_curve_from_stats(
                acc_half=acc_half,
                acc_valid=acc_valid,
                acc_cost=acc_cost,
                acc_cnt=acc_cnt,
                scale=scale,
                n_bins=n_bins,
                n_q=n_q,
            )
            hs_by_key[g_key] = hs_bp
            extra_by_key[g_key] = extra

        # 预聚合复合池：CSI1800（csi500+csi1000）与 CUSTOM_VOL_DEPTH_TOP_BASKET（全 5 池）
        for m, b in BOOK_MARKET_BOARDS:
            for comp_name, member_pools in (
                (f"{m}.{b}.__CSI1800__", ("csi500", "csi1000")),
                (f"{m}.{b}.__CUSTOM_ALL__", BOOK_POOLS),
            ):
                tot_half = np.zeros(n_bins, dtype=np.float64)
                tot_valid = np.zeros(n_bins, dtype=np.float64)
                tot_cost = {s: np.zeros((n_bins, n_q), dtype=np.float64) for s in SIDES}
                tot_cnt = {s: np.zeros((n_bins, n_q), dtype=np.float64) for s in SIDES}
                for pk in member_pools:
                    gk = f"{m}.{b}.{pk}"
                    ah, av, ac, an = raw_stats[gk]
                    tot_half += ah
                    tot_valid += av
                    for s in SIDES:
                        tot_cost[s] += ac[s]
                        tot_cnt[s] += an[s]
                hs_bp, extra = cls._build_curve_from_stats(
                    acc_half=tot_half,
                    acc_valid=tot_valid,
                    acc_cost=tot_cost,
                    acc_cnt=tot_cnt,
                    scale=scale,
                    n_bins=n_bins,
                    n_q=n_q,
                )
                hs_by_key[comp_name] = hs_bp
                extra_by_key[comp_name] = extra

        return cls(
            cutoffs=cutoffs,
            cutoffs_ns=cutoffs_ns,
            q_yuan=q_yuan,
            half_spread_by_key=hs_by_key,
            extra_knots_by_key=extra_by_key,
            group_keys_present=tuple(sorted(expected_groups)),
            book_date_count=int(book_doc.get("date_count", 0)),
        )

    @classmethod
    def from_book_json_path(cls, path: str | Path) -> SlicedBookImpactModel:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_book_json(doc)

    def _lookup_storage_key(
        self,
        market: str,
        board: str,
        pool_slice: str,
        native_pool: str | None = None,
    ) -> str:
        resolved = resolve_book_group_keys(market, board, pool_slice, native_pool=native_pool)
        if len(resolved) == 1:
            return resolved[0]
        m, b, _ = normalize_market_board(market, board)
        p = str(pool_slice).strip().upper()
        if p == "CSI1800":
            return f"{m}.{b}.__CSI1800__"
        return f"{m}.{b}.__CUSTOM_ALL__"

    def resolve_cutoff_idx(
        self,
        slot_idx: int | str | None = None,
        clock_ns: int | None = None,
    ) -> int:
        if clock_ns is not None:
            t_mod = int(clock_ns) % DAY
            pos = int(np.searchsorted(self.cutoffs_ns, t_mod, side="left"))
            return min(max(pos, 0), len(self.cutoffs_ns) - 1)
        if isinstance(slot_idx, str):
            key = slot_idx.strip()
            if key in self._cutoff_to_idx:
                return self._cutoff_to_idx[key]
            t_ns = _hhmm_to_ns(key)
            pos = int(np.searchsorted(self.cutoffs_ns, t_ns, side="left"))
            return min(max(pos, 0), len(self.cutoffs_ns) - 1)
        if slot_idx is None:
            raise ValueError("必须提供 slot_idx 或 clock_ns")
        if isinstance(slot_idx, (int, np.integer)):
            sv = int(slot_idx)
            if 0 <= sv < len(DECISION_CUTOFFS_NS_V2):
                t_ns = DECISION_CUTOFFS_NS_V2[sv]
                pos = int(np.searchsorted(self.cutoffs_ns, t_ns, side="left"))
                return min(max(pos, 0), len(self.cutoffs_ns) - 1)
            if sv >= SECOND_NS:
                t_mod = sv % DAY
                pos = int(np.searchsorted(self.cutoffs_ns, t_mod, side="left"))
                return min(max(pos, 0), len(self.cutoffs_ns) - 1)
        raise ValueError(f"非法 slot_idx: {slot_idx!r}")

    def interpolate_extra_sweep_bp(
        self,
        storage_key: str,
        cutoff_idx: int,
        side: str,
        order_rmb: float,
    ) -> float:
        if side not in SIDES:
            raise ValueError(f"未知买卖方向: {side!r}")
        if not (math.isfinite(order_rmb) and order_rmb >= 0.0):
            raise ValueError(f"order_rmb 必须有限且非负: {order_rmb!r}")
        extra_curve = self.extra_knots_by_key[storage_key][side][cutoff_idx]
        if order_rmb == 0.0:
            return 0.0
        q_max = float(self.q_knots[-1])
        if order_rmb <= q_max:
            return float(np.interp(order_rmb, self.q_knots, extra_curve))
        # 大于 100 万元时按末段非负斜率线性外推，保持单调不减
        slope = max(0.0, float(extra_curve[-1] - extra_curve[-2]) / float(self.q_knots[-1] - self.q_knots[-2]))
        return float(extra_curve[-1] + slope * (order_rmb - q_max))

    def estimate_entry_impact_bp(
        self,
        market: str,
        board: str,
        pool_slice: str,
        slot_idx: int | str,
        side: str,
        order_rmb: float,
        *,
        pre_mid: float | None = None,
        spread_bp: float | None = None,
        l2_depth_rmb: float | None = None,
        tick_size: float = DEFAULT_TICK_SIZE_RMB,
        native_pool: str | None = None,
        clock_ns: int | None = None,
    ) -> dict[str, float]:
        """计算单腿分档冲击成本（半价差含 1-tick 地板 + 单调插值附加深度冲击）。"""
        if side not in SIDES:
            raise ValueError(f"未知方向: {side!r}")
        if not (math.isfinite(order_rmb) and order_rmb > 0.0):
            raise ValueError(f"order_rmb 必须有限且严格为正: {order_rmb!r}")
        if tick_size <= 0.0 or not math.isfinite(tick_size):
            raise ValueError(f"tick_size 必须有限且严格为正: {tick_size!r}")

        s_key = self._lookup_storage_key(market, board, pool_slice, native_pool=native_pool)
        c_idx = self.resolve_cutoff_idx(slot_idx=slot_idx, clock_ns=clock_ns)
        book_hs_bp = float(self.half_spread_by_key[s_key][c_idx])

        tick_floor_bp = 0.0
        if pre_mid is not None:
            if not (math.isfinite(pre_mid) and pre_mid > 0.0):
                raise ValueError(f"pre_mid 必须有限且为正: {pre_mid!r}")
            tick_floor_bp = 0.5 * float(tick_size) / float(pre_mid) * 1e4

        if spread_bp is not None and math.isfinite(spread_bp) and spread_bp >= 0.0:
            half_spread_used_bp = max(0.5 * float(spread_bp), tick_floor_bp)
        else:
            half_spread_used_bp = max(book_hs_bp, tick_floor_bp)

        extra_sweep_bp = self.interpolate_extra_sweep_bp(s_key, c_idx, side, float(order_rmb))
        # 当订单规模突破对侧 25% 十档深度安全线时，按比例放大附加冲击，保持单调且不改变安全区内 book.json 原曲线
        if l2_depth_rmb is not None and math.isfinite(l2_depth_rmb) and l2_depth_rmb > 0.0:
            safe_cap = OPP_L2_DEPTH_CAP_RATIO * float(l2_depth_rmb)
            if order_rmb > safe_cap:
                extra_sweep_bp *= float(order_rmb) / safe_cap

        return {
            "entry_cost_bp": float(half_spread_used_bp + extra_sweep_bp),
            "half_spread_used_bp": float(half_spread_used_bp),
            "book_half_spread_bp": float(book_hs_bp),
            "tick_floor_bp": float(tick_floor_bp),
            "extra_sweep_bp": float(extra_sweep_bp),
        }


@dataclass(frozen=True)
class SlicedOrderSizingResult:
    shares: int
    planned_notional_rmb: float
    raw_budget_rmb: float
    binding_cap: str
    min_notional_rmb: float
    lot_rejected: bool
    budget_rejected: bool
    reason: str
    price_bucket: str


def _resolve_min_notional(
    target_ticket_rmb: float,
    min_notional_mode: str,
    min_notional_rmb: float | None,
) -> float:
    if min_notional_rmb is not None:
        val = float(min_notional_rmb)
        if not (math.isfinite(val) and val > 0.0):
            raise ValueError(f"min_notional_rmb 必须为正: {min_notional_rmb!r}")
        return val
    mode = str(min_notional_mode).strip().lower()
    if mode == "sliced_20k_30k":
        return MIN_NOTIONAL_SLICED_RMB
    if mode == "legacy_100k_parity":
        return MIN_NOTIONAL_LEGACY_RMB
    if mode == "auto":
        return MIN_NOTIONAL_SLICED_RMB if float(target_ticket_rmb) <= 30_000.0 + 1e-7 else MIN_NOTIONAL_LEGACY_RMB
    raise ValueError(f"未知 min_notional_mode: {min_notional_mode!r}")


def _normalize_kernel_board(board: str, market: str | None = None) -> str:
    b_raw = str(board).strip().lower()
    if b_raw in ("60", "sse_main"):
        return "60"
    if b_raw in ("688", "star"):
        return "688"
    if b_raw in ("00", "szse_main"):
        return "00"
    if b_raw in ("300", "chinext"):
        return "300"
    if b_raw == "main" and market is not None:
        return normalize_market_board(market, board)[2]
    raise ValueError(f"无法解析板块整手规则: board={board!r}, market={market!r}")


def size_sliced_t0_order(
    *,
    board: str,
    side: str,
    ref_price: float,
    target_ticket_rmb: float,
    prior_20d_3m_turnover_med_rmb: float,
    pre_opp_l2_depth_rmb: float,
    inv_cap_rmb: float | None = None,
    inventory: T1StockInventory | None = None,
    market: str | None = None,
    min_notional_mode: str = "auto",
    min_notional_rmb: float | None = None,
    strict_bucket: bool = False,
) -> SlicedOrderSizingResult:
    """波次 3 分档拆单四重封顶定量与交易所整手合规取整。

    `raw_budget_rmb = min(target_ticket_rmb, 0.10 * prior_20d_3m_turnover_med_rmb, 0.25 * pre_opp_l2_depth_rmb, inv_cap_rmb)`
    """
    k_board = _normalize_kernel_board(board, market=market)
    if side not in SIDES:
        raise ValueError(f"未知买卖方向: {side!r}")
    if strict_bucket and float(target_ticket_rmb) not in TARGET_TICKET_BUCKETS_RMB:
        raise ValueError(f"target_ticket_rmb={target_ticket_rmb} 不在法定分档 {TARGET_TICKET_BUCKETS_RMB}")
    if not (math.isfinite(target_ticket_rmb) and target_ticket_rmb > 0.0):
        raise ValueError(f"target_ticket_rmb 必须为正: {target_ticket_rmb!r}")

    min_not = _resolve_min_notional(float(target_ticket_rmb), min_notional_mode, min_notional_rmb)
    if not (math.isfinite(ref_price) and ref_price > 0.0):
        return SlicedOrderSizingResult(
            0, 0.0, 0.0, "invalid_ref_price", min_not, False, True, "invalid_ref_price", "<=10"
        )
    p_bucket = price_to_bucket(float(ref_price))

    if not math.isfinite(prior_20d_3m_turnover_med_rmb) or prior_20d_3m_turnover_med_rmb <= 0.0:
        return SlicedOrderSizingResult(
            0, 0.0, 0.0, "prior_turnover", min_not, False, True, "zero_prior_liquidity", p_bucket
        )
    if not math.isfinite(pre_opp_l2_depth_rmb) or pre_opp_l2_depth_rmb <= 0.0:
        return SlicedOrderSizingResult(
            0, 0.0, 0.0, "opp_l2_depth", min_not, False, True, "zero_opp_l2_depth", p_bucket
        )

    eff_inv_cap = float(target_ticket_rmb)
    sellable_shares_cap: int | None = None
    if inventory is not None:
        if side == "buy":
            eff_inv_cap = max(0.0, float(inventory.buy_quota_rmb))
        else:
            if int(inventory.sellable_shares) <= 0:
                return SlicedOrderSizingResult(
                    0, 0.0, 0.0, "inventory", min_not, False, True, "no_t1_sellable_inventory", p_bucket
                )
            sellable_shares_cap = int(inventory.sellable_shares)
            eff_inv_cap = float(sellable_shares_cap) * float(ref_price)
    if inv_cap_rmb is not None:
        if not math.isfinite(inv_cap_rmb) or inv_cap_rmb < 0.0:
            raise ValueError(f"inv_cap_rmb 必须有限且非负: {inv_cap_rmb!r}")
        eff_inv_cap = min(eff_inv_cap, float(inv_cap_rmb))

    caps = (
        ("target_ticket", float(target_ticket_rmb)),
        ("prior_turnover_10pct", PRIOR_TURNOVER_CAP_RATIO * float(prior_20d_3m_turnover_med_rmb)),
        ("opp_l2_depth_25pct", OPP_L2_DEPTH_CAP_RATIO * float(pre_opp_l2_depth_rmb)),
        ("inventory", float(eff_inv_cap)),
    )
    binding_cap, raw_budget = min(caps, key=lambda kv: kv[1])

    if raw_budget + 1e-7 < min_not:
        return SlicedOrderSizingResult(
            shares=0,
            planned_notional_rmb=0.0,
            raw_budget_rmb=float(raw_budget),
            binding_cap=binding_cap,
            min_notional_rmb=min_not,
            lot_rejected=False,
            budget_rejected=True,
            reason="below_min_notional_pre_rounding",
            price_bucket=p_bucket,
        )

    max_shares_by_cash = int(math.floor(raw_budget / float(ref_price) + 1e-9))
    max_shares = min(max_shares_by_cash, sellable_shares_cap) if sellable_shares_cap is not None else max_shares_by_cash
    if max_shares <= 0:
        return SlicedOrderSizingResult(
            shares=0,
            planned_notional_rmb=0.0,
            raw_budget_rmb=float(raw_budget),
            binding_cap=binding_cap,
            min_notional_rmb=min_not,
            lot_rejected=True,
            budget_rejected=False,
            reason="zero_shares_after_price_div",
            price_bucket=p_bucket,
        )

    capped_shares = min(max_shares, _BOARD_MAX_ORDER_SHARES[k_board])
    if k_board == "688":
        if capped_shares >= STAR_MIN_SHARES:
            shares = capped_shares
        elif (
            side == "sell"
            and sellable_shares_cap is not None
            and sellable_shares_cap < STAR_MIN_SHARES
            and capped_shares == sellable_shares_cap
        ):
            # 科创板卖侧余额不足 200 股允许一次性全清解锁
            shares = capped_shares
        else:
            return SlicedOrderSizingResult(
                shares=0,
                planned_notional_rmb=0.0,
                raw_budget_rmb=float(raw_budget),
                binding_cap=binding_cap,
                min_notional_rmb=min_not,
                lot_rejected=True,
                budget_rejected=False,
                reason="below_star_200_min_lot",
                price_bucket=p_bucket,
            )
    else:
        if (
            side == "sell"
            and sellable_shares_cap is not None
            and capped_shares == sellable_shares_cap
            and (capped_shares % MAIN_LOT_SHARES != 0)
        ):
            # 主板/创业板卖侧尾零股一次性全清解锁
            shares = capped_shares
        else:
            shares = (capped_shares // MAIN_LOT_SHARES) * MAIN_LOT_SHARES
            if shares < MAIN_LOT_SHARES:
                return SlicedOrderSizingResult(
                    shares=0,
                    planned_notional_rmb=0.0,
                    raw_budget_rmb=float(raw_budget),
                    binding_cap=binding_cap,
                    min_notional_rmb=min_not,
                    lot_rejected=True,
                    budget_rejected=False,
                    reason="below_100_lot",
                    price_bucket=p_bucket,
                )

    planned_notional = float(shares) * float(ref_price)
    if planned_notional + 1e-7 < min_not:
        return SlicedOrderSizingResult(
            shares=0,
            planned_notional_rmb=0.0,
            raw_budget_rmb=float(raw_budget),
            binding_cap=binding_cap,
            min_notional_rmb=min_not,
            lot_rejected=True,
            budget_rejected=False,
            reason="below_min_notional_after_lot_rounding",
            price_bucket=p_bucket,
        )

    return SlicedOrderSizingResult(
        shares=int(shares),
        planned_notional_rmb=planned_notional,
        raw_budget_rmb=float(raw_budget),
        binding_cap=binding_cap,
        min_notional_rmb=min_not,
        lot_rejected=False,
        budget_rejected=False,
        reason="ok",
        price_bucket=p_bucket,
    )


class LotRejectTelemetry:
    """按 `pool_slice × 5 档股价桶` 分层的整手拒单率与资金利用率监控台账。"""

    def __init__(self) -> None:
        self._cells: dict[tuple[str, str], dict[str, float]] = defaultdict(
            lambda: {
                "total": 0.0,
                "budget_eligible": 0.0,
                "budget_rejected": 0.0,
                "lot_rejected": 0.0,
                "accepted": 0.0,
                "util_sum": 0.0,
            }
        )

    def record(self, pool_slice: str, result: SlicedOrderSizingResult) -> None:
        p = str(pool_slice).strip().upper()
        cell = self._cells[(p, result.price_bucket)]
        cell["total"] += 1.0
        if result.budget_rejected:
            cell["budget_rejected"] += 1.0
            return
        cell["budget_eligible"] += 1.0
        if result.lot_rejected:
            cell["lot_rejected"] += 1.0
        else:
            cell["accepted"] += 1.0
            if result.raw_budget_rmb > 0.0:
                cell["util_sum"] += result.planned_notional_rmb / result.raw_budget_rmb

    def summary_for(self, pool_slice: str, price_bucket: str) -> dict[str, Any]:
        p = str(pool_slice).strip().upper()
        cell = self._cells.get((p, price_bucket))
        if cell is None or cell["total"] == 0.0:
            return {
                "total": 0,
                "budget_eligible": 0,
                "budget_rejected": 0,
                "lot_rejected": 0,
                "accepted": 0,
                "lot_reject_rate": 0.0,
                "total_reject_rate": 0.0,
                "mean_notional_utilization": 0.0,
            }
        elig = cell["budget_eligible"]
        acc = cell["accepted"]
        return {
            "total": int(cell["total"]),
            "budget_eligible": int(elig),
            "budget_rejected": int(cell["budget_rejected"]),
            "lot_rejected": int(cell["lot_rejected"]),
            "accepted": int(acc),
            "lot_reject_rate": float(cell["lot_rejected"] / elig) if elig > 0.0 else 0.0,
            "total_reject_rate": float((cell["budget_rejected"] + cell["lot_rejected"]) / cell["total"]),
            "mean_notional_utilization": float(cell["util_sum"] / acc) if acc > 0.0 else 0.0,
        }

    def to_dict(self) -> dict[str, Any]:
        by_slice: dict[str, dict[str, Any]] = {}
        slices = sorted({k[0] for k in self._cells})
        for sl in slices:
            by_slice[sl] = {pb: self.summary_for(sl, pb) for pb in PRICE_BUCKET_LABELS}
        payload = {
            "schema": "t0fp.wave3.lot_reject_telemetry.v1",
            "price_buckets": list(PRICE_BUCKET_LABELS),
            "by_pool_slice": by_slice,
        }
        assert_zero_security_codes(payload)
        return payload


__all__ = [
    "BOOK_MARKET_BOARDS",
    "BOOK_POOLS",
    "DEFAULT_ACK_LAG_NS",
    "DEFAULT_SEND_LAT_NS",
    "DEFAULT_TICK_SIZE_RMB",
    "EXPECTED_BOOK_JSON_SHA256",
    "EXPECTED_DEV_CATALOG_SHA256",
    "EXPECTED_EVAL_KERNEL_SHA256",
    "EXPECTED_WAVE_SPEC_SCHEMA_SHA256",
    "FEE_BP",
    "LatencyProfile",
    "LotRejectTelemetry",
    "MANDATORY_POOL_SLICES",
    "MIN_NOTIONAL_LEGACY_RMB",
    "MIN_NOTIONAL_SLICED_RMB",
    "OPP_L2_DEPTH_CAP_RATIO",
    "PRICE_BUCKET_LABELS",
    "PRIOR_TURNOVER_CAP_RATIO",
    "STRESS_ACK_LAG_NS",
    "SlicedBookImpactModel",
    "SlicedOrderSizingResult",
    "TARGET_TICKET_BUCKETS_RMB",
    "TARGET_TICKET_BUCKETS_V2_RMB",
    "extract_latency_quantile_ns",
    "load_stage0_latency_profile",
    "normalize_market_board",
    "price_to_bucket",
    "resolve_book_group_keys",
    "size_sliced_t0_order",
]
