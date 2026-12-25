"""波次 3 联合 OOF 数据加载底座（wenjie_native_s3 + DevSealedCatalog <= 2025-09-30，零 SQL，AST 零裸读）。

核心不变量：
1. 沪市 (XSHG) 与深市 (XSHE) 严格分函数独立加载，绝不混池；
2. 所有大文件（Track A daily_priors_w3_* 67-87 MiB、daily_raw130_w3_* 66-91 MiB）走 256 MiB NativeS3；
3. 跨期 futures daily.parquet 经 materialize_truncated_parquet_slice 按 <= 2025-09-30 物理截断后只读回读；
4. 所有 Parquet 字节流统一经 DevSealedCatalog(max_date='2025-09-30') 解码；
5. 分钟特征严格按 grid `==` / wakeup `<=` 与 `fut_avail_ns - 60s <= decision_at_ns` 对齐（并每日抽样经
   align_wave3_minute_features_to_decisions 双重验真）；
6. 保留 l2_pre60s_* 原生 np.nan 与 l2_pre60s_valid_mask，严禁以 0.0 填充缺失 L2 槽。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date as _date
import gc
from hashlib import sha256
import json
import math
from pathlib import Path
import threading
from typing import Any, Mapping, Sequence

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    materialize_truncated_parquet_slice,
    validate_iso_date,
)
from research.t0_eval_fixture.eval_kernel import CausalLeakageError, infer_board
from research.t0_eval_fixture.wave3_factor_factory import (
    align_wave3_minute_features_to_decisions,
)
from research.t0_relay_ledger.dynamic_t1_ledger import compute_limit_prices
from research.t0_track_b.panel_v4_schema import (
    AM_EXIT_SESS_NS,
    AM_WAKE_MAX_NS,
    PM_EXIT_SESS_NS,
    exit_decision_ns_v4,
)
from research.t0_track_b.panel_v2_schema import (
    AUCTION_TWO_SEG_COLS,
    BASE_SNAPSHOT_V2_COLS,
    CUTOFF_L2_FEATURE_COLS,
    DECISION_CUTOFFS_NS_V2,
    ETF_159_LEAD_COLS,
    FLAG_BOOK_VALID,
    FLAG_ENTRY_1M_BUY_LOCKED,
    FLAG_ENTRY_1M_SELL_LOCKED,
    FLAG_ENTRY_NEXT_BUY_LOCKED,
    FLAG_ENTRY_NEXT_SELL_LOCKED,
    FLAG_IS_ST,
    FLAG_L1_HALTED,
    HORIZON_NAMES_V2,
    exit_1m_buy_bit,
    exit_1m_sell_bit,
    exit_decision_ns_v2,
    exit_next_buy_bit,
    exit_next_sell_bit,
)
from research.t0_wave1_xshg.panel_runner import PayloadNativeS3
from research.t0_wave1_xshg.panel_schema import (
    CAUSAL_SNAPSHOT_FEATURE_COLS,
    DECISION_CUTOFFS_NS,
    HORIZON_NAMES,
    exit_decision_ns as exit_decision_ns_v1,
)
from research.t0_wave2.dual_base_synthesis_v1 import (
    BRIDGE_DAILY_ALPHA_COLS,
    BRIDGE_MINUTE_FUTURES_COLS,
    BRIDGE_MINUTE_STOCK_COLS,
)
from research.t0_wave3_synth.split_regime_lgbm import (
    FUTURES_BAR_LAG_STEP_NS,
    FeaturePluginRegistry,
    L2_PRE60S_VALID_MASK_COL,
    UNLOCK_093505_NS,
    W3_MINUTE_PLUGIN_COLS,
    _malloc_trim_os,
    assert_minute_bridge_clock_gate,
    build_default_feature_registry,
)

SECOND_NS = 1_000_000_000
MINUTE_NS = 60 * SECOND_NS
LARGE_S3_MAX_BYTES = 256 * 1024 * 1024

# 已封存 wenjie S3 资产前缀（全部 <= 2025-09-30 或经物理截断）
S3_XSHG_SNAP_V1 = "outputs/sirui/trials/t0fp-wave1-snap-20261222"
S3_XSHG_SNAP_V3 = "outputs/sirui/trials/t0fp-wave4-xshg-snap-v3-20261224"
S3_XSHG_SNAP_V4 = "outputs/sirui/trials/t0fp-wave4-xshg-snap-v4-20261224"
S3_XSHG_L2_V2 = "outputs/sirui/trials/t0fp-wave3-xshg-l2-v2-20261223"
S3_XSHG_L2_V3 = "outputs/sirui/trials/t0fp-wave4-xshg-l2-v3-20261224"
S3_XSHE_SNAP_V2 = "outputs/sirui/trials/t0fp-trackb-xshe-snap-v2-20261223"
S3_XSHE_SNAP_V3 = "outputs/sirui/trials/t0fp-wave4-xshe-snap-v3-20261224"
S3_XSHE_SNAP_V4 = "outputs/sirui/trials/t0fp-wave4-xshe-snap-v4-20261224"
S3_XSHE_L2_V2 = "outputs/sirui/trials/t0fp-trackb-xshe-l2-v2-20261223"
S3_XSHE_L2_V3 = "outputs/sirui/trials/t0fp-wave4-xshe-l2-v3-20261224"

SNAP_V4_SCHEMA_TAG = "snap_v4_448b"
FLAG_OPEN5M_RCLOCK_TIMELY = 1 << 7  # 128 / 0x80
UNLOCK_093000_NS = 34_200_000_000_000  # 09:30:00
OPEN_0930_NS = 34_200_000_000_000  # 09:30:00
AM_END_NS = 41_400_000_000_000  # 11:30:00
PM_START_NS = 46_800_000_000_000  # 13:00:00
PM_WAKE_MAX_V2_NS = 53_640_000_000_000  # 14:54:00
PM_WAKE_MAX_V4_NS = 53_700_000_000_000  # 14:55:00
AM_EXIT_SESS_V4_NS = AM_EXIT_SESS_NS  # 11:29:00
PM_EXIT_SESS_V4_NS = PM_EXIT_SESS_NS  # 14:56:00
LUNCH_GAP_NS = 5_400_000_000_000  # 90 minutes
DEFAULT_W4_MINUTE_MAX_STALENESS_NS = 90_000_000_000  # 90 seconds

SNAP_V4_PRE_SWEEP_COLS: tuple[str, ...] = (
    "pre_buy_sweep_25k_bp",
    "pre_buy_sweep_100k_bp",
    "pre_sell_sweep_25k_bp",
    "pre_sell_sweep_100k_bp",
)
SNAP_V4_RCLOCK_FEATURE_COLS: tuple[str, ...] = (
    "open_gap_rclock_bp",
    "rclock_5m_upper_wick_ratio",
    "rclock_5m_lower_wick_ratio",
    "rclock_5m_turn_surge_ratio",
)
W4_UNIFIED_CONTEXT_COLS: tuple[str, ...] = (
    "is_wakeup",
    "trig_wake_turnover",
    "trig_wake_price_pulse",
    "trig_wake_l10_imb",
    "minutes_since_0930",
)
ALL_6_BETA_H_HORIZONS: tuple[str, ...] = (
    "3m",
    "5m",
    "15m",
    "30m",
    "60m",
    "session_end",
)
ALL_6_BETA_H_COLS: tuple[str, ...] = tuple(f"beta_h_{h}" for h in ALL_6_BETA_H_HORIZONS)

_HORIZON_V4_DELTA_NS: tuple[int, ...] = (
    3 * 60 * 1_000_000_000,
    5 * 60 * 1_000_000_000,
    15 * 60 * 1_000_000_000,
    30 * 60 * 1_000_000_000,
    60 * 60 * 1_000_000_000,
    0,
)


def _exit_decision_ns_v4(t_dec_ns: np.ndarray, horizon_idx: int) -> np.ndarray:
    """Snap v4 退出决策时钟，严格逐分支镜像 panel_v4_schema.py::exit_decision_ns_v4 与 C++ panel.hpp::exit_decision_ns。"""
    t = np.asarray(t_dec_ns, dtype=np.int64)
    return np.asarray(exit_decision_ns_v4(t, int(horizon_idx)), dtype=np.int64)


def _continuous_minutes_since_0930(dec_ns: np.ndarray) -> np.ndarray:
    """计算连续竞价分钟数（09:30 -> 0, 11:30 -> 120, 13:00 -> 120, 14:55 -> 235）。"""
    t = np.asarray(dec_ns, dtype=np.int64)
    mins = np.where(
        t >= PM_START_NS,
        (t - OPEN_0930_NS - LUNCH_GAP_NS) / 60_000_000_000.0,
        (t - OPEN_0930_NS) / 60_000_000_000.0,
    )
    return np.clip(mins, 0.0, 240.0).astype(np.float32)


def _is_eclock_0935_gated_col(name: str, unlock_ns: int = 0) -> bool:
    """判定是否属于受 FLAG_OPEN5M_RCLOCK_TIMELY 门禁约束的 >=09:35:05 静态 E-clock 列。"""
    n_low = str(name).lower()
    if n_low.startswith("rclock_5m_") or n_low == "open_gap_rclock_bp":
        return False
    if int(unlock_ns) >= UNLOCK_093505_NS:
        return True
    if n_low == "morning_szse344_prior_score_decayed":
        return True
    if n_low.endswith("_0935") or "__win_0930_0935" in n_low or n_low.startswith("sse340_"):
        return True
    return False


def _detect_snap_v4_table(snap_tbl: pa.Table, snap_prefix: str) -> bool:
    """检测面板表或前缀是否为 Snap v4 (448B / 68 cols / t0fp_panel_schema=snap_v4_448b)。"""
    p_low = str(snap_prefix).lower()
    if "snap-v4" in p_low or "snap_v4" in p_low or p_low.endswith("-v4"):
        return True
    meta = snap_tbl.schema.metadata or {}
    raw_tag = meta.get(b"t0fp_panel_schema") or meta.get("t0fp_panel_schema")
    if raw_tag is not None:
        tag_s = raw_tag.decode("utf-8", errors="ignore") if isinstance(raw_tag, (bytes, bytearray)) else str(raw_tag)
        if tag_s.strip().lower() == SNAP_V4_SCHEMA_TAG:
            return True
    cols = set(snap_tbl.schema.names)
    if any(c in cols for c in (*SNAP_V4_PRE_SWEEP_COLS, *SNAP_V4_RCLOCK_FEATURE_COLS)):
        return True
    return False

SNAP_V3_CAUSAL_DEPTH_COLS: tuple[str, ...] = (
    "pre_d10_ask_rmb",
    "pre_d10_bid_rmb",
)
SNAP_V3_POST_ENTRY_FORBIDDEN_FEATURE_COLS: frozenset[str] = frozenset({
    "entry_next_d10_ask_rmb",
    "entry_next_d10_bid_rmb",
})


def assert_no_post_entry_depth_leakage(feature_names: Sequence[str]) -> None:
    """严禁 Snap v3 事后 t0+3s 十档深度字段 entry_next_d10_* 进入决策特征矩阵 X。"""
    leaked = [
        str(c)
        for c in feature_names
        if str(c) in SNAP_V3_POST_ENTRY_FORBIDDEN_FEATURE_COLS or str(c).startswith("entry_next_d10_")
    ]
    if leaked:
        raise CausalLeakageError(
            f"Snap v3 事后深度泄漏违约：严禁 {leaked} 进入决策特征矩阵 X"
        )
S3_W2_XSHE_BRIDGE = "outputs/sirui/imported/wangly/t0fp-wave2/track-c-xshe-clean-bridge-20261223"
S3_W3_TRACK_A = "outputs/sirui/imported/wangly/t0fp-wave3/track-a-factors-20261223"
S3_W3_TRACK_A_RAW130_V2 = "outputs/sirui/imported/wangly/t0fp-wave3/track-a-raw130-v2-20261223"
S3_PRIOR_300_2000_JSON = "outputs/sirui/published/rqdata-index-components/t0fp-prior-300-2000-dev-20261222/prior_300_2000_dev.json"
S3_RQ_COMPONENTS_PREFIX = "outputs/sirui/published/rqdata-index-components/rq-components-202312-202610-r01/index_components"
S3_CSI2000_WEIGHTS_PREFIX = "outputs/sirui/published/barra-pit-rescued-20261207/daily_ref/csi2000_weights"
S3_BARRA_PIT_DAILY_REF_STOCK = "outputs/sirui/published/barra-pit-rescued-20261207/daily_ref/stock"
S3_FUTURES_ROOT = "outputs/sirui/published/rqdata-futures-contracts/rq-futures-contracts-20261102-r01"

HORIZON_MINUTES_MAP: dict[str, int] = {
    "3m": 3,
    "5m": 5,
    "15m": 15,
    "30m": 30,
    "60m": 60,
}

# 从已发布的 XSHG/XSHE 面板文件名列出标准交易日历（严格 <= 2025-09-30）
WARMUP_START_DATE = "2024-01-02"
WARMUP_END_DATE = "2024-06-28"
OOF_START_DATE = "2024-07-01"
OOF_END_DATE = "2025-09-30"


def _norm_code6(raw: Any) -> str:
    s = str(raw).strip()
    if "." in s:
        s = s.split(".", 1)[0]
    return s[:6]


def _norm_date10(raw: Any) -> str:
    return str(raw).strip()[:10]


def _arrow_col_dict_encode(col: pa.Array | pa.ChunkedArray) -> tuple[list[str], np.ndarray]:
    """用 Arrow C++ 字典编码将百万行字符串/日期列转为 (唯一值列表, int32 索引数组)，彻底消除 Python 逐行循环。"""
    if isinstance(col, pa.ChunkedArray):
        arr = col.combine_chunks()
    else:
        arr = col
    if pa.types.is_dictionary(arr.type):
        vocab_raw = arr.dictionary.to_pylist()
        idx_arr = arr.indices.to_numpy(zero_copy_only=False).astype(np.int32, copy=False)
        return [str(v) for v in vocab_raw], idx_arr
    if pa.types.is_string(arr.type) or pa.types.is_large_string(arr.type):
        enc = pc.dictionary_encode(arr)
        vocab_raw = enc.dictionary.to_pylist()
        idx_arr = enc.indices.to_numpy(zero_copy_only=False).astype(np.int32, copy=False)
        return [str(v) for v in vocab_raw], idx_arr
    enc = pc.dictionary_encode(pc.cast(arr, pa.string()))
    vocab_raw = enc.dictionary.to_pylist()
    idx_arr = enc.indices.to_numpy(zero_copy_only=False).astype(np.int32, copy=False)
    return [str(v) for v in vocab_raw], idx_arr


def _arrow_codes_to_vocab_and_idx(col: pa.Array | pa.ChunkedArray) -> tuple[list[str], np.ndarray]:
    vocab_raw, idx_arr = _arrow_col_dict_encode(col)
    return [_norm_code6(v) for v in vocab_raw], idx_arr


class LargeObjectNativeS3(PayloadNativeS3):
    """支持最高 256 MiB 单对象读取的 wenjie NativeS3 只读客户端。"""

    def __init__(self, bucket: str = "wenjie", *, max_bytes: int = LARGE_S3_MAX_BYTES) -> None:
        super().__init__(bucket=bucket)
        self.bucket = str(bucket)
        self.max_bytes = int(max_bytes)

    def get_large(self, key: str, *, missing: bool = False) -> bytes | None:
        res = self._call(
            self._raw_request,
            "GET",
            self._ctrl.object_path(key),
            missing=missing,
            max_bytes=self.max_bytes,
        )
        return None if res is None else res[0]

    def list_all_parquet_keys(self, prefix: str) -> list[str]:
        p = prefix.rstrip("/") + "/"
        out: list[str] = []
        token: str | None = None
        while True:
            params: dict[str, Any] = {"list-type": "2", "prefix": p, "max-keys": "1000"}
            if token:
                params["continuation-token"] = token
            files, _dirs, next_tok = self._call(self._ctrl.list_level, p, 1000)
            out.extend(f for f in files if f.endswith(".parquet"))
            if not next_tok:
                break
            token = next_tok
            break
        return sorted(set(out))


class LocalMirrorNativeS3:
    """只读本地目录镜像适配器（供 wangly 等无 wenjie S3 凭据节点按 --local-s3-root 零外发读取字节流）。"""

    def __init__(
        self,
        root_dir: str | Path,
        *,
        bucket: str = "local_mirror",
        max_bytes: int = LARGE_S3_MAX_BYTES,
    ) -> None:
        root_p = Path(root_dir).resolve()
        if not root_p.is_dir():
            raise FileNotFoundError(f"local_s3_root 目录不存在: {root_p}")
        self.root_dir = root_p
        self.bucket = str(bucket)
        self.max_bytes = int(max_bytes)

    def _resolve_key(self, key: str) -> Path:
        raw = str(key).replace("\\", "/").lstrip("/")
        parts = [p for p in raw.split("/") if p]
        if any(p == ".." for p in parts):
            raise ValueError(f"非法 S3 key 路径穿越: {key!r}")
        cand = (self.root_dir / "/".join(parts)).resolve()
        try:
            cand.relative_to(self.root_dir)
        except ValueError as exc:
            raise ValueError(f"非法 S3 key 逃逸 root_dir: {key!r}") from exc
        return cand

    def get(self, key: str, *, missing: bool = False) -> bytes | None:
        p = self._resolve_key(key)
        if not p.is_file():
            if missing:
                return None
            raise FileNotFoundError(f"LocalMirrorNativeS3 缺少对象: {key}")
        sz = int(p.stat().st_size)
        if sz > self.max_bytes:
            raise ValueError(f"对象 {key} 大小 {sz} 超过 max_bytes={self.max_bytes}")
        return p.read_bytes()

    def get_large(self, key: str, *, missing: bool = False) -> bytes | None:
        return self.get(key, missing=missing)

    def head(self, key: str) -> dict[str, Any] | None:
        p = self._resolve_key(key)
        if not p.is_file():
            return None
        sz = int(p.stat().st_size)
        return {"key": str(key).replace("\\", "/").lstrip("/"), "bytes": sz, "etag": f"local-{sz}"}

    def list_level(self, prefix: str, limit: int = 1000) -> tuple[list[str], list[str], str | None]:
        norm = str(prefix).replace("\\", "/").lstrip("/")
        target = self._resolve_key(norm.rstrip("/")) if norm.rstrip("/") else self.root_dir
        if not target.is_dir():
            return [], [], None
        files: list[str] = []
        dirs: list[str] = []
        base_prefix = norm.rstrip("/")
        for child in sorted(target.iterdir(), key=lambda x: x.name):
            rel = f"{base_prefix}/{child.name}" if base_prefix else child.name
            if child.is_dir():
                dirs.append(rel + "/")
            elif child.is_file():
                files.append(rel)
            if len(files) + len(dirs) >= int(limit):
                break
        return files, dirs, None

    def list_all_parquet_keys(self, prefix: str) -> list[str]:
        norm = str(prefix).replace("\\", "/").lstrip("/").rstrip("/")
        target = self._resolve_key(norm) if norm else self.root_dir
        if not target.is_dir():
            return []
        out: list[str] = []
        for p in sorted(target.rglob("*.parquet")):
            if p.is_file():
                out.append(p.resolve().relative_to(self.root_dir).as_posix())
        return sorted(set(out))


def make_wave4_readonly_s3(
    local_s3_root: str | Path | None = None,
    *,
    bucket: str = "wenjie",
    max_bytes: int = LARGE_S3_MAX_BYTES,
) -> LargeObjectNativeS3 | LocalMirrorNativeS3:
    import os as _os

    eff_root = local_s3_root if local_s3_root is not None else (_os.environ.get("SIRUI_LOCAL_S3_ROOT") or None)
    if eff_root:
        return LocalMirrorNativeS3(eff_root, bucket=str(bucket), max_bytes=int(max_bytes))
    return LargeObjectNativeS3(str(bucket), max_bytes=int(max_bytes))


def list_trading_dates_from_s3(
    s3: LargeObjectNativeS3,
    *,
    max_date: str = DEV_MAX_DATE,
) -> list[str]:
    """从 wenjie 封存面板分片列出严格 <= max_date 的沪深共同交易日历。"""
    max_d = validate_iso_date(max_date)
    xshg_files, _d1, _t1 = s3.list_level(S3_XSHG_SNAP_V1 + "/", limit=1000)
    xshe_files, _d2, _t2 = s3.list_level(S3_XSHE_SNAP_V2 + "/", limit=1000)
    sh_days = {Path(k).stem for k in xshg_files if k.endswith(".parquet") and len(Path(k).stem) == 10}
    sz_days = {Path(k).stem for k in xshe_files if k.endswith(".parquet") and len(Path(k).stem) == 10}
    common = sorted(d for d in (sh_days & sz_days) if d <= max_d)
    if not common:
        raise RuntimeError("未能从 wenjie S3 获取共同交易日历")
    return common


def build_authoritative_plugin_registry(
    unlock_map: Mapping[str, int],
    *,
    strict: bool = True,
) -> FeaturePluginRegistry:
    """构建注入轨 A 权威列级解锁时钟映射的 FeaturePluginRegistry（覆盖泛 *raw130* 默认后缀）。"""
    reg = build_default_feature_registry()
    reg.set_authoritative_unlock_map(unlock_map, strict=strict)
    # 补充未在默认注册表登记但存在于权威解锁清单中的 Track A 日频 / raw130 列
    for col, u_ns in unlock_map.items():
        if reg.get(col) is None:
            fam = "w3_raw130_sidecar" if "raw130" in col.lower() else "w3_track_a_daily"
            reg.register_plugin_column(
                col,
                family=fam,
                regime_scope="both",
                unlock_clock_ns=int(u_ns),
                source_tag="wave3_track_a_authoritative",
            )
    # 补全 XSHG Snap v1 独有撤单不对称列
    for col in ("snap_cancel_asym_15s", "snap_cancel_asym_60s"):
        if reg.get(col) is None:
            reg.register_plugin_column(col, family="order_flow", regime_scope="both", unlock_clock_ns=0, source_tag="panel_v1")
    # 登记 Snap v4 因果 R-clock 特征与统一盘中树上下文列
    if reg.get("open_gap_rclock_bp") is None:
        reg.register_plugin_column(
            "open_gap_rclock_bp",
            family="snap_v4_rclock",
            regime_scope="both",
            unlock_clock_ns=UNLOCK_093000_NS,
            source_tag="snap_v4_rclock",
        )
    for col in ("rclock_5m_upper_wick_ratio", "rclock_5m_lower_wick_ratio", "rclock_5m_turn_surge_ratio"):
        if reg.get(col) is None:
            reg.register_plugin_column(
                col,
                family="snap_v4_rclock",
                regime_scope="both",
                unlock_clock_ns=0,
                source_tag="snap_v4_rclock",
            )
    for col in W4_UNIFIED_CONTEXT_COLS:
        if reg.get(col) is None:
            reg.register_plugin_column(
                col,
                family="w4_unified_context",
                regime_scope="both",
                unlock_clock_ns=0,
                source_tag="w4_unified_context",
            )
    return reg


def _vectorized_align_minute_table(
    *,
    dec_codes: np.ndarray,
    dec_ns: np.ndarray,
    dec_is_grid: np.ndarray,
    min_table: pa.Table,
    feat_cols: Sequence[str],
    day_str: str,
    spot_check_fn_enabled: bool = True,
    enforce_same_half_day: bool = False,
    max_staleness_ns: int | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]:
    """按单股分钟轴严格因果对齐 minute_features 至决策时刻。

    - grid (`trigger_kind == 0`): 严格要求 `bar_end_ns == decision_at_ns`（缺失填 NaN）
    - wakeup (`trigger_kind != 0`): 严格要求 `max(bar_end_ns <= decision_at_ns)`
    - 双重检验: `fut_avail_ns - 60s <= decision_at_ns`（违规立即抛 CausalLeakageError）
    - 波次 4 可选午休防火墙 (`enforce_same_half_day=True`) 与新鲜度上限 (`max_staleness_ns=90s`)：
      午后决策严禁匹配上午 bar，超新鲜度上限旧 bar 置 NaN。
    """
    n_dec = len(dec_ns)
    n_f = len(feat_cols)
    out = np.full((n_dec, n_f), np.nan, dtype=np.float32)
    aligned_bar = dec_ns.copy()
    aligned_fut = dec_ns.copy()  # 无命中行置为安全占位，命中行以实际 fut_avail_ns 严格校验

    if min_table.num_rows == 0 or n_dec == 0:
        return out, aligned_bar, aligned_fut, {"hit_rows": 0, "miss_rows": int(n_dec), "spot_checked": False}

    m_vocab, m_vidx = _arrow_codes_to_vocab_and_idx(min_table["code"])
    m_bar = min_table["bar_end_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    m_fut = min_table["fut_avail_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    feat_src = [min_table[c].to_numpy(zero_copy_only=False).astype(np.float32, copy=False) for c in feat_cols]

    # 构建共享整数 cid 映射：只处理 ~2800 个唯一证券名，百万行全走 NumPy int64
    STRIDE = 100_000_000_000_000  # 1e14 ns (~27.7h)，远超单日 ns (8.64e13)
    code_to_cid = {c: i for i, c in enumerate(sorted(set(m_vocab)))}
    m_vmap = np.fromiter((code_to_cid[c] for c in m_vocab), dtype=np.int64, count=len(m_vocab))
    m_cid = m_vmap[m_vidx]
    m_key = m_cid * STRIDE + m_bar
    m_ord = np.argsort(m_key, kind="mergesort")
    m_key_s = m_key[m_ord]
    m_cid_s = m_cid[m_ord]
    m_bar_s = m_bar[m_ord]
    m_fut_s = m_fut[m_ord]

    # 仅对 dec_codes 的唯一证券做字典查表（若传入为普通 object 数组，用 np.unique 降到 ~2800 次 dict 查询）
    d_uniq, d_inv = np.unique(dec_codes, return_inverse=True)
    d_umap = np.fromiter((code_to_cid.get(str(c), -1) for c in d_uniq), dtype=np.int64, count=len(d_uniq))
    d_cid = d_umap[d_inv]
    has_code = d_cid >= 0
    q_key = np.where(has_code, d_cid * STRIDE + dec_ns, -1)
    pos = np.searchsorted(m_key_s, q_key, side="right") - 1
    pos_safe = np.clip(pos, 0, len(m_key_s) - 1)

    same_code = has_code & (pos >= 0) & (m_cid_s[pos_safe] == d_cid)
    grid_hit = same_code & dec_is_grid & (m_bar_s[pos_safe] == dec_ns)
    wake_hit = same_code & (~dec_is_grid) & (m_bar_s[pos_safe] <= dec_ns)
    hit = grid_hit | wake_hit

    lunch_blocked = 0
    stale_blocked = 0
    if np.any(hit) and (enforce_same_half_day or max_staleness_ns is not None):
        matched_bar = m_bar_s[pos_safe]
        if enforce_same_half_day:
            dec_is_pm = dec_ns >= PM_START_NS
            bar_is_pm = matched_bar >= PM_START_NS
            dec_is_am = dec_ns <= AM_END_NS
            bar_is_am = matched_bar <= AM_END_NS
            same_half = (dec_is_pm & bar_is_pm) | (dec_is_am & bar_is_am)
            lunch_blocked = int(np.count_nonzero(hit & (~same_half)))
            hit = hit & same_half
        if max_staleness_ns is not None:
            age_ns = dec_ns - matched_bar
            fresh_ok = (age_ns >= 0) & (age_ns <= np.int64(max_staleness_ns))
            stale_blocked = int(np.count_nonzero(hit & (~fresh_ok)))
            hit = hit & fresh_ok

    if np.any(hit):
        hp = pos_safe[hit]
        aligned_bar[hit] = m_bar_s[hp]
        aligned_fut[hit] = m_fut_s[hp]
        src_ord = m_ord[hp]
        for j, src in enumerate(feat_src):
            out[hit, j] = src[src_ord]
        # 硬闸：100% 命中行核验 bar_end_ns 与 fut_avail_ns - 60s <= decision_at_ns
        fut_ok = (aligned_fut[hit] - FUTURES_BAR_LAG_STEP_NS) <= dec_ns[hit]
        if not np.all(fut_ok):
            bad_i = int(np.flatnonzero(hit)[int(np.flatnonzero(~fut_ok)[0])])
            raise CausalLeakageError(
                f"[{day_str}] 分钟期指可得时钟违约: fut_avail_ns-60s={int(aligned_fut[bad_i]-FUTURES_BAR_LAG_STEP_NS)} > "
                f"decision_at_ns={int(dec_ns[bad_i])}"
            )
        assert_minute_bridge_clock_gate(
            decision_at_ns=dec_ns[hit],
            bar_end_ns=aligned_bar[hit],
            fut_avail_ns=aligned_fut[hit],
        )

    # 每日对首只命中证券调用权威函数 align_wave3_minute_features_to_decisions 双重对拍（仅针对 w3 分钟列）
    spot_checked = False
    w3_cols_present = [c for c in feat_cols if c in W3_MINUTE_PLUGIN_COLS]
    if spot_check_fn_enabled and w3_cols_present and np.any(hit):
        sample_cid = int(d_cid[int(np.flatnonzero(hit)[0])])
        m_sub = np.flatnonzero(m_cid_s == sample_cid)
        d_sub = np.flatnonzero((d_cid == sample_cid) & dec_is_grid)
        if len(m_sub) > 0 and len(d_sub) > 0:
            _, u_b_idx = np.unique(m_bar_s[m_sub], return_index=True)
            m_u = m_sub[u_b_idx]
            if len(m_u) >= 2:
                feat_dict = {
                    c: feat_src[feat_cols.index(c)][m_ord[m_u]].astype(np.float64)
                    for c in w3_cols_present[:3]
                }
                gated_ref, _, _, _ = align_wave3_minute_features_to_decisions(
                    bar_end_ns=m_bar_s[m_u],
                    fut_avail_ns=m_fut_s[m_u],
                    minute_features=feat_dict,
                    decision_at_ns=dec_ns[d_sub],
                    decision_mode="grid",
                )
                for c, ref_v in gated_ref.items():
                    j = feat_cols.index(c)
                    got_v = out[d_sub, j].astype(np.float64)
                    both = np.isfinite(ref_v) & np.isfinite(got_v)
                    if np.any(both) and not np.allclose(ref_v[both], got_v[both], rtol=1e-5, atol=1e-5):
                        raise RuntimeError(f"[{day_str}] cid={sample_cid} 分钟对齐与 align_wave3_minute_features_to_decisions 不一致: {c}")
                spot_checked = True

    return out, aligned_bar, aligned_fut, {
        "hit_rows": int(np.count_nonzero(hit)),
        "miss_rows": int(n_dec - np.count_nonzero(hit)),
        "lunch_blocked_rows": int(lunch_blocked),
        "stale_blocked_rows": int(stale_blocked),
        "spot_checked": spot_checked,
    }


class _CompactDailyLookup:
    """低内存 (date_idx, code_str) -> float32[p] 查表器。"""

    def __init__(
        self,
        s3: LargeObjectNativeS3,
        catalog: DevSealedCatalog,
        key: str,
        value_cols: Sequence[str],
        date_to_idx: Mapping[str, int],
        *,
        optional_cols: Sequence[str] = (),
    ) -> None:
        raw = s3.get_large(key, missing=False)
        assert raw is not None
        opt_unique = [c for c in dict.fromkeys(optional_cols) if c not in value_cols]
        present_opt: list[str] = []
        if opt_unique:
            avail_names = set(catalog.schema_names(raw, source_label=key))
            present_opt = [c for c in opt_unique if c in avail_names]
        all_target_cols = list(dict.fromkeys([*value_cols, *opt_unique]))
        req_cols = list(dict.fromkeys(["date", "code", *value_cols, *present_opt]))
        tbl = catalog.read_parquet_bytes(
            raw,
            columns=req_cols,
            source_label=key,
            date_col="date",
        )
        del raw
        d_vocab, d_vidx = _arrow_col_dict_encode(tbl["date"])
        c_vocab, c_vidx = _arrow_codes_to_vocab_and_idx(tbl["code"])
        d_target_map = np.fromiter(
            (date_to_idx.get(_norm_date10(dv), -1) for dv in d_vocab),
            dtype=np.int32,
            count=len(d_vocab),
        )
        d_idxs = d_target_map[d_vidx]
        keep_mask = d_idxs >= 0
        keep_pos = np.flatnonzero(keep_mask)
        self.value_cols = tuple(all_target_cols)
        if len(keep_pos) == 0:
            self.mat = np.zeros((0, len(all_target_cols)), dtype=np.float32)
            self.code_to_id: dict[str, int] = {}
            self.n_c = 1
            self.lut = np.full(len(date_to_idx), -1, dtype=np.int32)
        else:
            tbl_col_set = set(tbl.schema.names)
            mat_cols = [
                (
                    tbl[c].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)[keep_pos]
                    if c in tbl_col_set
                    else np.full(len(keep_pos), np.nan, dtype=np.float32)
                )
                for c in all_target_cols
            ]
            self.mat = np.column_stack(mat_cols)
            d_keep = d_idxs[keep_pos].astype(np.int64, copy=False)
            c_keep = c_vidx[keep_pos]
            uniq_c = sorted(set(c_vocab))
            self.code_to_id = {c: i for i, c in enumerate(uniq_c)}
            c_remap = np.fromiter((self.code_to_id[c] for c in c_vocab), dtype=np.int64, count=len(c_vocab))
            c_keep_id = c_remap[c_keep]
            self.n_c = max(1, len(uniq_c))
            self.lut = np.full(len(date_to_idx) * self.n_c, -1, dtype=np.int32)
            self.lut[d_keep * self.n_c + c_keep_id] = np.arange(len(keep_pos), dtype=np.int32)
        del tbl

    def lookup_day(self, day_idx: int, codes: Sequence[str] | np.ndarray) -> np.ndarray:
        n = len(codes)
        p = len(self.value_cols)
        out = np.full((n, p), np.nan, dtype=np.float32)
        if self.mat.shape[0] == 0 or n == 0:
            return out
        base = int(day_idx) * self.n_c
        c_arr = np.asarray(codes, dtype=object) if not isinstance(codes, np.ndarray) else codes
        u_codes, u_inv = np.unique(c_arr, return_inverse=True)
        u_map = np.fromiter((self.code_to_id.get(str(c), -1) for c in u_codes), dtype=np.int64, count=len(u_codes))
        cids = u_map[u_inv]
        ok_c = cids >= 0
        if not np.any(ok_c):
            return out
        pos = np.full(n, -1, dtype=np.int32)
        pos[ok_c] = self.lut[base + cids[ok_c]]
        ok_r = pos >= 0
        if np.any(ok_r):
            out[ok_r] = self.mat[pos[ok_r]]
        return out


@dataclass
class MarketPanelBundle:
    """单市场（XSHE 或 XSHG）物理隔离、紧凑 float32 面板包。"""

    market: str
    dates: tuple[str, ...]
    feature_names: tuple[str, ...]
    X: np.ndarray  # float32, shape (N, P), 保留 L2 原生 np.nan 并含 l2_pre60s_valid_mask
    l2_valid_mask: np.ndarray  # float32, shape (N,)
    day_idx: np.ndarray  # int32
    code_id: np.ndarray  # int32
    codes_vocab: tuple[str, ...]
    board_code: np.ndarray  # uint8: 0=60, 1=688, 2=00, 3=300
    slot_id: np.ndarray  # uint8
    trigger_kind: np.ndarray  # uint8: 0=grid, !=0=wakeup
    decision_at_ns: np.ndarray  # int64
    state_flags: np.ndarray  # uint8
    pre_bid1: np.ndarray  # float32
    pre_ask1: np.ndarray  # float32
    last_price: np.ndarray  # float32
    turnover_1m_rmb: np.ndarray  # float32
    turnover_3m_rmb: np.ndarray  # float32
    entry_1m_vwap: np.ndarray  # float32
    entry_1m_volume: np.ndarray  # float32
    entry_next_snap_bid1: np.ndarray  # float32 (XSHG=NaN)
    entry_next_snap_ask1: np.ndarray  # float32 (XSHG=NaN)
    entry_buy_sweep_extra_bp: np.ndarray  # float32 (XSHG=NaN)
    entry_sell_sweep_extra_bp: np.ndarray  # float32 (XSHG=NaN)
    spread_bp: np.ndarray  # float32
    snap_l10_imb: np.ndarray  # float32
    snap_flow_signed_15s: np.ndarray  # float32
    snap_flow_signed_60s: np.ndarray  # float32
    snap_book_slope_buy: np.ndarray  # float32
    snap_book_slope_sell: np.ndarray  # float32
    dist_to_limit_up_bp: np.ndarray  # float32
    dist_to_limit_down_bp: np.ndarray  # float32
    beta_20d_mkt: np.ndarray  # float32
    beta_h_by_horizon: dict[str, np.ndarray]  # h -> float32 (N,)
    exit_data_by_horizon: dict[str, dict[str, np.ndarray]]  # h -> {bid1, ask1, vwap_1m, next_bid1, next_ask1, buy_locked, sell_locked, exit_at_ns}
    daily_close_marks: dict[str, dict[str, float]]  # date -> code -> close_px
    daily_turnover_3m: dict[str, dict[str, float]]  # date -> code -> median_3m_turnover
    daily_vol_bp: dict[str, dict[str, float]]  # date -> code -> intraday_vol_bp
    daily_depth_proxy_rmb: dict[str, dict[str, float]]  # date -> code -> depth_proxy
    audit: dict[str, Any] = field(default_factory=dict)
    pre_d10_ask_rmb: np.ndarray | None = None  # float32 (Snap v3/v4 causal <= decision_at_ns)
    pre_d10_bid_rmb: np.ndarray | None = None  # float32 (Snap v3/v4 causal <= decision_at_ns)
    entry_next_d10_ask_rmb: np.ndarray | None = None  # float32 (Snap v3/v4 post-entry t0+3s; NEVER in X)
    entry_next_d10_bid_rmb: np.ndarray | None = None  # float32 (Snap v3/v4 post-entry t0+3s; NEVER in X)
    pre_buy_sweep_25k_bp: np.ndarray | None = None  # float32 (Snap v4 causal <= decision_at_ns)
    pre_buy_sweep_100k_bp: np.ndarray | None = None  # float32 (Snap v4 causal <= decision_at_ns)
    pre_sell_sweep_25k_bp: np.ndarray | None = None  # float32 (Snap v4 causal <= decision_at_ns)
    pre_sell_sweep_100k_bp: np.ndarray | None = None  # float32 (Snap v4 causal <= decision_at_ns)
    has_open5m_rclock_timely_flag: bool = False
    is_snap_v4: bool = False
    l2_join_mode: str = "code_slot"


def _board_id_to_str(bid: int) -> str:
    return {0: "60", 1: "688", 2: "00", 3: "300"}.get(int(bid), "00")


def _extract_day_close_and_stats(
    codes: np.ndarray,
    slot_id: np.ndarray,
    pre_bid1: np.ndarray,
    pre_ask1: np.ndarray,
    last_price: np.ndarray,
    c1456_bid1: np.ndarray,
    c1456_ask1: np.ndarray,
    turnover_3m: np.ndarray,
    *,
    pre_d10_ask_rmb: np.ndarray | None = None,
    pre_d10_bid_rmb: np.ndarray | None = None,
    cap_depth_proxy_at_400k: bool = True,
) -> tuple[dict[str, float], dict[str, float], dict[str, float], dict[str, float]]:
    """从单日快照提取收盘盯市价、日内 3m 成交额中位、波动率 bp 与盘口深度代理（严格仅当日本日）。"""
    mid_pre = np.where(
        (pre_bid1 > 0.0) & (pre_ask1 > 0.0),
        0.5 * (pre_bid1 + pre_ask1),
        np.where(last_price > 0.0, last_price, np.nan),
    )
    mid_1456 = np.where(
        (c1456_bid1 > 0.0) & (c1456_ask1 > 0.0),
        0.5 * (c1456_bid1 + c1456_ask1),
        np.nan,
    )
    close_map: dict[str, float] = {}
    t3m_map: dict[str, float] = {}
    vol_map: dict[str, float] = {}
    depth_map: dict[str, float] = {}
    order = np.lexsort((slot_id, codes))
    c_s = codes[order]
    mp_s = mid_pre[order]
    mc_s = mid_1456[order]
    t3_s = turnover_3m[order]
    d10_avg_s: np.ndarray | None = None
    if pre_d10_ask_rmb is not None and pre_d10_bid_rmb is not None:
        da = np.asarray(pre_d10_ask_rmb, dtype=np.float64)[order]
        db = np.asarray(pre_d10_bid_rmb, dtype=np.float64)[order]
        ok_both = np.isfinite(da) & np.isfinite(db) & (da > 0.0) & (db > 0.0)
        ok_a = np.isfinite(da) & (da > 0.0)
        ok_b = np.isfinite(db) & (db > 0.0)
        d10_avg_s = np.where(
            ok_both,
            0.5 * (da + db),
            np.where(ok_a, da, np.where(ok_b, db, np.nan)),
        )
    n = len(c_s)
    i = 0
    while i < n:
        c = str(c_s[i])
        j = i + 1
        while j < n and c_s[j] == c:
            j += 1
        # 收盘盯市价优先取 close_1456 mid，缺失则取日内最后有效 pre_mid
        mc_fin = mc_s[i:j][np.isfinite(mc_s[i:j]) & (mc_s[i:j] > 0.0)]
        mp_fin = mp_s[i:j][np.isfinite(mp_s[i:j]) & (mp_s[i:j] > 0.0)]
        if len(mc_fin):
            close_map[c] = float(mc_fin[-1])
        elif len(mp_fin):
            close_map[c] = float(mp_fin[-1])
        has_real_d10 = False
        if d10_avg_s is not None:
            d10_seg = d10_avg_s[i:j]
            d10_fin = d10_seg[np.isfinite(d10_seg) & (d10_seg > 0.0)]
            if len(d10_fin):
                depth_map[c] = float(max(20_000.0, float(np.median(d10_fin))))
                has_real_d10 = True
        t3_fin = t3_s[i:j][np.isfinite(t3_s[i:j]) & (t3_s[i:j] > 0.0)]
        if len(t3_fin):
            med_t3 = float(np.median(t3_fin))
            t3m_map[c] = med_t3
            if not has_real_d10:
                raw_depth = max(20_000.0, 0.5 * med_t3)
                # 仅在 Wave 3 对拍模式 (cap_depth_proxy_at_400k=True) 保留历史 400k 封顶；Wave 4 解除硬封顶
                depth_map[c] = float(min(400_000.0, raw_depth) if cap_depth_proxy_at_400k else raw_depth)
        if len(mp_fin) >= 2:
            lo = float(np.min(mp_fin))
            hi = float(np.max(mp_fin))
            vol_map[c] = float((hi - lo) / max(lo, 1e-4) * 1e4)
        else:
            vol_map[c] = 100.0
        i = j
    return close_map, t3m_map, vol_map, depth_map


def _join_l2_by_code_slot(
    snap_codes: np.ndarray,
    snap_slot: np.ndarray,
    snap_is_grid: np.ndarray,
    l2_tbl: pa.Table,
) -> tuple[np.ndarray, np.ndarray]:
    """严格按 (code, slot_id) 向量化连接 L2 截点前 60s 特征，保留原生 np.nan 与 l2_pre60s_valid_mask。"""
    n = len(snap_codes)
    l2_mat = np.full((n, len(CUTOFF_L2_FEATURE_COLS)), np.nan, dtype=np.float32)
    vm_out = np.zeros(n, dtype=np.float32)
    if l2_tbl.num_rows == 0 or n == 0:
        return l2_mat, vm_out
    l_vocab, l_vidx = _arrow_codes_to_vocab_and_idx(l2_tbl["code"])
    ls = l2_tbl["slot_id"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    lv = l2_tbl["valid_mask"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
    lcols = [l2_tbl[c].to_numpy(zero_copy_only=False).astype(np.float32, copy=False) for c in CUTOFF_L2_FEATURE_COLS]
    c_map = {c: i for i, c in enumerate(sorted(set(l_vocab)))}
    l_remap = np.fromiter((c_map[c] for c in l_vocab), dtype=np.int64, count=len(l_vocab))
    l_key = l_remap[l_vidx] * 64 + ls
    l_ord = np.argsort(l_key, kind="mergesort")
    l_key_s = l_key[l_ord]

    s_uniq, s_inv = np.unique(snap_codes, return_inverse=True)
    s_umap = np.fromiter((c_map.get(str(c), -1) for c in s_uniq), dtype=np.int64, count=len(s_uniq))
    s_cid = s_umap[s_inv]
    q_key = s_cid * 64 + snap_slot.astype(np.int64, copy=False)
    pos = np.clip(np.searchsorted(l_key_s, q_key, side="left"), 0, len(l_key_s) - 1)
    matched = snap_is_grid & (s_cid >= 0) & (l_key_s[pos] == q_key)
    if np.any(matched):
        r_idx = l_ord[pos[matched]]
        is_val = lv[r_idx] > 0.0
        m_rows = np.flatnonzero(matched)[is_val]
        v_ridx = r_idx[is_val]
        if len(m_rows):
            vm_out[m_rows] = 1.0
            for j, arr in enumerate(lcols):
                vals = arr[v_ridx]
                l2_mat[m_rows, j] = np.where(np.isfinite(vals), vals, np.nan)
    return l2_mat, vm_out


def _join_l2_by_code_decision_ns(
    snap_codes: np.ndarray,
    snap_decision_ns: np.ndarray,
    l2_tbl: pa.Table,
) -> tuple[np.ndarray, np.ndarray]:
    """按精确主键 (code, decision_at_ns) 向量化连接 L2 v3 截点前 60s 特征（覆盖 Grid18 U Wakeup）。

    因果硬门：若表含 max_l2_available_at_ns，则所有有效行及命中行均须满足 max_l2_available_at_ns <= decision_at_ns。
    保留原生 np.nan 与 l2_pre60s_valid_mask，严禁以 0.0 填充缺失 L2 槽。
    """
    n = len(snap_codes)
    l2_mat = np.full((n, len(CUTOFF_L2_FEATURE_COLS)), np.nan, dtype=np.float32)
    vm_out = np.zeros(n, dtype=np.float32)
    if l2_tbl.num_rows == 0 or n == 0:
        return l2_mat, vm_out
    l_cols_set = set(l2_tbl.schema.names)
    if "decision_at_ns" not in l_cols_set:
        raise ValueError("L2 v3 精确连接缺少 decision_at_ns 列")

    l_vocab, l_vidx = _arrow_codes_to_vocab_and_idx(l2_tbl["code"])
    l_dec = l2_tbl["decision_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    lv = l2_tbl["valid_mask"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
    has_max_avail = "max_l2_available_at_ns" in l_cols_set
    l_max_av = (
        l2_tbl["max_l2_available_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
        if has_max_avail
        else None
    )
    if l_max_av is not None:
        bad_src = (lv > 0.0) & (l_max_av > 0) & (l_max_av > l_dec)
        if np.any(bad_src):
            bi = int(np.flatnonzero(bad_src)[0])
            raise CausalLeakageError(
                f"L2 v3 源表因果违约: max_l2_available_at_ns={int(l_max_av[bi])} > decision_at_ns={int(l_dec[bi])}"
            )
    lcols = [l2_tbl[c].to_numpy(zero_copy_only=False).astype(np.float32, copy=False) for c in CUTOFF_L2_FEATURE_COLS]
    STRIDE = np.int64(100_000_000_000_000)  # 1e14 ns > single-day ns
    c_map = {c: i for i, c in enumerate(sorted(set(l_vocab)))}
    l_remap = np.fromiter((c_map[c] for c in l_vocab), dtype=np.int64, count=len(l_vocab))
    l_key = l_remap[l_vidx] * STRIDE + l_dec
    l_ord = np.argsort(l_key, kind="mergesort")
    l_key_s = l_key[l_ord]

    s_dec = np.asarray(snap_decision_ns, dtype=np.int64)
    s_uniq, s_inv = np.unique(snap_codes, return_inverse=True)
    s_umap = np.fromiter((c_map.get(str(c), -1) for c in s_uniq), dtype=np.int64, count=len(s_uniq))
    s_cid = s_umap[s_inv]
    q_key = np.where(s_cid >= 0, s_cid * STRIDE + s_dec, np.int64(-1))
    pos = np.clip(np.searchsorted(l_key_s, q_key, side="left"), 0, len(l_key_s) - 1)
    matched = (s_cid >= 0) & (l_key_s[pos] == q_key)
    if np.any(matched):
        m_all = np.flatnonzero(matched)
        r_idx = l_ord[pos[matched]]
        is_val = lv[r_idx] > 0.0
        m_rows = m_all[is_val]
        v_ridx = r_idx[is_val]
        if len(m_rows):
            if l_max_av is not None:
                av_m = l_max_av[v_ridx]
                dec_m = s_dec[m_rows]
                bad_m = (av_m > 0) & (av_m > dec_m)
                if np.any(bad_m):
                    bj = int(np.flatnonzero(bad_m)[0])
                    raise CausalLeakageError(
                        f"L2 v3 匹配行因果违约: max_l2_available_at_ns={int(av_m[bj])} > decision_at_ns={int(dec_m[bj])}"
                    )
            vm_out[m_rows] = 1.0
            for j, arr in enumerate(lcols):
                vals = arr[v_ridx]
                l2_mat[m_rows, j] = np.where(np.isfinite(vals), vals, np.nan)
    return l2_mat, vm_out


def load_market_panel_compact(
    *,
    market: str,
    dates: Sequence[str],
    admitted_track_a_cols: Sequence[str],
    registry: FeaturePluginRegistry,
    s3: LargeObjectNativeS3,
    catalog: DevSealedCatalog,
    horizons: Sequence[str] = ("60m", "15m"),
    spot_check_minute_align: bool = True,
    prefetch_workers: int = 4,
    x_shm_pool: Any | None = None,
    x_reserve_extra_cols: int = 0,
    snap_prefix_override: str | None = None,
    l2_prefix_override: str | None = None,
    use_l2_decision_ns_join: bool | None = None,
    enforce_minute_same_half_day: bool = False,
    max_minute_staleness_ns: int | None = None,
    include_w4_unified_context_cols: bool = False,
    cap_depth_proxy_at_400k: bool = True,
    include_w2_szse344_prior: bool = False,
) -> MarketPanelBundle:
    """物理隔离加载单市场 (XSHE 或 XSHG) 全量或子期紧凑 float32 面板包。"""
    if int(x_reserve_extra_cols) < 0:
        raise ValueError(f"x_reserve_extra_cols 不能为负: {x_reserve_extra_cols!r}")
    mkt = str(market).strip().upper()
    if mkt not in ("XSHE", "XSHG"):
        raise ValueError(f"未知市场: {market!r}")
    dates_sorted = tuple(validate_iso_date(str(d)) for d in dates)
    if any(d > DEV_MAX_DATE for d in dates_sorted):
        raise CausalLeakageError("load_market_panel_compact 拒绝 > 2025-09-30 日期")
    date_to_idx = {d: i for i, d in enumerate(dates_sorted)}

    # 识别 Track A 48 列来自哪张表
    w3_d_key = f"{S3_W3_TRACK_A}/daily_priors_w3_{mkt.lower()}.parquet"
    w3_r_key = f"{S3_W3_TRACK_A_RAW130_V2}/daily_raw130_w3_{mkt.lower()}.parquet"
    w3_m_prefix = f"{S3_W3_TRACK_A}/minute_features_w3_{mkt.lower()}"

    admitted_set = set(admitted_track_a_cols)
    # 探测 Track A 三表实际列名
    probe_day = dates_sorted[0]
    w3_d_cols_all = [
        "beta_20d_mkt", "beta_h_3m", "beta_h_5m", "beta_h_15m", "beta_h_30m", "beta_h_60m", "beta_h_session_end",
        "overnight_gap_barra_resid_bp",
        "w3_d130_activity_attention_grain_t1", "w3_d130_capacity_float_tick_t1",
        "w3_d130_prev_path_limit_vol_t1", "w3_d130_prev_closeauc_conc_t1",
        "w3_d130_regime_reopen_age_t1", "w3_d130_auction_imb_rev_0925",
        "w3_d130_tplusone_gainmass_0935", "w3_d130_etf_lead_pressure_0935",
        "w3_d130_ind_liqcommon_0935", "w3_d130_mkt_stress_x_stock_vol_0935",
    ]
    w3_d_alpha_cols = [c for c in w3_d_cols_all if c in admitted_set or c == "overnight_gap_barra_resid_bp"]
    w3_d_load_cols = list(dict.fromkeys(["beta_20d_mkt", "beta_h_5m", "beta_h_15m", "beta_h_60m", *w3_d_alpha_cols]))
    # 通过 optional_cols 自动补载全部 6 期限 beta_h_*，同时兼容仅含旧 4 列的合成波次 3 夹具
    w3_d_opt_cols = list(
        dict.fromkeys(
            c
            for c in (*ALL_6_BETA_H_COLS, *(f"beta_h_{h}" for h in horizons))
            if c not in w3_d_load_cols
        )
    )
    w3_raw_alpha_cols = sorted(c for c in admitted_set if c.startswith("w3_raw130_"))
    w3_m_alpha_cols = [c for c in W3_MINUTE_PLUGIN_COLS if c in admitted_set]

    lut_w3_d = _CompactDailyLookup(
        s3,
        catalog,
        w3_d_key,
        w3_d_load_cols,
        date_to_idx,
        optional_cols=w3_d_opt_cols,
    )
    lut_w3_r = _CompactDailyLookup(s3, catalog, w3_r_key, w3_raw_alpha_cols, date_to_idx) if w3_raw_alpha_cols else None

    # 识别哪些 6 期限 beta_h 在日频表中确实存在非空值，保证 6 期限可区分加载
    beta_h_present_horizons: list[str] = list(dict.fromkeys(horizons))
    if lut_w3_d.mat.shape[0] > 0:
        w3d_col_pos = {c: j for j, c in enumerate(lut_w3_d.value_cols)}
        for h_opt in ALL_6_BETA_H_HORIZONS:
            b_nm = f"beta_h_{h_opt}"
            if h_opt not in beta_h_present_horizons and b_nm in w3d_col_pos:
                if np.any(np.isfinite(lut_w3_d.mat[:, w3d_col_pos[b_nm]])):
                    beta_h_present_horizons.append(h_opt)

    snap_prefix = (
        str(snap_prefix_override).rstrip("/")
        if snap_prefix_override
        else (S3_XSHE_SNAP_V2 if mkt == "XSHE" else S3_XSHG_SNAP_V1)
    )
    snap_p_low = snap_prefix.lower()
    prefer_v4_layout = (
        ("snap-v4" in snap_p_low)
        or ("snap_v4" in snap_p_low)
        or snap_p_low.endswith("-v4")
    )
    prefer_v3_layout = (
        prefer_v4_layout
        or ("snap-v3" in snap_p_low)
        or ("snap_v3" in snap_p_low)
        or snap_p_low.endswith("-v3")
    )
    if l2_prefix_override:
        l2_prefix = str(l2_prefix_override).rstrip("/")
    elif prefer_v4_layout:
        l2_prefix = S3_XSHE_L2_V3 if mkt == "XSHE" else S3_XSHG_L2_V3
    else:
        l2_prefix = S3_XSHE_L2_V2 if mkt == "XSHE" else S3_XSHG_L2_V2
    l2_p_low = l2_prefix.lower()
    prefer_l2_v3 = ("l2-v3" in l2_p_low) or ("l2_v3" in l2_p_low) or l2_p_low.endswith("-v3")

    use_w2_szse344 = bool(mkt == "XSHE" and include_w2_szse344_prior)
    if mkt == "XSHE":
        w2_d_alpha_cols = [
            c
            for c in BRIDGE_DAILY_ALPHA_COLS
            if c != "overnight_gap_barra_resid_bp"
            and (use_w2_szse344 or c != "morning_szse344_prior_score_decayed")
        ]
        w2_req_cols = [c for c in w2_d_alpha_cols if c != "morning_szse344_prior_score_decayed"]
        w2_opt_cols = ("morning_szse344_prior_score_raw",) if use_w2_szse344 else ()
        lut_w2_d = _CompactDailyLookup(
            s3,
            catalog,
            f"{S3_W2_XSHE_BRIDGE}/daily_priors.parquet",
            w2_req_cols,
            date_to_idx,
            optional_cols=w2_opt_cols,
        )
        w2_m_cols = [*BRIDGE_MINUTE_STOCK_COLS, *BRIDGE_MINUTE_FUTURES_COLS]
    else:
        w2_d_alpha_cols = []
        lut_w2_d = None
        w2_m_cols = []

    if mkt == "XSHE" or prefer_v3_layout:
        base_snap_cols = [*BASE_SNAPSHOT_V2_COLS, *AUCTION_TWO_SEG_COLS, *ETF_159_LEAD_COLS]
    else:
        base_snap_cols = list(CAUSAL_SNAPSHOT_FEATURE_COLS)

    # 最终统一特征列顺序（包含 l2_pre60s_* 与显式 l2_pre60s_valid_mask，Snap v4 追加 R-clock 列，统一树追加上下文列）
    feature_names: list[str] = [
        *base_snap_cols,
        *(SNAP_V4_RCLOCK_FEATURE_COLS if prefer_v4_layout else ()),
        *CUTOFF_L2_FEATURE_COLS,
        L2_PRE60S_VALID_MASK_COL,
        *w2_d_alpha_cols,
        *w2_m_cols,
        *w3_d_alpha_cols,
        *w3_raw_alpha_cols,
        *w3_m_alpha_cols,
        *(W4_UNIFIED_CONTEXT_COLS if include_w4_unified_context_cols else ()),
    ]
    # 去重保序
    feature_names = list(dict.fromkeys(feature_names))
    daily_gate_cols = list(dict.fromkeys([*w2_d_alpha_cols, *w3_d_alpha_cols, *w3_raw_alpha_cols]))

    # 预验：所有列均已在权威 registry 登记，且绝不含 Snap v3/v4 事后 entry_next_d10_* 列
    assert_no_post_entry_depth_leakage(feature_names)
    for col in feature_names:
        if int(registry.unlock_clock_of(col)) < 0:
            raise CausalLeakageError(f"特征 {col!r} 的解锁时钟非法 (< 0)")

    chunks_X: list[np.ndarray] = []
    chunks_vm: list[np.ndarray] = []
    chunks_d: list[np.ndarray] = []
    chunks_c_str: list[np.ndarray] = []
    chunks_b: list[np.ndarray] = []
    chunks_sl: list[np.ndarray] = []
    chunks_tk: list[np.ndarray] = []
    chunks_dec: list[np.ndarray] = []
    chunks_sf: list[np.ndarray] = []
    chunks_pb: list[np.ndarray] = []
    chunks_pa: list[np.ndarray] = []
    chunks_lp: list[np.ndarray] = []
    chunks_t1: list[np.ndarray] = []
    chunks_t3: list[np.ndarray] = []
    chunks_evwap: list[np.ndarray] = []
    chunks_evol: list[np.ndarray] = []
    chunks_enbid: list[np.ndarray] = []
    chunks_enask: list[np.ndarray] = []
    chunks_esbuy: list[np.ndarray] = []
    chunks_essell: list[np.ndarray] = []
    chunks_pre_d10_ask: list[np.ndarray] = []
    chunks_pre_d10_bid: list[np.ndarray] = []
    chunks_en_d10_ask: list[np.ndarray] = []
    chunks_en_d10_bid: list[np.ndarray] = []
    chunks_pre_buy_sw25: list[np.ndarray] = []
    chunks_pre_buy_sw100: list[np.ndarray] = []
    chunks_pre_sell_sw25: list[np.ndarray] = []
    chunks_pre_sell_sw100: list[np.ndarray] = []
    saw_pre_d10_ask = False
    saw_pre_d10_bid = False
    saw_en_d10_ask = False
    saw_en_d10_bid = False
    saw_pre_sweep_ladder = False
    detected_snap_v4 = bool(prefer_v4_layout)
    l2_join_mode_used = "code_decision_ns" if (use_l2_decision_ns_join is True or (use_l2_decision_ns_join is None and prefer_l2_v3)) else "code_slot"
    chunks_b20: list[np.ndarray] = []
    chunks_bh: dict[str, list[np.ndarray]] = {h: [] for h in beta_h_present_horizons}
    chunks_exit: dict[str, dict[str, list[np.ndarray]]] = {
        h: {
            k: []
            for k in (
                "bid1", "ask1", "vwap_1m", "next_bid1", "next_ask1",
                "buy_locked", "sell_locked",
                "buy_locked_1m", "sell_locked_1m", "buy_locked_next", "sell_locked_next",
                "exit_at_ns",
            )
        }
        for h in horizons
    }

    daily_close_marks: dict[str, dict[str, float]] = {}
    daily_turnover_3m: dict[str, dict[str, float]] = {}
    daily_vol_bp: dict[str, dict[str, float]] = {}
    daily_depth_proxy: dict[str, dict[str, float]] = {}

    w3_min_hits = 0
    w3_min_misses = 0
    w2_min_hits = 0
    w3_spot_checks = 0
    unlock_masked_totals: dict[str, int] = {}
    missing_days: list[str] = []
    snap_flat_key_hits = 0
    snap_part_key_hits = 0

    def _get_snap_bytes(cli_obj: Any, d_s: str) -> tuple[bytes | None, str | None]:
        p_flat = f"{snap_prefix}/{d_s}.parquet"
        raw = cli_obj.get_large(p_flat, missing=True)
        if raw is not None:
            return raw, p_flat
        p_part = f"{snap_prefix}/day={d_s}/part-000.parquet"
        raw = cli_obj.get_large(p_part, missing=True)
        if raw is not None:
            return raw, p_part
        return None, None
    _snap1d_names = (
        "snap_spread_bp",
        "snap_l10_imb",
        "snap_flow_signed_15s",
        "snap_flow_signed_60s",
        "snap_book_slope_buy",
        "snap_book_slope_sell",
        "dist_to_limit_up_bp",
        "dist_to_limit_down_bp",
    )
    chunks_snap1d: dict[str, list[np.ndarray]] = {nm: [] for nm in _snap1d_names}
    f_idx_early = {c: i for i, c in enumerate(feature_names)}

    import time as _time
    t_load_start = _time.monotonic()
    print(f"[{mkt}] daily lookups ready in {_time.monotonic()-t_load_start:.1f}s; loading {len(dates_sorted)} days...", flush=True)

    use_prefetch = (
        int(prefetch_workers) > 1
        and len(dates_sorted) >= 4
        and type(s3) in (LargeObjectNativeS3, LocalMirrorNativeS3)
    )
    tls_s3 = threading.local()

    def _fetch_day_raw(d_s: str) -> tuple[bytes | None, str | None, bytes | None, bytes | None, bytes | None]:
        cli = getattr(tls_s3, "cli", None)
        if cli is None:
            cli = LargeObjectNativeS3(bucket=s3.bucket, max_bytes=s3.max_bytes) if type(s3) is LargeObjectNativeS3 else s3
            tls_s3.cli = cli
        sr, src_lbl = _get_snap_bytes(cli, d_s)
        if sr is None:
            return None, None, None, None, None
        lr = cli.get_large(f"{l2_prefix}/{d_s}.parquet", missing=True)
        w2r = (
            cli.get_large(f"{S3_W2_XSHE_BRIDGE}/minute_features/{d_s}.parquet", missing=True)
            if (mkt == "XSHE" and lut_w2_d is not None)
            else None
        )
        w3r = (
            cli.get_large(f"{w3_m_prefix}/{d_s}.parquet", missing=True)
            if w3_m_alpha_cols
            else None
        )
        return sr, src_lbl, lr, w2r, w3r

    pf_pool: ThreadPoolExecutor | None = None
    pf_futs: dict[int, Any] = {}
    pf_win = min(8, len(dates_sorted))
    if use_prefetch:
        pf_pool = ThreadPoolExecutor(max_workers=max(1, min(4, int(prefetch_workers))))
        for k_pf in range(pf_win):
            pf_futs[k_pf] = pf_pool.submit(_fetch_day_raw, dates_sorted[k_pf])

    try:
        for di, d_str in enumerate(dates_sorted):
            if pf_pool is not None:
                snap_raw, src_label_snap, l2_raw, w2m_raw, w3m_raw = pf_futs.pop(di).result()
                next_pf = di + pf_win
                if next_pf < len(dates_sorted):
                    pf_futs[next_pf] = pf_pool.submit(_fetch_day_raw, dates_sorted[next_pf])
            else:
                snap_raw, src_label_snap = _get_snap_bytes(s3, d_str)
                l2_raw = None
                w2m_raw = None
                w3m_raw = None
            if snap_raw is None:
                missing_days.append(d_str)
                continue
            assert src_label_snap is not None
            if src_label_snap.endswith(f"/day={d_str}/part-000.parquet"):
                snap_part_key_hits += 1
            else:
                snap_flat_key_hits += 1
            snap_tbl = catalog.read_parquet_bytes(
                snap_raw,
                partition_date=d_str,
                source_label=src_label_snap,
                date_col="date",
            )
            del snap_raw
            n = snap_tbl.num_rows
            if n == 0:
                continue
            snap_col_names = set(snap_tbl.schema.names)
            is_day_snap_v4 = _detect_snap_v4_table(snap_tbl, snap_prefix)
            if is_day_snap_v4:
                detected_snap_v4 = True

            sc_vocab, sc_vidx = _arrow_codes_to_vocab_and_idx(snap_tbl["code"])
            codes = np.asarray(sc_vocab, dtype=object)[sc_vidx]
            mb = snap_tbl["market_board"].to_numpy(zero_copy_only=False).astype(np.uint8, copy=False)
            tk = snap_tbl["trigger_kind"].to_numpy(zero_copy_only=False).astype(np.uint8, copy=False)
            sl = snap_tbl["slot_id"].to_numpy(zero_copy_only=False).astype(np.uint8, copy=False)
            sf = snap_tbl["state_flags"].to_numpy(zero_copy_only=False).astype(np.uint8, copy=False)
            elf = snap_tbl["exit_lock_flags"].to_numpy(zero_copy_only=False).astype(np.uint32, copy=False)
            dec = snap_tbl["decision_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
            pb = snap_tbl["pre_bid1"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
            pa_q = snap_tbl["pre_ask1"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
            lp = snap_tbl["last_price"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
            t1 = snap_tbl["turnover_1m_rmb"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
            t3 = snap_tbl["turnover_3m_rmb"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
            evwap = snap_tbl["entry_1m_vwap"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
            evol = snap_tbl["entry_1m_volume"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
            c1456_b = snap_tbl["close_1456_bid1"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
            c1456_a = snap_tbl["close_1456_ask1"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)

            if "entry_next_snap_bid1" in snap_col_names and "entry_next_snap_ask1" in snap_col_names:
                enbid = snap_tbl["entry_next_snap_bid1"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                enask = snap_tbl["entry_next_snap_ask1"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                esbuy = (
                    snap_tbl["entry_buy_sweep_extra_bp"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                    if "entry_buy_sweep_extra_bp" in snap_col_names
                    else np.full(n, np.nan, dtype=np.float32)
                )
                essell = (
                    snap_tbl["entry_sell_sweep_extra_bp"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                    if "entry_sell_sweep_extra_bp" in snap_col_names
                    else np.full(n, np.nan, dtype=np.float32)
                )
            else:
                enbid = np.full(n, np.nan, dtype=np.float32)
                enask = np.full(n, np.nan, dtype=np.float32)
                esbuy = np.full(n, np.nan, dtype=np.float32)
                essell = np.full(n, np.nan, dtype=np.float32)

            if "pre_d10_ask_rmb" in snap_col_names:
                pd10a = snap_tbl["pre_d10_ask_rmb"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                saw_pre_d10_ask = True
            else:
                pd10a = np.full(n, np.nan, dtype=np.float32)
            if "pre_d10_bid_rmb" in snap_col_names:
                pd10b = snap_tbl["pre_d10_bid_rmb"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                saw_pre_d10_bid = True
            else:
                pd10b = np.full(n, np.nan, dtype=np.float32)
            if "entry_next_d10_ask_rmb" in snap_col_names:
                end10a = snap_tbl["entry_next_d10_ask_rmb"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                saw_en_d10_ask = True
            else:
                end10a = np.full(n, np.nan, dtype=np.float32)
            if "entry_next_d10_bid_rmb" in snap_col_names:
                end10b = snap_tbl["entry_next_d10_bid_rmb"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                saw_en_d10_bid = True
            else:
                end10b = np.full(n, np.nan, dtype=np.float32)

            if all(c in snap_col_names for c in SNAP_V4_PRE_SWEEP_COLS):
                ps_b25 = snap_tbl["pre_buy_sweep_25k_bp"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                ps_b100 = snap_tbl["pre_buy_sweep_100k_bp"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                ps_s25 = snap_tbl["pre_sell_sweep_25k_bp"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                ps_s100 = snap_tbl["pre_sell_sweep_100k_bp"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                saw_pre_sweep_ladder = True
            else:
                ps_b25 = snap_tbl["pre_buy_sweep_25k_bp"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False) if "pre_buy_sweep_25k_bp" in snap_col_names else np.full(n, np.nan, dtype=np.float32)
                ps_b100 = snap_tbl["pre_buy_sweep_100k_bp"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False) if "pre_buy_sweep_100k_bp" in snap_col_names else np.full(n, np.nan, dtype=np.float32)
                ps_s25 = snap_tbl["pre_sell_sweep_25k_bp"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False) if "pre_sell_sweep_25k_bp" in snap_col_names else np.full(n, np.nan, dtype=np.float32)
                ps_s100 = snap_tbl["pre_sell_sweep_100k_bp"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False) if "pre_sell_sweep_100k_bp" in snap_col_names else np.full(n, np.nan, dtype=np.float32)
                if any(c in snap_col_names for c in SNAP_V4_PRE_SWEEP_COLS):
                    saw_pre_sweep_ladder = True

            cm, t3m, vm_d, dp_d = _extract_day_close_and_stats(
                codes,
                sl,
                pb,
                pa_q,
                lp,
                c1456_b,
                c1456_a,
                t3,
                pre_d10_ask_rmb=(pd10a if "pre_d10_ask_rmb" in snap_col_names else None),
                pre_d10_bid_rmb=(pd10b if "pre_d10_bid_rmb" in snap_col_names else None),
                cap_depth_proxy_at_400k=bool(cap_depth_proxy_at_400k),
            )
            daily_close_marks[d_str] = cm
            daily_turnover_3m[d_str] = t3m
            daily_vol_bp[d_str] = vm_d
            daily_depth_proxy[d_str] = dp_d

            # 基础快照列
            base_mat = np.column_stack(
                [snap_tbl[c].to_numpy(zero_copy_only=False).astype(np.float32, copy=False) for c in base_snap_cols]
            )

            # L2 截点前 60s（波次 4 L2 v3 按精确 (code, decision_at_ns) 挂载全部 Grid18 U Wakeup；保留 np.nan）
            if pf_pool is None:
                l2_raw = s3.get_large(f"{l2_prefix}/{d_str}.parquet", missing=True)
            if l2_raw is not None:
                l2_avail_cols = set(catalog.schema_names(l2_raw, source_label=f"{l2_prefix}/{d_str}.parquet"))
                l2_read_cols = ["date", "code", "slot_id", "valid_mask", *CUTOFF_L2_FEATURE_COLS]
                if "decision_at_ns" in l2_avail_cols:
                    l2_read_cols.append("decision_at_ns")
                if "max_l2_available_at_ns" in l2_avail_cols:
                    l2_read_cols.append("max_l2_available_at_ns")
                l2_tbl = catalog.read_parquet_bytes(
                    l2_raw,
                    columns=l2_read_cols,
                    partition_date=d_str,
                    source_label=f"{l2_prefix}/{d_str}.parquet",
                    date_col="date",
                )
                del l2_raw
                want_dec_join = (
                    True
                    if use_l2_decision_ns_join is True
                    else (
                        False
                        if use_l2_decision_ns_join is False
                        else (prefer_l2_v3 or (is_day_snap_v4 and "decision_at_ns" in l2_avail_cols))
                    )
                )
                if want_dec_join and "decision_at_ns" in l2_avail_cols:
                    l2_mat, l2_vm = _join_l2_by_code_decision_ns(codes, dec, l2_tbl)
                    l2_join_mode_used = "code_decision_ns"
                else:
                    l2_mat, l2_vm = _join_l2_by_code_slot(codes, sl, tk == 0, l2_tbl)
                    l2_join_mode_used = "code_slot"
                del l2_tbl
            else:
                l2_mat = np.full((n, len(CUTOFF_L2_FEATURE_COLS)), np.nan, dtype=np.float32)
                l2_vm = np.zeros(n, dtype=np.float32)

            # Wave 2 桥接（仅 XSHE）
            blocks_d: dict[str, np.ndarray] = {}
            for j, c in enumerate(base_snap_cols):
                blocks_d[c] = base_mat[:, j]
            if prefer_v4_layout:
                for rc in SNAP_V4_RCLOCK_FEATURE_COLS:
                    blocks_d[rc] = (
                        snap_tbl[rc].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                        if rc in snap_col_names
                        else np.full(n, np.nan, dtype=np.float32)
                    )
            for j, c in enumerate(CUTOFF_L2_FEATURE_COLS):
                blocks_d[c] = l2_mat[:, j]
            blocks_d[L2_PRE60S_VALID_MASK_COL] = l2_vm
            if include_w4_unified_context_cols:
                blocks_d["is_wakeup"] = (tk != 0).astype(np.float32)
                blocks_d["trig_wake_turnover"] = ((tk & 1) != 0).astype(np.float32)
                blocks_d["trig_wake_price_pulse"] = ((tk & 2) != 0).astype(np.float32)
                blocks_d["trig_wake_l10_imb"] = ((tk & 4) != 0).astype(np.float32)
                blocks_d["minutes_since_0930"] = _continuous_minutes_since_0930(dec)

            if mkt == "XSHE" and lut_w2_d is not None:
                w2d_mat = lut_w2_d.lookup_day(di, codes)
                w2d_idx = {c: j for j, c in enumerate(lut_w2_d.value_cols)}
                for c in w2_d_alpha_cols:
                    if c == "morning_szse344_prior_score_decayed":
                        raw_col = "morning_szse344_prior_score_raw"
                        if raw_col in w2d_idx:
                            from research.t0_wave1_xshg.features_and_models import compute_decayed_sse340_prior

                            raw_344 = w2d_mat[:, w2d_idx[raw_col]].astype(np.float64, copy=False)
                            dec_344 = compute_decayed_sse340_prior(
                                dec,
                                raw_344,
                                available_at_ns=UNLOCK_093505_NS,
                                halflife_min=45.0,
                            )
                            blocks_d[c] = np.where(
                                (dec >= UNLOCK_093505_NS) & np.isfinite(raw_344),
                                dec_344,
                                np.nan,
                            ).astype(np.float32)
                        else:
                            blocks_d[c] = np.full(n, np.nan, dtype=np.float32)
                    else:
                        blocks_d[c] = w2d_mat[:, w2d_idx[c]]
                if pf_pool is None:
                    w2m_raw = s3.get_large(f"{S3_W2_XSHE_BRIDGE}/minute_features/{d_str}.parquet", missing=True)
                if w2m_raw is not None:
                    w2m_tbl = catalog.read_parquet_bytes(
                        w2m_raw,
                        columns=["date", "code", "bar_end_ns", "fut_avail_ns", *w2_m_cols],
                        partition_date=d_str,
                        source_label=f"{S3_W2_XSHE_BRIDGE}/minute_features/{d_str}.parquet",
                        date_col="date",
                    )
                    del w2m_raw
                    w2m_mat, _, _, st_w2m = _vectorized_align_minute_table(
                        dec_codes=codes, dec_ns=dec, dec_is_grid=(tk == 0),
                        min_table=w2m_tbl, feat_cols=w2_m_cols, day_str=d_str,
                        spot_check_fn_enabled=False,
                        enforce_same_half_day=enforce_minute_same_half_day,
                        max_staleness_ns=max_minute_staleness_ns,
                    )
                    w2_min_hits += int(st_w2m["hit_rows"])
                    del w2m_tbl
                    for j, c in enumerate(w2_m_cols):
                        blocks_d[c] = w2m_mat[:, j]
                else:
                    for c in w2_m_cols:
                        blocks_d[c] = np.full(n, np.nan, dtype=np.float32)

            # Wave 3 Track A daily priors + 全部 6 期限 beta_h_*
            w3d_mat = lut_w3_d.lookup_day(di, codes)
            w3d_idx = {c: j for j, c in enumerate(lut_w3_d.value_cols)}
            for c in w3_d_alpha_cols:
                blocks_d[c] = w3d_mat[:, w3d_idx[c]]
            b20_col = w3d_mat[:, w3d_idx["beta_20d_mkt"]]
            b20_fin = np.where(np.isfinite(b20_col), b20_col, np.float32(1.0))
            chunks_b20.append(b20_fin)
            for h in beta_h_present_horizons:
                b_name = f"beta_h_{h}"
                bv = w3d_mat[:, w3d_idx[b_name]] if b_name in w3d_idx else b20_col
                chunks_bh[h].append(np.where(np.isfinite(bv), bv, b20_fin))

            # Wave 3 Track A v2 raw130 sidecar
            if lut_w3_r is not None and w3_raw_alpha_cols:
                w3r_mat = lut_w3_r.lookup_day(di, codes)
                for j, c in enumerate(w3_raw_alpha_cols):
                    blocks_d[c] = w3r_mat[:, j]

            # Wave 3 Track A minute features（严格对齐 + fut_avail_ns - 60s 硬闸 + 可选午休/新鲜度防火墙）
            if w3_m_alpha_cols:
                if pf_pool is None:
                    w3m_raw = s3.get_large(f"{w3_m_prefix}/{d_str}.parquet", missing=True)
                if w3m_raw is not None:
                    w3m_tbl = catalog.read_parquet_bytes(
                        w3m_raw,
                        columns=["date", "code", "bar_end_ns", "fut_avail_ns", *w3_m_alpha_cols],
                        partition_date=d_str,
                        source_label=f"{w3_m_prefix}/{d_str}.parquet",
                        date_col="date",
                    )
                    del w3m_raw
                    w3m_mat, _, _, st_w3m = _vectorized_align_minute_table(
                        dec_codes=codes, dec_ns=dec, dec_is_grid=(tk == 0),
                        min_table=w3m_tbl, feat_cols=w3_m_alpha_cols, day_str=d_str,
                        spot_check_fn_enabled=(spot_check_minute_align and (di % 20 == 0 or di < 4)),
                        enforce_same_half_day=enforce_minute_same_half_day,
                        max_staleness_ns=max_minute_staleness_ns,
                    )
                    w3_min_hits += int(st_w3m["hit_rows"])
                    w3_min_misses += int(st_w3m["miss_rows"])
                    if st_w3m["spot_checked"]:
                        w3_spot_checks += 1
                    del w3m_tbl
                    for j, c in enumerate(w3_m_alpha_cols):
                        blocks_d[c] = w3m_mat[:, j]
                else:
                    for c in w3_m_alpha_cols:
                        blocks_d[c] = np.full(n, np.nan, dtype=np.float32)

            # 对全部日频先验与 raw130 特征即时施加权威解锁时钟硬闸（保持原生 float32 NaN）
            assert_no_post_entry_depth_leakage(feature_names)
            X_day = np.column_stack([blocks_d[c] for c in feature_names]).astype(np.float32, copy=False)
            X_day, m_cnt = registry.apply_unlock_clock_gate(X_day, feature_names, decision_at_ns=dec, copy=False)
            for ck, cv in m_cnt.items():
                unlock_masked_totals[ck] = unlock_masked_totals.get(ck, 0) + int(cv)
            # R1-P0-7: Snap v4 下 FLAG_OPEN5M_RCLOCK_TIMELY == 0 时屏蔽全部 >=09:35:05 静态 E-clock 列
            if is_day_snap_v4:
                not_timely = (sf & np.uint8(FLAG_OPEN5M_RCLOCK_TIMELY)) == 0
                if np.any(not_timely):
                    for j_col, c_nm in enumerate(feature_names):
                        u_ns = int(registry.unlock_clock_of(c_nm))
                        if _is_eclock_0935_gated_col(c_nm, u_ns):
                            X_day[not_timely, j_col] = np.nan
                            unlock_masked_totals[f"rclock0935:{c_nm}"] = (
                                unlock_masked_totals.get(f"rclock0935:{c_nm}", 0) + int(np.count_nonzero(not_timely))
                            )
            for s_nm in _snap1d_names:
                chunks_snap1d[s_nm].append(X_day[:, f_idx_early[s_nm]].copy())

            # 提取目标期限退出数据（动态兼容 Snap v2/v3 对称 6 期限与旧 XSHG Snap v1 4 期限）
            has_v2_v3_layout = "exit_3m_bid1" in snap_col_names
            for h in horizons:
                if has_v2_v3_layout:
                    h_src_name = "session_end" if (h == "session" and "exit_session_end_bid1" in snap_col_names) else h
                    if h_src_name not in HORIZON_NAMES_V2 or f"exit_{h_src_name}_bid1" not in snap_col_names:
                        continue
                    hi = HORIZON_NAMES_V2.index(h_src_name)
                    ex_b = snap_tbl[f"exit_{h_src_name}_bid1"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                    ex_a = snap_tbl[f"exit_{h_src_name}_ask1"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                    ex_nb = (
                        snap_tbl[f"exit_{h_src_name}_next_bid1"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                        if f"exit_{h_src_name}_next_bid1" in snap_col_names
                        else np.full(n, np.nan, dtype=np.float32)
                    )
                    ex_na = (
                        snap_tbl[f"exit_{h_src_name}_next_ask1"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                        if f"exit_{h_src_name}_next_ask1" in snap_col_names
                        else np.full(n, np.nan, dtype=np.float32)
                    )
                    chunks_exit[h]["bid1"].append(ex_b)
                    chunks_exit[h]["ask1"].append(ex_a)
                    chunks_exit[h]["vwap_1m"].append(
                        snap_tbl[f"exit_{h_src_name}_vwap_1m"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                        if f"exit_{h_src_name}_vwap_1m" in snap_col_names
                        else np.full(n, np.nan, dtype=np.float32)
                    )
                    chunks_exit[h]["next_bid1"].append(ex_nb)
                    chunks_exit[h]["next_ask1"].append(ex_na)
                    b_lck_1m = (elf & exit_1m_buy_bit(hi)) != 0
                    s_lck_1m = (elf & exit_1m_sell_bit(hi)) != 0
                    b_lck_nx = (elf & exit_next_buy_bit(hi)) != 0
                    s_lck_nx = (elf & exit_next_sell_bit(hi)) != 0
                    # 物理真锁死判定：
                    # 1) 全天停牌必锁死；
                    # 2) t_exit 与 t_exit+3s 均无有效挂单必锁死；
                    # 3) 若 t_exit+3s 无有效挂单且下一整分钟仍封死（b_lck_1m/s_lck_1m），也视为真锁死（防止 [t_exit, t_exit+60s] 间刚封板漏判）；
                    # 4) 仅当 15s 无新快照但静止盘口有效且下一整分钟未封死时，视作安静盘口不误判锁死。
                    ex_a_miss = ~np.isfinite(ex_a) | (ex_a <= 0.0)
                    ex_na_miss = ~np.isfinite(ex_na) | (ex_na <= 0.0)
                    ex_b_miss = ~np.isfinite(ex_b) | (ex_b <= 0.0)
                    ex_nb_miss = ~np.isfinite(ex_nb) | (ex_nb <= 0.0)
                    halted_d = (sf & np.uint8(FLAG_L1_HALTED)) != 0
                    b_lck = halted_d | (ex_a_miss & ex_na_miss) | (ex_na_miss & b_lck_1m)
                    s_lck = halted_d | (ex_b_miss & ex_nb_miss) | (ex_nb_miss & s_lck_1m)
                    chunks_exit[h]["buy_locked"].append(b_lck)
                    chunks_exit[h]["sell_locked"].append(s_lck)
                    chunks_exit[h]["buy_locked_1m"].append(b_lck_1m)
                    chunks_exit[h]["sell_locked_1m"].append(s_lck_1m)
                    chunks_exit[h]["buy_locked_next"].append(b_lck_nx)
                    chunks_exit[h]["sell_locked_next"].append(s_lck_nx)
                    use_v4_clk = is_day_snap_v4 or bool(np.any(dec > PM_WAKE_MAX_V2_NS))
                    chunks_exit[h]["exit_at_ns"].append(
                        np.asarray(
                            _exit_decision_ns_v4(dec, hi) if use_v4_clk else exit_decision_ns_v2(dec, hi),
                            dtype=np.int64,
                        )
                    )
                else:
                    h_v1 = "session" if h == "session_end" else h
                    if h_v1 not in HORIZON_NAMES or f"exit_{h_v1}_bid1" not in snap_col_names:
                        # 旧 XSHG Snap v1 缺少 3m/5m，自动回退跳过（不阻塞对称 6 期限调用）
                        continue
                    hi = HORIZON_NAMES.index(h_v1)
                    chunks_exit[h]["bid1"].append(snap_tbl[f"exit_{h_v1}_bid1"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False))
                    chunks_exit[h]["ask1"].append(snap_tbl[f"exit_{h_v1}_ask1"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False))
                    chunks_exit[h]["vwap_1m"].append(snap_tbl[f"exit_{h_v1}_vwap_1m"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False))
                    chunks_exit[h]["next_bid1"].append(np.full(n, np.nan, dtype=np.float32))
                    chunks_exit[h]["next_ask1"].append(np.full(n, np.nan, dtype=np.float32))
                    b_lck = (elf & (1 << (2 * hi))) != 0
                    s_lck = (elf & (1 << (2 * hi + 1))) != 0
                    chunks_exit[h]["buy_locked"].append(b_lck)
                    chunks_exit[h]["sell_locked"].append(s_lck)
                    chunks_exit[h]["exit_at_ns"].append(np.asarray(exit_decision_ns_v1(dec, hi), dtype=np.int64))

            chunks_X.append(X_day)
            chunks_vm.append(l2_vm)
            chunks_d.append(np.full(n, di, dtype=np.int32))
            chunks_c_str.append(codes)
            chunks_b.append(mb)
            chunks_sl.append(sl)
            chunks_tk.append(tk)
            chunks_dec.append(dec)
            chunks_sf.append(sf)
            chunks_pb.append(pb)
            chunks_pa.append(pa_q)
            chunks_lp.append(lp)
            chunks_t1.append(t1)
            chunks_t3.append(t3)
            chunks_evwap.append(evwap)
            chunks_evol.append(evol)
            chunks_enbid.append(enbid)
            chunks_enask.append(enask)
            chunks_esbuy.append(esbuy)
            chunks_essell.append(essell)
            chunks_pre_d10_ask.append(pd10a)
            chunks_pre_d10_bid.append(pd10b)
            chunks_en_d10_ask.append(end10a)
            chunks_en_d10_bid.append(end10b)
            chunks_pre_buy_sw25.append(ps_b25)
            chunks_pre_buy_sw100.append(ps_b100)
            chunks_pre_sell_sw25.append(ps_s25)
            chunks_pre_sell_sw100.append(ps_s100)
            del snap_tbl
            if (di + 1) % 25 == 0 or (di + 1) == len(dates_sorted):
                print(f"[{mkt}] loaded {di+1}/{len(dates_sorted)} days ({_time.monotonic()-t_load_start:.1f}s)", flush=True)
    finally:
        if pf_pool is not None:
            pf_pool.shutdown(wait=True, cancel_futures=True)

    if not chunks_X:
        raise RuntimeError(f"市场 {mkt} 未加载到任何面板行")

    all_c_str = np.concatenate(chunks_c_str)
    codes_vocab = tuple(sorted(set(all_c_str.tolist())))
    c_to_id = {c: i for i, c in enumerate(codes_vocab)}
    code_id = np.fromiter((c_to_id[c] for c in all_c_str), dtype=np.int32, count=len(all_c_str))
    del all_c_str, chunks_c_str

    total_rows_x = sum(arr.shape[0] for arr in chunks_X)
    n_feat_x = len(feature_names)
    reserve_cols = int(x_reserve_extra_cols)
    alloc_cols = n_feat_x + reserve_cols
    x_loaded_directly_to_shm = x_shm_pool is not None
    if x_shm_pool is not None:
        shm_x, spec_x = x_shm_pool.allocate_empty("X", (total_rows_x, alloc_cols), np.float32)
        x_dst = np.ndarray(spec_x[1], dtype=np.float32, buffer=shm_x.buf)
        cursor_x = 0
        for i_x in range(len(chunks_X)):
            blk = chunks_X[i_x]
            m_x = blk.shape[0]
            x_dst[cursor_x:cursor_x + m_x, :n_feat_x] = blk
            if reserve_cols > 0:
                x_dst[cursor_x:cursor_x + m_x, n_feat_x:] = np.nan
            cursor_x += m_x
            chunks_X[i_x] = None  # type: ignore[call-overload]
            if (i_x + 1) % 16 == 0:
                gc.collect()
                _malloc_trim_os()
        del x_dst, chunks_X
        gc.collect()
        _malloc_trim_os()
        X = np.empty((0, n_feat_x), dtype=np.float32)
    else:
        X = np.empty((total_rows_x, n_feat_x), dtype=np.float32)
        cursor_x = 0
        for i_x in range(len(chunks_X)):
            blk = chunks_X[i_x]
            m_x = blk.shape[0]
            X[cursor_x:cursor_x + m_x] = blk
            cursor_x += m_x
            chunks_X[i_x] = None  # type: ignore[call-overload]
        del chunks_X
    all_vm = np.concatenate(chunks_vm)
    all_tk = np.concatenate(chunks_tk)
    del chunks_vm, chunks_tk
    grid_mask_all = all_tk == 0
    exit_data_by_horizon = {
        h: {k: np.concatenate(vs) for k, vs in d.items() if vs and len(vs) == len(chunks_d)}
        for h, d in chunks_exit.items()
        if d["bid1"] and len(d["bid1"]) == len(chunks_d)
    }
    return MarketPanelBundle(
        market=mkt,
        dates=dates_sorted,
        feature_names=tuple(feature_names),
        X=X,
        l2_valid_mask=all_vm,
        day_idx=np.concatenate(chunks_d),
        code_id=code_id,
        codes_vocab=codes_vocab,
        board_code=np.concatenate(chunks_b),
        slot_id=np.concatenate(chunks_sl),
        trigger_kind=all_tk,
        decision_at_ns=np.concatenate(chunks_dec),
        state_flags=np.concatenate(chunks_sf),
        pre_bid1=np.concatenate(chunks_pb),
        pre_ask1=np.concatenate(chunks_pa),
        last_price=np.concatenate(chunks_lp),
        turnover_1m_rmb=np.concatenate(chunks_t1),
        turnover_3m_rmb=np.concatenate(chunks_t3),
        entry_1m_vwap=np.concatenate(chunks_evwap),
        entry_1m_volume=np.concatenate(chunks_evol),
        entry_next_snap_bid1=np.concatenate(chunks_enbid),
        entry_next_snap_ask1=np.concatenate(chunks_enask),
        entry_buy_sweep_extra_bp=np.concatenate(chunks_esbuy),
        entry_sell_sweep_extra_bp=np.concatenate(chunks_essell),
        spread_bp=np.concatenate(chunks_snap1d["snap_spread_bp"]),
        snap_l10_imb=np.concatenate(chunks_snap1d["snap_l10_imb"]),
        snap_flow_signed_15s=np.concatenate(chunks_snap1d["snap_flow_signed_15s"]),
        snap_flow_signed_60s=np.concatenate(chunks_snap1d["snap_flow_signed_60s"]),
        snap_book_slope_buy=np.concatenate(chunks_snap1d["snap_book_slope_buy"]),
        snap_book_slope_sell=np.concatenate(chunks_snap1d["snap_book_slope_sell"]),
        dist_to_limit_up_bp=np.concatenate(chunks_snap1d["dist_to_limit_up_bp"]),
        dist_to_limit_down_bp=np.concatenate(chunks_snap1d["dist_to_limit_down_bp"]),
        beta_20d_mkt=np.concatenate(chunks_b20),
        beta_h_by_horizon={h: np.concatenate(vs) for h, vs in chunks_bh.items()},
        exit_data_by_horizon=exit_data_by_horizon,
        daily_close_marks=daily_close_marks,
        daily_turnover_3m=daily_turnover_3m,
        daily_vol_bp=daily_vol_bp,
        daily_depth_proxy_rmb=daily_depth_proxy,
        pre_d10_ask_rmb=(np.concatenate(chunks_pre_d10_ask) if saw_pre_d10_ask else None),
        pre_d10_bid_rmb=(np.concatenate(chunks_pre_d10_bid) if saw_pre_d10_bid else None),
        entry_next_d10_ask_rmb=(np.concatenate(chunks_en_d10_ask) if saw_en_d10_ask else None),
        entry_next_d10_bid_rmb=(np.concatenate(chunks_en_d10_bid) if saw_en_d10_bid else None),
        pre_buy_sweep_25k_bp=(np.concatenate(chunks_pre_buy_sw25) if saw_pre_sweep_ladder else None),
        pre_buy_sweep_100k_bp=(np.concatenate(chunks_pre_buy_sw100) if saw_pre_sweep_ladder else None),
        pre_sell_sweep_25k_bp=(np.concatenate(chunks_pre_sell_sw25) if saw_pre_sweep_ladder else None),
        pre_sell_sweep_100k_bp=(np.concatenate(chunks_pre_sell_sw100) if saw_pre_sweep_ladder else None),
        has_open5m_rclock_timely_flag=bool(detected_snap_v4),
        is_snap_v4=bool(detected_snap_v4),
        l2_join_mode=l2_join_mode_used,
        audit={
            "market": mkt,
            "snap_prefix": snap_prefix,
            "l2_prefix": l2_prefix,
            "l2_join_mode": l2_join_mode_used,
            "snap_layout_v3": bool(prefer_v3_layout),
            "snap_layout_v4": bool(detected_snap_v4),
            "has_open5m_rclock_timely_flag": bool(detected_snap_v4),
            "enforce_minute_same_half_day": bool(enforce_minute_same_half_day),
            "max_minute_staleness_ns": (int(max_minute_staleness_ns) if max_minute_staleness_ns is not None else None),
            "include_w4_unified_context_cols": bool(include_w4_unified_context_cols),
            "beta_h_horizons_loaded": sorted(chunks_bh.keys()),
            "snap_flat_key_hits": int(snap_flat_key_hits),
            "snap_part_key_hits": int(snap_part_key_hits),
            "snap_v3_depth_present": bool(saw_pre_d10_ask and saw_pre_d10_bid),
            "snap_v3_post_entry_depth_present": bool(saw_en_d10_ask and saw_en_d10_bid),
            "snap_v4_pre_sweep_ladder_present": bool(saw_pre_sweep_ladder),
            "horizons_loaded": sorted(exit_data_by_horizon.keys()),
            "cap_depth_proxy_at_400k": bool(cap_depth_proxy_at_400k),
            "n_rows": int(total_rows_x),
            "n_features": int(n_feat_x),
            "x_loaded_directly_to_shm": bool(x_loaded_directly_to_shm),
            "x_shm_alloc_cols": int(alloc_cols if x_shm_pool is not None else n_feat_x),
            "x_reserve_extra_cols": int(reserve_cols),
            "prefetch_workers": int(max(1, min(4, int(prefetch_workers)))) if use_prefetch else 1,
            "n_days_loaded": len(dates_sorted) - len(missing_days),
            "missing_days": missing_days,
            "n_codes": len(codes_vocab),
            "w3_minute_hit_rows": int(w3_min_hits),
            "w3_minute_miss_rows": int(w3_min_misses),
            "w3_minute_spot_checks_passed": int(w3_spot_checks),
            "w2_minute_hit_rows": int(w2_min_hits),
            "grid_rows": int(np.count_nonzero(grid_mask_all)),
            "wakeup_rows": int(np.count_nonzero(~grid_mask_all)),
            "l2_valid_rate_grid": float(np.mean(all_vm[grid_mask_all])) if np.any(grid_mask_all) else 0.0,
            "unlock_gate_masked_totals": unlock_masked_totals,
            "database_queries": 0,
        },
    )


def load_pit_index_memberships(
    *,
    s3: LargeObjectNativeS3,
    catalog: DevSealedCatalog,
    max_date: str = DEV_MAX_DATE,
) -> dict[str, Any]:
    """加载 <= max_date 的 PIT CSI300/CSI500/CSI1000/CSI2000 成分股与 CSI2000 权重。"""
    max_d = validate_iso_date(max_date)
    raw_p3 = s3.get_large(S3_PRIOR_300_2000_JSON, missing=False)
    assert raw_p3 is not None
    doc_p3 = json.loads(raw_p3.decode("utf-8"))
    csi300_by_snap: dict[str, set[str]] = {}
    csi2000_by_snap: dict[str, set[str]] = {}
    for snap_d, payload in doc_p3.get("sets", {}).items():
        sd = _norm_date10(snap_d)
        if sd > max_d:
            continue
        csi300_by_snap[sd] = {_norm_code6(c) for c in payload.get("csi300", ())}
        csi2000_by_snap[sd] = {_norm_code6(c) for c in payload.get("csi2000", ())}

    # 加载 zz500 / zz1000（严格跳过 > max_d 分区）
    def _load_zz(index_tag: str) -> dict[str, set[str]]:
        out_map: dict[str, set[str]] = {}
        for yr in ("2023", "2024", "2025"):
            yr_pref = f"{S3_RQ_COMPONENTS_PREFIX}/index={index_tag}/year={yr}/"
            _f, m_dirs, _t = s3.list_level(yr_pref, limit=50)
            for md in sorted(m_dirs):
                m_str = Path(md.rstrip("/")).name.replace("month=", "")
                ym = f"{yr}-{int(m_str):02d}"
                if ym > max_d[:7]:
                    continue
                files, _d2, _t2 = s3.list_level(md, limit=20)
                for fk in sorted(files):
                    if not fk.endswith(".parquet"):
                        continue
                    fb = s3.get_large(fk, missing=True)
                    if fb is None:
                        continue
                    tbl = catalog.read_parquet_bytes(
                        fb,
                        columns=["date", "code"],
                        source_label=fk,
                        date_col="date",
                    )
                    del fb
                    if tbl.num_rows == 0:
                        continue
                    d_vals = [_norm_date10(x) for x in tbl["date"].to_pylist()]
                    c_vals = [_norm_code6(x) for x in tbl["code"].to_pylist()]
                    for dv, cv in zip(d_vals, c_vals):
                        if dv <= max_d:
                            out_map.setdefault(dv, set()).add(cv)
        return out_map

    csi500_by_snap = _load_zz("zz500")
    csi1000_by_snap = _load_zz("zz1000")

    # CSI2000 月度权重（仅 <= max_d）
    w_files, _wd, _wt = s3.list_level(S3_CSI2000_WEIGHTS_PREFIX + "/", limit=100)
    csi2000_weights_by_ym: dict[str, dict[str, float]] = {}
    for fk in sorted(w_files):
        if not fk.endswith(".parquet"):
            continue
        ym = Path(fk).stem
        if len(ym) == 7 and ym > max_d[:7]:
            continue
        fb = s3.get_large(fk, missing=True)
        if fb is None:
            continue
        tbl = catalog.read_parquet_bytes(
            fb,
            columns=["date", "code", "weight"],
            source_label=fk,
            date_col="date",
        )
        del fb
        w_map: dict[str, float] = {}
        for cv, wv in zip(tbl["code"].to_pylist(), tbl["weight"].to_pylist()):
            if wv is not None and math.isfinite(float(wv)) and float(wv) > 0.0:
                w_map[_norm_code6(cv)] = float(wv)
        if w_map:
            csi2000_weights_by_ym[ym] = w_map

    return {
        "csi300_by_snap": csi300_by_snap,
        "csi500_by_snap": csi500_by_snap,
        "csi1000_by_snap": csi1000_by_snap,
        "csi2000_by_snap": csi2000_by_snap,
        "csi2000_weights_by_ym": csi2000_weights_by_ym,
    }


def _latest_before(snap_map: Mapping[str, Any], as_of_date: str) -> tuple[str | None, Any]:
    cands = [k for k in snap_map if k < as_of_date]
    if not cands:
        cands = [k for k in snap_map if k <= as_of_date]
    if not cands:
        return None, None
    best = max(cands)
    return best, snap_map[best]


def resolve_native_pool_for_date(
    code: str,
    as_of_date: str,
    pit_members: Mapping[str, Any],
) -> str:
    """严格用 < as_of_date 最新 PIT 成分归属原生池标签。"""
    _, s300 = _latest_before(pit_members["csi300_by_snap"], as_of_date)
    if s300 and code in s300:
        return "CSI300"
    _, s500 = _latest_before(pit_members["csi500_by_snap"], as_of_date)
    if s500 and code in s500:
        return "CSI500"
    _, s1000 = _latest_before(pit_members["csi1000_by_snap"], as_of_date)
    if s1000 and code in s1000:
        return "CSI1000"
    _, s2000 = _latest_before(pit_members["csi2000_by_snap"], as_of_date)
    if s2000 and code in s2000:
        return "CSI2000"
    return "NON_INDEX_LIQUID"


def load_dominant_futures_and_intraday(
    *,
    s3: LargeObjectNativeS3,
    catalog: DevSealedCatalog,
    cache_dir: str | Path,
    dates: Sequence[str],
    max_date: str = DEV_MAX_DATE,
) -> dict[str, Any]:
    """物理截断 futures daily.parquet (<=2025-09-30)，按 T-1 最大持仓量选主力并读取日内 1m 期指行情。"""
    max_d = validate_iso_date(max_date)
    c_dir = Path(cache_dir)
    c_dir.mkdir(parents=True, exist_ok=True)
    trunc_path = c_dir / "futures_daily_dev.parquet"
    if not trunc_path.is_file():
        man_raw = s3.get_large(f"{S3_FUTURES_ROOT}/TRANSFER_MANIFEST.json", missing=False)
        assert man_raw is not None
        man = json.loads(man_raw.decode("utf-8"))
        daily_entry = next(f for f in man["files"] if f["path"] == "daily.parquet")
        raw_daily = s3.get_large(f"{S3_FUTURES_ROOT}/daily.parquet", missing=False)
        assert raw_daily is not None
        materialize_truncated_parquet_slice(
            raw_daily,
            source_sha256=daily_entry["sha256"],
            out_path=trunc_path,
            date_col="date",
            max_date=max_d,
        )
        del raw_daily

    # 只读回读物理截断后的切片
    ftbl = catalog.read_parquet(
        str(trunc_path),
        columns=["rq_code", "date", "close", "open_interest"],
        date_col="date",
    )
    rq_codes = [str(x).strip() for x in ftbl["rq_code"].to_pylist()]
    f_dates = [_norm_date10(x) for x in ftbl["date"].to_pylist()]
    f_close = ftbl["close"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
    f_oi = ftbl["open_interest"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)

    # (family, date) -> [(oi, rq_code, close)] 和 (rq_code, date) -> close
    close_by_cd: dict[tuple[str, str], float] = {}
    oi_by_fd: dict[tuple[str, str], list[tuple[float, str, float]]] = {}
    for rc, ds, cl, oi in zip(rq_codes, f_dates, f_close.tolist(), f_oi.tolist()):
        fam = rc[:2].upper()
        if fam not in ("IF", "IC", "IM"):
            continue
        if not (math.isfinite(cl) and cl > 0.0):
            continue
        close_by_cd[(rc, ds)] = cl
        oi_v = oi if math.isfinite(oi) else 0.0
        oi_by_fd.setdefault((fam, ds), []).append((oi_v, rc, cl))

    all_fut_days = sorted({d for (_f, d) in oi_by_fd})
    dates_set = set(dates)
    dom_contract: dict[tuple[str, str], str] = {}
    chained_daily_marks: dict[str, dict[str, float]] = {}
    prev_level_by_fd: dict[tuple[str, str], float] = {}
    prev_day_by_d: dict[str, str] = {}
    level: dict[str, float] = {"IF": 3800.0, "IC": 5500.0, "IM": 5800.0}
    prev_day: str | None = None
    for ds in all_fut_days:
        if prev_day is not None:
            prev_day_by_d[ds] = prev_day
            day_m: dict[str, float] = {}
            for fam in ("IF", "IC", "IM"):
                prev_level_by_fd[(fam, ds)] = level[fam]
                # 严格按 T-1 最大持仓量选择当日主力合约（零前视！）
                prev_cands = oi_by_fd.get((fam, prev_day), [])
                if not prev_cands:
                    day_m[fam] = level[fam]
                    continue
                _, chosen_rc, prev_cl = max(prev_cands, key=lambda x: (x[0], x[1]))
                dom_contract[(fam, ds)] = chosen_rc
                cur_cl = close_by_cd.get((chosen_rc, ds))
                if cur_cl is not None and prev_cl > 0.0:
                    level[fam] = level[fam] * (cur_cl / prev_cl)
                day_m[fam] = level[fam]
            if ds in dates_set:
                chained_daily_marks[ds] = day_m
        prev_day = ds

    # 加载当日主力合约日内 1m 收盘序列（同时读取 reused 与 new，按 T-1 持仓量选分钟存档中可见主力并做因果同尺对齐）
    intraday_marks: dict[tuple[str, int], dict[str, float]] = {}
    intraday_1m_series: dict[str, dict[str, tuple[np.ndarray, np.ndarray]]] = {}  # date -> fam -> (bar_end_ns, close)
    for ds in dates:
        if ds > max_d:
            raise CausalLeakageError(f"futures minute 日期越界: {ds}")
        per_rc: dict[str, dict[int, float]] = {}
        for src_used in ("reused", "new"):
            raw_m = s3.get_large(f"{S3_FUTURES_ROOT}/minute/{src_used}/{ds}.parquet", missing=True)
            if raw_m is None:
                continue
            mtbl = catalog.read_parquet_bytes(
                raw_m,
                columns=["rq_code", "date", "timestamp", "close"],
                partition_date=ds,
                source_label=f"{S3_FUTURES_ROOT}/minute/{src_used}/{ds}.parquet",
                date_col="date",
            )
            del raw_m
            rc_m = [str(x).strip() for x in mtbl["rq_code"].to_pylist()]
            ts_m = mtbl["timestamp"].to_pylist()
            cl_m = mtbl["close"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            for rc, tv, cv in zip(rc_m, ts_m, cl_m.tolist()):
                fam = rc[:2].upper()
                if fam not in ("IF", "IC", "IM") or not (math.isfinite(cv) and cv > 0.0):
                    continue
                ns_local = (int(tv.hour) * 3600 + int(tv.minute) * 60 + int(tv.second)) * SECOND_NS
                per_rc.setdefault(rc, {})[ns_local] = cv

        p_day = prev_day_by_d.get(ds)
        day_series: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for fam in ("IF", "IC", "IM"):
            cands_rc = [rc for rc in per_rc if rc[:2].upper() == fam and per_rc[rc]]
            if not cands_rc:
                raise RuntimeError(f"[{ds}] 期指分钟线缺失品种 {fam}（已同时检查 reused 与 new）")
            pref_rc = dom_contract.get((fam, ds))
            if pref_rc is not None and pref_rc in cands_rc:
                chosen_min_rc = pref_rc
            else:
                oi_map: dict[str, float] = {}
                if p_day is not None:
                    for oi_v, rc_o, _cl_o in oi_by_fd.get((fam, p_day), []):
                        oi_map[rc_o] = oi_v
                chosen_min_rc = max(
                    cands_rc,
                    key=lambda rc_x: (oi_map.get(rc_x, -1.0), len(per_rc[rc_x]), rc_x),
                )
            pairs = sorted(per_rc[chosen_min_rc].items(), key=lambda x: x[0])
            b_arr = np.asarray([p[0] for p in pairs], dtype=np.int64)
            c_arr = np.asarray([p[1] for p in pairs], dtype=np.float64)
            if len(b_arr) < 60:
                raise RuntimeError(
                    f"[{ds}] 期指分钟线不足 60 根 bar: fam={fam}, rc={chosen_min_rc}, n={len(b_arr)}"
                )
            # 因果同尺对齐至 chained_daily_marks（优先用 T-1 收盘比例，避免与日终盯市产生价格尺度跳变）
            prev_cl_rc = close_by_cd.get((chosen_min_rc, p_day)) if p_day is not None else None
            prev_lvl = prev_level_by_fd.get((fam, ds))
            if prev_cl_rc is not None and prev_cl_rc > 0.0 and prev_lvl is not None and prev_lvl > 0.0:
                scale = float(prev_lvl) / float(prev_cl_rc)
            elif ds in chained_daily_marks and c_arr[-1] > 0.0:
                scale = float(chained_daily_marks[ds][fam]) / float(c_arr[-1])
            else:
                scale = 1.0
            c_scaled = c_arr * scale
            day_series[fam] = (b_arr, c_scaled)
            for ns_l, cv_s in zip(b_arr.tolist(), c_scaled.tolist()):
                if (ns_l % (5 * MINUTE_NS) == 0) or ns_l >= (14 * 60 + 50) * MINUTE_NS or ns_l <= (9 * 60 + 40) * MINUTE_NS:
                    intraday_marks.setdefault((ds, ns_l), {})[fam] = cv_s
        intraday_1m_series[ds] = day_series

    return {
        "daily_futures_marks": chained_daily_marks,
        "intraday_futures_marks": intraday_marks,
        "intraday_1m_series": intraday_1m_series,
        "dominant_contracts_count": len(dom_contract),
    }


def compute_chained_spot_index_marks(
    *,
    dates: Sequence[str],
    combined_close_marks: Mapping[str, Mapping[str, float]],
    pit_members: Mapping[str, Any],
) -> dict[str, dict[str, float]]:
    """按 PIT CSI300/500/1000 成分股等权日度真实收盘收益连乘构建现货指数基准（供期指贴水分列拆账）。"""
    levels: dict[str, float] = {"IF": 3800.0, "IC": 5500.0, "IM": 5800.0}
    idx_map = {
        "IF": "csi300_by_snap",
        "IC": "csi500_by_snap",
        "IM": "csi1000_by_snap",
    }
    out: dict[str, dict[str, float]] = {}
    prev_d: str | None = None
    for d in dates:
        if prev_d is not None:
            cm_prev = combined_close_marks.get(prev_d, {})
            cm_cur = combined_close_marks.get(d, {})
            for fam, snap_key in idx_map.items():
                _, members = _latest_before(pit_members[snap_key], d)
                if members:
                    rets: list[float] = []
                    for c in members:
                        p0 = cm_prev.get(c)
                        p1 = cm_cur.get(c)
                        if p0 and p1 and p0 > 0.0 and p1 > 0.0:
                            r = p1 / p0 - 1.0
                            if -0.25 <= r <= 0.25:
                                rets.append(r)
                    if rets:
                        levels[fam] *= (1.0 + float(np.mean(rets)))
        out[d] = dict(levels)
        prev_d = d
    return out


def build_pit_slice_weights(
    *,
    as_of_date: str,
    dates_all: Sequence[str],
    combined_close_marks: Mapping[str, Mapping[str, float]],
    combined_turnover_3m: Mapping[str, Mapping[str, float]],
    combined_vol_bp: Mapping[str, Mapping[str, float]],
    combined_depth_rmb: Mapping[str, Mapping[str, float]],
    pit_members: Mapping[str, Any],
    code_meta: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, dict[str, float]], dict[str, str]]:
    """严格用 < as_of_date 历史数据构建 7 大底仓切片权重（零预筛排除）。"""
    prev_days = [d for d in dates_all if d < as_of_date]
    if not prev_days:
        prev_days = [as_of_date]
    ref_day = prev_days[-1]
    hist_20 = prev_days[-20:]
    avail_codes = {
        c for c, px in combined_close_marks.get(ref_day, {}).items()
        if c in code_meta and math.isfinite(px) and px > 0.0
    }

    _, s300 = _latest_before(pit_members["csi300_by_snap"], as_of_date)
    _, s500 = _latest_before(pit_members["csi500_by_snap"], as_of_date)
    _, s1000 = _latest_before(pit_members["csi1000_by_snap"], as_of_date)
    _, s2000 = _latest_before(pit_members["csi2000_by_snap"], as_of_date)
    set300 = set(s300 or ()) & avail_codes
    set500 = set(s500 or ()) & avail_codes
    set1000 = set(s1000 or ()) & avail_codes
    set2000 = set(s2000 or ()) & avail_codes
    set1800 = set300 | set500 | set1000
    all_idx = set1800 | set2000

    def _equal_weights(cs: set[str]) -> dict[str, float]:
        if not cs:
            return {}
        w = 1.0 / float(len(cs))
        return {c: w for c in sorted(cs)}

    # CSI2000 使用最新 <= T-1 月度真实权重（缺失回退等权）
    _, w2000_raw = _latest_before(pit_members["csi2000_weights_by_ym"], as_of_date[:7])
    if w2000_raw:
        w2000_sub = {c: float(w2000_raw[c]) for c in sorted(set2000) if c in w2000_raw and float(w2000_raw[c]) > 0.0}
        s_w = sum(w2000_sub.values())
        w2000 = {c: v / s_w for c, v in w2000_sub.items()} if s_w > 0.0 else _equal_weights(set2000)
    else:
        w2000 = _equal_weights(set2000)

    # NON_INDEX_LIQUID：指数外按 < T 近 20 日 3m 成交额中位数排序取高流动前 500 股
    non_idx_cands = avail_codes - all_idx
    non_idx_scores: list[tuple[float, str]] = []
    for c in non_idx_cands:
        vals = [combined_turnover_3m.get(d, {}).get(c, 0.0) for d in hist_20]
        vals = [v for v in vals if v > 0.0]
        if vals:
            non_idx_scores.append((float(np.median(vals)), c))
    non_idx_scores.sort(key=lambda x: (-x[0], x[1]))
    set_non_idx = {c for _, c in non_idx_scores[:500]}

    # CUSTOM_VOL_DEPTH_TOP_BASKET：严格 < as_of_date 近 20 日 vol x depth 得分前 300 股
    custom_scores: list[tuple[float, str]] = []
    for c in avail_codes:
        vs = [combined_vol_bp.get(d, {}).get(c, 0.0) for d in hist_20]
        ds = [combined_depth_rmb.get(d, {}).get(c, 0.0) for d in hist_20]
        vs = [v for v in vs if v > 0.0]
        ds = [v for v in ds if v > 0.0]
        if vs and ds:
            custom_scores.append((float(np.mean(vs)) * float(np.mean(ds)), c))
    custom_scores.sort(key=lambda x: (-x[0], x[1]))
    set_custom = {c for _, c in custom_scores[:300]}

    slice_weights = {
        "CSI300": _equal_weights(set300),
        "CSI500": _equal_weights(set500),
        "CSI1000": _equal_weights(set1000),
        "CSI2000": w2000,
        "CSI1800": _equal_weights(set1800),
        "NON_INDEX_LIQUID": _equal_weights(set_non_idx),
        "CUSTOM_VOL_DEPTH_TOP_BASKET": _equal_weights(set_custom),
    }
    native_pool_map = {
        c: resolve_native_pool_for_date(c, as_of_date, pit_members)
        for c in avail_codes
    }
    return slice_weights, native_pool_map


def build_daily_limit_maps(
    *,
    dates: Sequence[str],
    combined_close_marks: Mapping[str, Mapping[str, float]],
    code_meta: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, float]]]:
    """基于 T-1 收盘价按板块规则 (10%/20%) 计算当日涨跌停价。"""
    lim_up: dict[str, dict[str, float]] = {}
    lim_dn: dict[str, dict[str, float]] = {}
    prev_cm: Mapping[str, float] = {}
    for d in dates:
        cur_cm = combined_close_marks.get(d, {})
        lu_d: dict[str, float] = {}
        ld_d: dict[str, float] = {}
        for c, px in cur_cm.items():
            # ast-grep-ignore: no-same-day-prev-price-fallback (frozen Wave 3 replay parity; Wave 4 uses load_authoritative_pit_daily_limits_and_adj)
            base_px = prev_cm.get(c, px)
            if not (math.isfinite(base_px) and base_px > 0.0):
                continue
            b = str(code_meta.get(c, {}).get("board", infer_board(c)))
            ld, lu = compute_limit_prices(float(base_px), b, is_st=False)
            ld_d[c] = float(ld)
            lu_d[c] = float(lu)
        lim_up[d] = lu_d
        lim_dn[d] = ld_d
        prev_cm = cur_cm
    return lim_up, lim_dn


def _prev_month_iso(ym: str) -> str:
    yr, mo = int(ym[:4]), int(ym[5:7])
    if mo == 1:
        return f"{yr - 1:04d}-12"
    return f"{yr:04d}-{mo - 1:02d}"


def _parse_bool_flag(val: Any) -> bool:
    if isinstance(val, (bool, np.bool_)):
        return bool(val)
    if val is None:
        return False
    if isinstance(val, (int, float, np.integer, np.floating)):
        fv = float(val)
        return math.isfinite(fv) and fv != 0.0
    s = str(val).strip().lower()
    return s in ("1", "true", "t", "yes", "y", "st", "*st")


def _parse_pos_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    fv = float(val)
    if math.isfinite(fv) and fv > 0.0:
        return fv
    return None


def _parse_nonneg_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    fv = float(val)
    if math.isfinite(fv) and fv >= 0.0:
        return fv
    return None


def load_authoritative_pit_daily_limits_and_adj(
    *,
    s3: LargeObjectNativeS3 | Any,
    catalog: DevSealedCatalog,
    dates: Sequence[str],
    code_meta: Mapping[str, Mapping[str, Any]] | None = None,
    markets: Sequence[str] = ("XSHE", "XSHG"),
    s3_prefix: str = S3_BARRA_PIT_DAILY_REF_STOCK,
    max_date: str = DEV_MAX_DATE,
) -> dict[str, Any]:
    """零 SQL 读取权威 PIT daily_ref/stock/{ym}.parquet（含前置月种子）构造涨跌停/ST/除权复权。

    硬不变量：
    1. 全部月表经 DevSealedCatalog.read_parquet_bytes(..., has_verified_partition_bound=False, date_col='date') 读取；
    2. 优先使用权威 limit_up/limit_down；缺省时仅用严格 < T 的 last_known_close[c] 或权威 prev_close 与真实 FLAG_IS_ST 推导，
       绝不回退当日收盘价 cur_cm[c]；
    3. 除权除息因子由严格 < T 的 last_known_close[c] 与权威除权前收 prev_close[T]（或可选复权/分红拆股列）因果推导。
    """
    max_d = validate_iso_date(max_date)
    dates_sorted = sorted({validate_iso_date(str(d)[:10]) for d in dates})
    if not dates_sorted:
        raise ValueError("dates 不能为空")
    if dates_sorted[-1] > max_d:
        raise CausalLeakageError(
            f"load_authoritative_pit_daily_limits_and_adj 拒绝越界日期: {dates_sorted[-1]} > {max_d}"
        )
    market_set = {str(m).strip().upper() for m in markets}
    target_months = sorted({d[:7] for d in dates_sorted})
    seed_month = _prev_month_iso(target_months[0])
    all_months = sorted({seed_month, *target_months})
    prefix_clean = s3_prefix.rstrip("/")

    rows_by_day: dict[str, dict[str, dict[str, Any]]] = {}
    schema_cols_seen: set[str] = set()
    months_read: list[str] = []
    seed_loaded = False

    def _get_bytes(key_path: str, *, allow_missing: bool) -> bytes | None:
        if hasattr(s3, "get_large"):
            return s3.get_large(key_path, missing=allow_missing)
        return s3.get(key_path)

    for ym in all_months:
        rk = f"{prefix_clean}/{ym}.parquet"
        is_seed_only = ym < target_months[0]
        raw = _get_bytes(rk, allow_missing=is_seed_only)
        if raw is None:
            if is_seed_only:
                continue
            raise FileNotFoundError(f"缺少权威 PIT daily_ref 月表: {rk}")
        avail = set(catalog.schema_names(raw, source_label=rk))
        schema_cols_seen.update(avail)
        base_req = ["date", "code"]
        opt_cands = [
            "market",
            "close",
            "prev_close",
            "limit_up",
            "limit_down",
            "is_suspended",
            "is_st",
            "st_flag",
            "adj_factor",
            "cum_adj_factor",
            "split_ratio",
            "cash_dividend",
        ]
        read_cols = list(dict.fromkeys([*base_req, *(c for c in opt_cands if c in avail)]))
        tbl = catalog.read_parquet_bytes(
            raw,
            columns=read_cols,
            has_verified_partition_bound=False,
            source_label=rk,
            date_col="date",
        )
        del raw
        months_read.append(ym)
        if is_seed_only:
            seed_loaded = True
        if tbl.num_rows == 0:
            continue
        col_dict = tbl.to_pydict()
        n_r = tbl.num_rows
        d_col = col_dict["date"]
        c_col = col_dict["code"]
        mkt_col = col_dict.get("market")
        cl_col = col_dict.get("close")
        pc_col = col_dict.get("prev_close")
        lu_col = col_dict.get("limit_up")
        ld_col = col_dict.get("limit_down")
        susp_col = col_dict.get("is_suspended")
        st_col = col_dict.get("is_st") if "is_st" in col_dict else col_dict.get("st_flag")
        adj_col = col_dict.get("cum_adj_factor") if "cum_adj_factor" in col_dict else col_dict.get("adj_factor")
        spl_col = col_dict.get("split_ratio")
        div_col = col_dict.get("cash_dividend")

        for i in range(n_r):
            ds = _norm_date10(d_col[i])
            if ds > max_d:
                raise CausalLeakageError(f"daily_ref 实读日期越界: {ds} > {max_d}")
            if mkt_col is not None:
                mk_s = str(mkt_col[i]).strip().upper()
                if mk_s and mk_s not in market_set:
                    continue
            cs = _norm_code6(c_col[i])
            if not cs:
                continue
            rows_by_day.setdefault(ds, {})[cs] = {
                "close": _parse_pos_float(cl_col[i]) if cl_col is not None else None,
                "prev_close": _parse_pos_float(pc_col[i]) if pc_col is not None else None,
                "limit_up": _parse_pos_float(lu_col[i]) if lu_col is not None else None,
                "limit_down": _parse_pos_float(ld_col[i]) if ld_col is not None else None,
                "is_suspended": _parse_bool_flag(susp_col[i]) if susp_col is not None else False,
                "has_st": st_col is not None,
                "is_st": _parse_bool_flag(st_col[i]) if st_col is not None else False,
                "cum_adj": _parse_pos_float(adj_col[i]) if adj_col is not None else None,
                "split_ratio": _parse_pos_float(spl_col[i]) if spl_col is not None else None,
                "cash_dividend": _parse_nonneg_float(div_col[i]) if div_col is not None else None,
            }

    last_known_close: dict[str, float] = {}
    last_known_cum_adj: dict[str, float] = {}
    last_is_st: dict[str, bool] = {}

    first_day = dates_sorted[0]
    for ds in sorted(d for d in rows_by_day if d < first_day):
        for cs, rec in rows_by_day[ds].items():
            if not rec["is_suspended"] and rec["close"] is not None:
                last_known_close[cs] = float(rec["close"])
            if rec["has_st"]:
                last_is_st[cs] = bool(rec["is_st"])
            if rec["cum_adj"] is not None:
                last_known_cum_adj[cs] = float(rec["cum_adj"])

    lim_up: dict[str, dict[str, float]] = {}
    lim_dn: dict[str, dict[str, float]] = {}
    is_st_map: dict[str, dict[str, bool]] = {}
    is_susp_map: dict[str, dict[str, bool]] = {}
    daily_corp_actions: dict[str, dict[str, dict[str, Any]]] = {}
    cum_adj_map: dict[str, dict[str, float]] = {}

    auth_limit_hits = 0
    derived_limit_hits = 0
    missing_limit_rows_no_prev = 0
    st_code_days = 0
    corp_action_events = 0
    suspended_carry_count = 0

    for d in dates_sorted:
        day_rows = rows_by_day.get(d, {})
        all_codes_d = sorted(set(day_rows.keys()) | set(last_known_close.keys()))
        lu_d: dict[str, float] = {}
        ld_d: dict[str, float] = {}
        st_d: dict[str, bool] = {}
        susp_d: dict[str, bool] = {}
        ca_d: dict[str, dict[str, Any]] = {}
        adj_d: dict[str, float] = {}

        for cs in all_codes_d:
            rec = day_rows.get(cs)
            prev_raw_close = last_known_close.get(cs)
            prev_cum_adj = last_known_cum_adj.get(cs, 1.0)
            st_flag = bool(rec["is_st"]) if (rec is not None and rec["has_st"]) else bool(last_is_st.get(cs, False))
            susp_flag = True if rec is None else bool(rec["is_suspended"])
            if susp_flag and prev_raw_close is not None:
                suspended_carry_count += 1
            st_d[cs] = st_flag
            susp_d[cs] = susp_flag
            if st_flag:
                st_code_days += 1

            ex_prev_close = rec["prev_close"] if rec is not None else None
            explicit_split = rec["split_ratio"] if rec is not None else None
            explicit_div = rec["cash_dividend"] if rec is not None else None
            explicit_cum_adj = rec["cum_adj"] if rec is not None else None

            step_adj = 1.0
            if explicit_cum_adj is not None and cs in last_known_cum_adj and prev_cum_adj > 0.0:
                cand_step = float(explicit_cum_adj) / float(prev_cum_adj)
                if math.isfinite(cand_step) and cand_step > 0.0:
                    step_adj = cand_step
            elif prev_raw_close is not None and ex_prev_close is not None and ex_prev_close > 0.0:
                ratio = float(prev_raw_close) / float(ex_prev_close)
                if math.isfinite(ratio) and ratio > 0.0 and abs(ratio - 1.0) > 1e-4:
                    step_adj = ratio

            is_explicit = bool(explicit_split is not None or explicit_div is not None)
            if is_explicit:
                share_mult = float(explicit_split) if explicit_split is not None else 1.0
                cash_div_ps = float(explicit_div) if explicit_div is not None else 0.0
            else:
                share_mult = float(step_adj) if abs(step_adj - 1.0) > 1e-4 else 1.0
                cash_div_ps = 0.0

            cur_cum_adj = float(explicit_cum_adj) if explicit_cum_adj is not None else (prev_cum_adj * step_adj)
            adj_d[cs] = cur_cum_adj

            if abs(share_mult - 1.0) > 1e-6 or cash_div_ps > 0.0 or abs(step_adj - 1.0) > 1e-4:
                corp_action_events += 1
                ca_d[cs] = {
                    "step_adj_factor": float(step_adj),
                    "share_mult": float(share_mult),
                    "cash_div_per_share": float(cash_div_ps),
                    "prev_raw_close": (float(prev_raw_close) if prev_raw_close is not None else None),
                    "ex_prev_close": (float(ex_prev_close) if ex_prev_close is not None else None),
                    "is_explicit_split_div": is_explicit,
                }

            auth_lu = rec["limit_up"] if rec is not None else None
            auth_ld = rec["limit_down"] if rec is not None else None
            if auth_lu is not None and auth_ld is not None and auth_lu >= auth_ld:
                lu_d[cs] = float(auth_lu)
                ld_d[cs] = float(auth_ld)
                auth_limit_hits += 1
            else:
                ref_prev = ex_prev_close if ex_prev_close is not None else prev_raw_close
                if ref_prev is not None and math.isfinite(ref_prev) and ref_prev > 0.0:
                    board_c = (
                        str(code_meta.get(cs, {}).get("board", infer_board(cs)))
                        if code_meta is not None
                        else infer_board(cs)
                    )
                    ld_val, lu_val = compute_limit_prices(float(ref_prev), board_c, is_st=st_flag)
                    ld_d[cs] = float(ld_val)
                    lu_d[cs] = float(lu_val)
                    derived_limit_hits += 1
                else:
                    missing_limit_rows_no_prev += 1

        lim_up[d] = lu_d
        lim_dn[d] = ld_d
        is_st_map[d] = st_d
        is_susp_map[d] = susp_d
        cum_adj_map[d] = adj_d
        if ca_d:
            daily_corp_actions[d] = ca_d

        # 严格在当日涨跌停与除权因子计算完毕后，才用当日有效收盘更新 last_known_close
        for cs, rec in day_rows.items():
            if not rec["is_suspended"] and rec["close"] is not None:
                last_known_close[cs] = float(rec["close"])
            if rec["has_st"]:
                last_is_st[cs] = bool(rec["is_st"])
            if cs in adj_d:
                last_known_cum_adj[cs] = float(adj_d[cs])

    return {
        "limit_up": lim_up,
        "limit_down": lim_dn,
        "is_st": is_st_map,
        "is_suspended": is_susp_map,
        "daily_corp_actions": daily_corp_actions,
        "cum_adj_factor": cum_adj_map,
        "audit": {
            "s3_prefix": prefix_clean,
            "months_read": months_read,
            "prior_seed_month": seed_month,
            "prior_seed_month_loaded": bool(seed_loaded),
            "auth_limit_hits": int(auth_limit_hits),
            "derived_limit_hits": int(derived_limit_hits),
            "missing_limit_rows_no_prev": int(missing_limit_rows_no_prev),
            "st_code_days": int(st_code_days),
            "corp_action_events": int(corp_action_events),
            "suspended_carry_count": int(suspended_carry_count),
            "schema_cols_seen": sorted(schema_cols_seen),
            "same_day_close_fallback_used": False,
            "database_queries": 0,
        },
    }
