"""窄腰模块共享契约、样本防火墙、有限样本统计标尺与运行时调用账本。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import IntEnum, StrEnum
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

import numpy as np
from scipy import stats

MINUTE_NS = 60_000_000_000
SECOND_NS = 1_000_000_000
DEV_MAX_DATE = "2025-09-30"
WARMUP_START_DATE = "2024-01-02"
WARMUP_END_DATE = "2024-06-28"
OOF_START_DATE = "2024-07-01"
INITIAL_EQUITY_RMB = 100_000_000.0
EQUITY_CONSERVATION_TOL_RMB = 1e-6  # 1 亿元级 float64 断言阈值 (>= 1e-7 元)
FEE_ROUNDTRIP_BP = 6.80  # 含双边佣金、过户费与卖出印花税的刚性税费基准
DEFAULT_RECEIPT_DELAY_NS = 50_000_000  # 50ms 回执延迟
CLOSE_FORCE_EXIT_NS = (14 * 60 + 55) * MINUTE_NS

OPENING_ANCHOR_SLOT_V5_NS = (9 * 60 + 35) * MINUTE_NS + 5 * SECOND_NS  # 09:35:05
OPENING_ANCHOR_SLOT_V5_ID = 2

# 19 槽位 v5 决策网格：在 09:35:00 与 09:40:00 之间补齐 09:35:05 黄金早盘锚点。
DECISION_CUTOFFS_NS_V5: tuple[int, ...] = (
    (9 * 60 + 31) * MINUTE_NS,
    (9 * 60 + 35) * MINUTE_NS,
    OPENING_ANCHOR_SLOT_V5_NS,
    (9 * 60 + 40) * MINUTE_NS,
    (9 * 60 + 45) * MINUTE_NS,
    (9 * 60 + 55) * MINUTE_NS,
    (10 * 60 + 5) * MINUTE_NS,
    (10 * 60 + 20) * MINUTE_NS,
    (10 * 60 + 35) * MINUTE_NS,
    (10 * 60 + 50) * MINUTE_NS,
    (11 * 60 + 5) * MINUTE_NS,
    (11 * 60 + 20) * MINUTE_NS,
    (13 * 60 + 5) * MINUTE_NS,
    (13 * 60 + 25) * MINUTE_NS,
    (13 * 60 + 50) * MINUTE_NS,
    (14 * 60 + 15) * MINUTE_NS,
    (14 * 60 + 35) * MINUTE_NS,
    (14 * 60 + 45) * MINUTE_NS,
    (14 * 60 + 50) * MINUTE_NS,
)

# 四段无重叠前向可加中价特质收益区间（与 panel.hpp::exit_decision_ns 0->5m->15m->60m->close 对齐）。
SEGMENT_NAMES: tuple[str, ...] = ("0_5m", "5_15m", "15_60m", "60m_close")
SEGMENT_DURATIONS_MIN: dict[str, float] = {
    "0_5m": 5.0,
    "5_15m": 10.0,
    "15_60m": 45.0,
    "60m_close": 120.0,
}

# 标准底仓模板标识（明确区分 90% 现货+10% 现金 与 100% 现货+0 现金）。
ALL_MKT_90_SPOT_10_CASH = "ALL_MKT_90_SPOT_10_CASH"
ALL_MKT_100_SPOT_0_CASH = "ALL_MKT_100_SPOT_0_CASH"
CSI1000_HEDGED_BASE = "CSI1000_HEDGED_BASE"
CSI500_HEDGED_BASE = "CSI500_HEDGED_BASE"
CONCENTRATED_CAPACITY_BASKET = "CONCENTRATED_CAPACITY_BASKET"

# 严格拦截 6 位 A 股证券代码出机或落入脱敏报告（含 004/602/606/609 预留号段）。
_SECURITY_CODE_RE = re.compile(
    r"(?<!\d)(?:000|001|002|003|004|300|301|302|600|601|602|603|605|606|609|688|689)\d{3}(?!\d)"
)


class SampleIsolationError(RuntimeError):
    """样本时间防火墙越界错误。"""


class SecurityCodeLeakError(RuntimeError):
    """脱敏产物检出 6 位证券代码错误。"""


class RuntimeTheaterError(RuntimeError):
    """标定参数未进入实际热循环或退化为常数兜底错误。"""


class BoardId(IntEnum):
    SSE_MAIN = 0  # 60xxxx (10%)
    SSE_STAR = 1  # 688xxx (20%)
    SZSE_MAIN = 2  # 000/001/002/003xxx (10%)
    SZSE_CHINEXT = 3  # 300/301/302xxx (20%)

    @property
    def label(self) -> str:
        return {
            BoardId.SSE_MAIN: "沪主板",
            BoardId.SSE_STAR: "科创板",
            BoardId.SZSE_MAIN: "深主板",
            BoardId.SZSE_CHINEXT: "创业板",
        }[self]

    @property
    def exchange(self) -> str:
        return "XSHG" if self in (BoardId.SSE_MAIN, BoardId.SSE_STAR) else "XSHE"

    @property
    def limit_pct(self) -> float:
        return 0.20 if self in (BoardId.SSE_STAR, BoardId.SZSE_CHINEXT) else 0.10


class Side(StrEnum):
    BUY_FIRST = "buy"
    SELL_FIRST = "sell"


class ExecutionAction(StrEnum):
    ACTIVE_SWEEP = "active_sweep"
    PASSIVE_POST_1L = "passive_post_1l"
    SKIP = "skip"


@dataclass(frozen=True)
class HorizonSegments:
    """单笔意图或样本的四段无重叠纯中价特质超额收益（bp）。"""

    seg_0_5m: float
    seg_5_15m: float
    seg_15_45m: float
    seg_45m_close: float

    def as_tuple(self) -> tuple[float, float, float, float]:
        return (self.seg_0_5m, self.seg_5_15m, self.seg_15_45m, self.seg_45m_close)

    def cumulative_through(self, seg_idx: int) -> float:
        vals = self.as_tuple()
        return float(sum(vals[: max(0, min(4, seg_idx + 1))]))


@dataclass(frozen=True)
class ArtifactHeader:
    """窄腰模块间交换表的不可变签名头。"""

    module_name: str
    schema: str
    max_date: str
    row_count: int
    payload_sha256: str
    created_at_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    mixed_container_io_filtered: bool = False

    def verify_dev_boundary(self, limit: str = DEV_MAX_DATE) -> None:
        if self.max_date > limit:
            raise SampleIsolationError(
                f"{self.module_name} 产物日期越界: max_date={self.max_date} > {limit}"
            )


@dataclass
class RuntimeInvocationLedger:
    """记录关键标定模块在真实执行循环中的调用次数与实际生效值样本。"""

    counts: dict[str, int] = field(default_factory=dict)
    samples: dict[str, list[float]] = field(default_factory=dict)
    max_samples_per_key: int = 2048

    def record(self, key: str, value: float | None = None) -> None:
        self.counts[key] = self.counts.get(key, 0) + 1
        if value is not None and math.isfinite(float(value)):
            buf = self.samples.setdefault(key, [])
            if len(buf) < self.max_samples_per_key:
                buf.append(float(value))
            else:
                idx = self.counts[key] % self.max_samples_per_key
                buf[idx] = float(value)

    def summary(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for k in sorted(self.counts.keys()):
            vals = self.samples.get(k, [])
            if vals:
                arr = np.asarray(vals, dtype=np.float64)
                out[k] = {
                    "count": int(self.counts[k]),
                    "n_samples": int(len(arr)),
                    "min": float(np.min(arr)),
                    "p10": float(np.quantile(arr, 0.10)),
                    "p50": float(np.quantile(arr, 0.50)),
                    "p90": float(np.quantile(arr, 0.90)),
                    "max": float(np.max(arr)),
                    "std": float(np.std(arr)),
                }
            else:
                out[k] = {"count": int(self.counts[k]), "n_samples": 0}
        return out

    def assert_active(
        self,
        required_keys: Sequence[str],
        *,
        require_non_constant: Sequence[str] = (),
        min_std: float = 1e-6,
    ) -> None:
        for key in required_keys:
            cnt = self.counts.get(key, 0)
            if cnt <= 0:
                raise RuntimeTheaterError(f"关键标定组件 {key!r} 在热循环中的调用次数为 0")
        for key in require_non_constant:
            vals = self.samples.get(key, [])
            if len(vals) < 2 or float(np.std(vals)) < min_std:
                raise RuntimeTheaterError(
                    f"关键标定组件 {key!r} 退化为常数兜底 (n={len(vals)}, std={np.std(vals) if vals else 0.0})"
                )


def assert_dev_max_date(dates: Sequence[str] | np.ndarray, *, max_allowed: str = DEV_MAX_DATE, context: str = "io") -> str:
    """加载后立即断言最高交易日不超过样本防火墙边界。"""
    if len(dates) == 0:
        raise SampleIsolationError(f"{context}: 日期序列为空")
    max_d = max(str(d)[:10] for d in dates)
    if max_d > max_allowed:
        raise SampleIsolationError(f"{context}: 检测到越界日期 {max_d} > {max_allowed}")
    return max_d


def assert_zero_security_codes(payload: Any, *, context: str = "receipt") -> None:
    """递归检查任意 JSON 可序列化对象，确保不含 6 位 A 股证券代码或 NaN/Inf。"""
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, allow_nan=False)
    hits = _SECURITY_CODE_RE.findall(text)
    if hits:
        uniq = sorted(set(hits))[:5]
        raise SecurityCodeLeakError(
            f"{context}: 检测到 {len(hits)} 处疑似 6 位证券代码命中（示例脱敏计数，首项长度={len(uniq[0])}）"
        )


def compute_tick_burden_bp(price_rmb: float | np.ndarray, tick_size: float = 0.01) -> float | np.ndarray:
    """计算最小报价单位（0.01 元）相对股价的单跳基点负担 tau_i。"""
    if isinstance(price_rmb, np.ndarray):
        arr = np.asarray(price_rmb, dtype=np.float64)
        return np.where(np.isfinite(arr) & (arr > 0.0), (tick_size / arr) * 1e4, np.nan)
    p = float(price_rmb)
    return (tick_size / p) * 1e4 if math.isfinite(p) and p > 0.0 else float("nan")


def classify_price_tick_tier(price_rmb: float) -> str:
    """按股价与最小跳数负担分三档。"""
    if not math.isfinite(price_rmb) or price_rmb <= 0.0:
        return "未知价格"
    if price_rmb < 5.0:
        return "<5元(高跳负)"
    if price_rmb <= 20.0:
        return "5-20元(中跳负)"
    return ">20元(低跳负)"


def classify_session_bucket(t_ns: int) -> str:
    """将纳秒日内时戳归入四个物理微观时段。"""
    sec_of_day = int(t_ns // SECOND_NS)
    if sec_of_day < 9 * 3600 + 45 * 60:
        return "09:30-09:45(早盘开盘)"
    if sec_of_day < 11 * 3600 + 31 * 60:
        return "09:45-11:30(上午盘中)"
    if sec_of_day < 13 * 3600 + 15 * 60:
        return "13:00-13:15(午盘开盘)"
    return "13:15-14:57(下午尾盘)"


def student_t_finite_sample_z(
    n_effective_days: int,
    *,
    alpha_family: float = 0.05,
    n_comparisons: int = 6,
    two_sided: bool = False,
) -> float:
    """基于 Student-t 分布的有限样本置信系数（样本天数越少，惩罚越严）。

    使用 Sidak 家族误差校正 alpha_sidak = 1 - (1 - alpha_family)^(1/K)，
    并乘预测误差放大因子 sqrt(1 + 1/T_eff)，确保严格大于渐近正态临界值。
    """
    t_eff = max(2, int(n_effective_days))
    k = max(1, int(n_comparisons))
    alpha_sidak = 1.0 - (1.0 - float(alpha_family)) ** (1.0 / float(k))
    tail = (alpha_sidak / 2.0) if two_sided else alpha_sidak
    df = max(4, t_eff - 1)
    z_inf = float(stats.norm.ppf(1.0 - tail))
    t_crit = float(stats.t.ppf(1.0 - tail, df=df))
    factor = math.sqrt(1.0 + 1.0 / float(t_eff))
    return max(z_inf, t_crit * factor)


def sha256_of_bytes(data: bytes) -> str:
    return sha256(data).hexdigest()


def sha256_of_file(path: Path) -> str:
    h = sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
