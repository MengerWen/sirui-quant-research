"""波次 3 轨 C 核心建模引擎：物理分家（Grid18 vs ConfirmedWakeup）+ 因果标准化 + 折内去重准入 + LightGBM。

核心不变量：
1. 阶段 1 标签防火墙（P7）：max(label_eval_dates) <= "2024-06-28"，oof_label_days_touched == 0；
2. 物理分家：18 个整点网格行（Grid18Model，可使用 l2_pre60s_* + 快照 + 桥接列）与
   盘中十档确认唤醒行（ConfirmedWakeupModel，物理剔除全部 l2_pre60s_* 列，废弃无方向裸成交额唤醒）完全独立；
3. 严苛因果标准化：绝不用同截点或当日截面统计量标准化异步唤醒行，
   一切 (med, sd)、|corr|<0.70 族内去重、时间序列验证集正向净增益准入与 LightGBM 分裂
   严锁 day_idx < first_day_k - purge_days 且 maturity_day_idx < first_day_k - purge_days；
4. 仅物理切片已准入列 Z[:, admitted_col_indices] 送入 LightGBM，杜绝未准入列深度 1 孤立树；
5. 未建模行业/风格日内漂移方差显式计入 resid_edge_lcb_bp 残差不确定性扣减。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from research.t0_eval_fixture import dev_catalog, wave_spec_schema
from research.t0_eval_fixture.dev_catalog import (
    assert_zero_security_codes,
    file_sha256,
    scan_ast_raw_parquet_violations,
    scan_source_for_raw_parquet_violations,
    validate_iso_date,
)
from research.t0_eval_fixture.eval_kernel import CausalLeakageError, eval_kernel_sha256
from research.t0_track_b.dual_market_eval_v2 import (
    EXPECTED_BOOK_SHA256,
    EXPECTED_V2_DEV_CATALOG_SHA256,
    EXPECTED_V2_KERNEL_SHA256,
    EXPECTED_V2_WAVE_SPEC_SHA256,
)
from research.t0_track_b.panel_v2_schema import (
    AUCTION_TWO_SEG_COLS,
    BASE_SNAPSHOT_V2_COLS,
    CUTOFF_L2_FEATURE_COLS,
    ETF_159_LEAD_COLS,
)
from research.t0_wave2.dual_base_synthesis_v1 import (
    LCB_95_Z,
    TRACK_C_BRIDGE_CANDIDATE_COLS,
    UNLOCK_092503_NS,
    UNLOCK_093100_NS,
    UNLOCK_093500_NS,
    _col_med_sd_from_1d,
    compute_u2_wakeup_side_mask,
    fit_pava_block_hac_lcb,
)

WAVE3_CONTRACT_SCHEMA = "t0fp.wave3.four_track_contracts.v1.1"
WARMUP_CUTOFF_DATE = "2024-06-28"
DEFAULT_PURGE_DAYS = 1
DEFAULT_MAX_FAMILY_CORR = 0.70
VALID_REGIME_SCOPES = frozenset({"both", "grid18_only", "wakeup_only"})
CUTOFF_L2_PREFIX = "l2_pre60s_"


def assert_phase1_warmup_label_firewall(
    label_dates: Sequence[str] | np.ndarray,
    *,
    cutoff_date: str = WARMUP_CUTOFF_DATE,
) -> dict[str, Any]:
    """阶段 1 预热期标签硬防火墙（P7）：硬断言所有标签评估日期 <= 2024-06-28。"""
    cutoff = validate_iso_date(str(cutoff_date))
    raw_list = [str(d).strip()[:10] for d in label_dates]
    if not raw_list:
        raise ValueError("label_dates 不能为空")
    uniq = sorted({validate_iso_date(d) for d in raw_list})
    max_d = uniq[-1]
    if max_d > cutoff:
        raise CausalLeakageError(
            f"阶段 1 预热期标签防火墙拦截：max_label_date={max_d} > {cutoff}，严禁触碰 OOF 标签"
        )
    digest = sha256("\n".join(uniq).encode("utf-8")).hexdigest()
    return {
        "warmup_cutoff_date": cutoff,
        "first_label_date": uniq[0],
        "max_label_date": max_d,
        "n_unique_label_days": len(uniq),
        "oof_label_days_touched": 0,
        "warmup_dates_sha256": digest,
    }


def verify_wave3_frozen_contracts(
    contracts_json_path: str | Path,
    book_json_path: str | Path,
    *,
    extra_ast_scan_paths: Sequence[str | Path] = (),
) -> tuple[dict[str, Any], dict[str, Any]]:
    """核验波次 3 四轨总契约 v1.1、四个冻结文件 SHA-256 及全包 AST 零裸读 Parquet。"""
    k_sha = eval_kernel_sha256()
    if k_sha != EXPECTED_V2_KERNEL_SHA256:
        raise RuntimeError(f"eval_kernel.py SHA-256 漂移: {k_sha} != {EXPECTED_V2_KERNEL_SHA256}")
    c_sha = file_sha256(Path(dev_catalog.__file__).resolve())
    if c_sha != EXPECTED_V2_DEV_CATALOG_SHA256:
        raise RuntimeError(f"dev_catalog.py SHA-256 漂移: {c_sha} != {EXPECTED_V2_DEV_CATALOG_SHA256}")
    w_sha = file_sha256(Path(wave_spec_schema.__file__).resolve())
    if w_sha != EXPECTED_V2_WAVE_SPEC_SHA256:
        raise RuntimeError(f"wave_spec_schema.py SHA-256 漂移: {w_sha} != {EXPECTED_V2_WAVE_SPEC_SHA256}")

    book_p = Path(book_json_path).resolve()
    b_sha = file_sha256(book_p)
    if b_sha != EXPECTED_BOOK_SHA256:
        raise RuntimeError(f"book.json SHA-256 漂移: {b_sha} != {EXPECTED_BOOK_SHA256}")

    contract_p = Path(contracts_json_path).resolve()
    contract_doc = json.loads(contract_p.read_text(encoding="utf-8"))
    if contract_doc.get("schema") != WAVE3_CONTRACT_SCHEMA:
        raise ValueError(
            f"波次 3 契约 schema 不符: {contract_doc.get('schema')!r} != {WAVE3_CONTRACT_SCHEMA!r}"
        )
    fi = contract_doc.get("frozen_invariants", {})
    if fi.get("frozen_eval_kernel_sha256") != EXPECTED_V2_KERNEL_SHA256:
        raise ValueError("波次 3 契约 frozen_eval_kernel_sha256 与冻结内核不一致")
    if fi.get("frozen_dev_catalog_sha256") != EXPECTED_V2_DEV_CATALOG_SHA256:
        raise ValueError("波次 3 契约 frozen_dev_catalog_sha256 与冻结二极管不一致")
    if fi.get("frozen_wave_spec_schema_sha256") != EXPECTED_V2_WAVE_SPEC_SHA256:
        raise ValueError("波次 3 契约 frozen_wave_spec_schema_sha256 与冻结规格检查器不一致")
    if fi.get("warmup_cutoff_date") != WARMUP_CUTOFF_DATE:
        raise ValueError("波次 3 契约 warmup_cutoff_date 不符")

    # AST 零裸读 Parquet 扫描（覆盖冻结夹具、轨 B、波次 2、波次 3 轨 C 及额外脚本）
    w3_dir = Path(__file__).resolve().parent
    research_dir = w3_dir.parent
    scan_targets = [
        research_dir / "t0_eval_fixture",
        research_dir / "t0_track_b",
        research_dir / "t0_wave2",
        w3_dir,
        *(Path(p) for p in extra_ast_scan_paths),
    ]
    violations: list[dict[str, Any]] = []
    for target in scan_targets:
        t_res = Path(target).resolve()
        if t_res.is_file():
            violations.extend(
                scan_source_for_raw_parquet_violations(
                    t_res.read_text(encoding="utf-8"),
                    rel_path=t_res.name,
                )
            )
        elif t_res.is_dir():
            violations.extend(scan_ast_raw_parquet_violations(t_res))
    if violations:
        raise RuntimeError(f"检测到绕过 DevSealedCatalog 的裸 Parquet 调用: {violations}")

    summary = {
        "schema": WAVE3_CONTRACT_SCHEMA,
        "contracts_json_sha256": file_sha256(contract_p),
        "frozen_eval_kernel_sha256": k_sha,
        "frozen_dev_catalog_sha256": c_sha,
        "frozen_wave_spec_schema_sha256": w_sha,
        "frozen_book_json_sha256": b_sha,
        "warmup_cutoff_date": WARMUP_CUTOFF_DATE,
        "ast_raw_parquet_violations": 0,
        "verified": True,
    }
    assert_zero_security_codes(summary)
    return contract_doc, summary


# =============================================================================
# 一、动态特征插件注册表（PanelRow v2 + 波次 2/3 轨 A 桥接列 + 物理体制隔离）
# =============================================================================

@dataclass(frozen=True)
class FeatureSpec:
    name: str
    family: str
    regime_scope: str = "both"  # "both" | "grid18_only" | "wakeup_only"
    unlock_clock_ns: int = 0
    is_cutoff_l2: bool = False
    source_tag: str = "panel_v2"

    def __post_init__(self) -> None:
        if self.regime_scope not in VALID_REGIME_SCOPES:
            raise ValueError(f"非法 regime_scope: {self.regime_scope!r}")
        if self.name.startswith(CUTOFF_L2_PREFIX):
            if not self.is_cutoff_l2 or self.regime_scope != "grid18_only":
                raise ValueError(
                    f"l2_pre60s_* 列 {self.name!r} 必须强制标为 is_cutoff_l2=True 且 regime_scope='grid18_only'"
                )


class FeaturePluginRegistry:
    """动态特征插件注册表，强制约束 Grid18 与 ConfirmedWakeup 物理列隔离。"""

    def __init__(self) -> None:
        self._specs: dict[str, FeatureSpec] = {}

    def register_plugin_column(
        self,
        name: str,
        *,
        family: str,
        regime_scope: str = "both",
        unlock_clock_ns: int = 0,
        is_cutoff_l2: bool = False,
        source_tag: str = "plugin",
        overwrite: bool = False,
    ) -> FeatureSpec:
        col = str(name).strip()
        if not col:
            raise ValueError("特征列名不能为空")
        eff_l2 = bool(is_cutoff_l2 or col.startswith(CUTOFF_L2_PREFIX))
        eff_scope = "grid18_only" if eff_l2 else str(regime_scope)
        spec = FeatureSpec(
            name=col,
            family=str(family),
            regime_scope=eff_scope,
            unlock_clock_ns=int(unlock_clock_ns),
            is_cutoff_l2=eff_l2,
            source_tag=str(source_tag),
        )
        if col in self._specs and not overwrite:
            if self._specs[col] == spec:
                return self._specs[col]
            raise ValueError(f"重复注册特征列 {col!r}（且规格冲突）")
        self._specs[col] = spec
        return spec

    def register_plugin_columns(
        self,
        columns: Sequence[str],
        *,
        family: str,
        regime_scope: str = "both",
        unlock_clock_ns: int = 0,
        is_cutoff_l2: bool = False,
        source_tag: str = "plugin",
        overwrite: bool = False,
    ) -> list[FeatureSpec]:
        return [
            self.register_plugin_column(
                c,
                family=family,
                regime_scope=regime_scope,
                unlock_clock_ns=unlock_clock_ns,
                is_cutoff_l2=is_cutoff_l2,
                source_tag=source_tag,
                overwrite=overwrite,
            )
            for c in columns
        ]

    def get(self, name: str) -> FeatureSpec | None:
        return self._specs.get(name)

    def all_names(self) -> tuple[str, ...]:
        return tuple(self._specs.keys())

    def family_of(self, name: str) -> str:
        spec = self._specs.get(name)
        if spec is not None:
            return spec.family
        if name.startswith(CUTOFF_L2_PREFIX):
            return "cutoff_l2"
        return "plugin_misc"

    def select_columns_for_regime(
        self,
        available_cols: Sequence[str],
        regime: str,
    ) -> list[str]:
        """按运行体制物理筛选特征列；confirmed_wakeup 硬剔除一切 l2_pre60s_* 与 grid18_only 列。"""
        if regime not in ("grid18", "confirmed_wakeup"):
            raise ValueError(f"未知体制: {regime!r}")
        out: list[str] = []
        seen: set[str] = set()
        for c in available_cols:
            if c in seen:
                continue
            seen.add(c)
            is_l2_pref = c.startswith(CUTOFF_L2_PREFIX)
            spec = self._specs.get(c)
            if regime == "confirmed_wakeup":
                if is_l2_pref:
                    continue
                if spec is not None and (spec.is_cutoff_l2 or spec.regime_scope == "grid18_only"):
                    continue
                out.append(c)
            else:
                if spec is not None and spec.regime_scope == "wakeup_only":
                    continue
                out.append(c)
        if regime == "confirmed_wakeup":
            leaked = [c for c in out if c.startswith(CUTOFF_L2_PREFIX)]
            if leaked:
                raise RuntimeError(f"ConfirmedWakeup 列隔离违约：残留 l2_pre60s_* 列 {leaked}")
        return out


def _classify_base_snap_family(col: str) -> str:
    if col.startswith(("snap_l1_", "snap_l3_", "snap_l5_", "snap_l10_")):
        return "l10_imbalance"
    if col.startswith(("snap_book_slope_", "snap_total_qty_overhang")):
        return "book_slope_depth"
    if col.startswith(("snap_microprice_", "snap_spread_")):
        return "spread_micro"
    if col.startswith("snap_flow_signed_"):
        return "order_flow"
    if col.startswith("dist_to_limit_"):
        return "limit_distance"
    return "intraday_returns"


def _classify_bridge_family_and_unlock(col: str) -> tuple[str, int]:
    if col == "overnight_gap_barra_resid_bp":
        return "bridge_daily_gap", UNLOCK_093100_NS
    if col in ("g2_28col_auction_imbalance_orth_prior", "g2_28col_auction_revision_2seg_prior"):
        return "bridge_daily_auction", UNLOCK_092503_NS
    if col in (
        "g2_28col_tplusone_gainmass_overhang",
        "szse344_dir_taker_sweep_minus_maker_prior",
        "szse344_dir_cancel_phase_impact_prior",
        "surprise_szse344_vs_trait20d",
        "morning_szse344_prior_score_raw",
        "morning_szse344_prior_score_decayed",
    ):
        return "bridge_daily_0935", UNLOCK_093500_NS
    if col in ("trait20d_szse344_quantile_mean", "g2_28col_prev_closeauc_resid_prior"):
        return "bridge_daily_prevday", 0
    if col == "fut_ic_im_beta_matched_lead_3m_plus5s_bp":
        return "bridge_futures_lead", 0
    return "bridge_minute_stock", 0


def build_default_feature_registry() -> FeaturePluginRegistry:
    """构建预注册 PanelRow v2 全列 + Wave 2 桥接列的默认注册表。"""
    reg = FeaturePluginRegistry()
    for c in BASE_SNAPSHOT_V2_COLS:
        reg.register_plugin_column(c, family=_classify_base_snap_family(c), regime_scope="both", source_tag="panel_v2")
    for c in AUCTION_TWO_SEG_COLS:
        reg.register_plugin_column(c, family="auction_two_seg", regime_scope="both", source_tag="panel_v2")
    for c in ETF_159_LEAD_COLS:
        reg.register_plugin_column(c, family="etf_lead", regime_scope="both", source_tag="panel_v2")
    for c in CUTOFF_L2_FEATURE_COLS:
        reg.register_plugin_column(
            c,
            family="cutoff_l2",
            regime_scope="grid18_only",
            is_cutoff_l2=True,
            source_tag="cutoff_l2",
        )
    for c in TRACK_C_BRIDGE_CANDIDATE_COLS:
        fam, ulk = _classify_bridge_family_and_unlock(c)
        reg.register_plugin_column(c, family=fam, regime_scope="both", unlock_clock_ns=ulk, source_tag="wave2_bridge")
    return reg


# =============================================================================
# 二、盘口确认唤醒过滤（废弃无方向裸成交额唤醒）
# =============================================================================

def filter_confirmed_wakeups(
    *,
    trigger_kind: np.ndarray,
    base_valid_mask: np.ndarray,
    spread_bp: np.ndarray,
    max_spread_cap: np.ndarray,
    snap_l10_imb: np.ndarray,
    snap_flow_signed_15s: np.ndarray,
    snap_book_slope_buy: np.ndarray,
    snap_book_slope_sell: np.ndarray,
    dist_to_limit_up_bp: np.ndarray,
    dist_to_limit_down_bp: np.ndarray,
    ex_ante_entry_sweep_buy_bp: np.ndarray,
    ex_ante_entry_sweep_sell_bp: np.ndarray,
    prior_liq_rmb: np.ndarray | None = None,
    min_prior_liq_rmb: float = 40_000.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, int]]:
    """复用波次 2 双门禁过滤唤醒行：仅放行十档失衡+15s净流同向且深度有界的确认唤醒。

    默认 min_prior_liq_rmb = 40,000 RMB（对应 20k 分档拆单的 2x 事前流动性门槛），
    杜绝无依据的 200k 高门槛误杀中证 2000 流动股。
    """
    is_grid = np.asarray(trigger_kind) == 0
    allow_buy, allow_sell, stats = compute_u2_wakeup_side_mask(
        is_grid=is_grid,
        base_valid_mask=base_valid_mask,
        spread_bp=spread_bp,
        max_spread_cap=max_spread_cap,
        snap_l10_imb=snap_l10_imb,
        snap_flow_signed_15s=snap_flow_signed_15s,
        snap_book_slope_buy=snap_book_slope_buy,
        snap_book_slope_sell=snap_book_slope_sell,
        dist_to_limit_up_bp=dist_to_limit_up_bp,
        dist_to_limit_down_bp=dist_to_limit_down_bp,
        ex_ante_entry_sweep_buy_bp=ex_ante_entry_sweep_buy_bp,
        ex_ante_entry_sweep_sell_bp=ex_ante_entry_sweep_sell_bp,
        prior_liq_rmb=prior_liq_rmb,
        min_prior_liq_rmb=float(min_prior_liq_rmb),
    )
    is_wake = ~is_grid
    confirmed_mask = is_wake & (allow_buy | allow_sell)
    raw_wake_cnt = int(np.sum(is_wake))
    confirmed_cnt = int(np.sum(confirmed_mask))
    out_stats = {
        **stats,
        "raw_wakeup_rows": raw_wake_cnt,
        "confirmed_wakeup_rows": confirmed_cnt,
        "dropped_unconfirmed_wakeup_count": raw_wake_cnt - confirmed_cnt,
    }
    return confirmed_mask, allow_buy, allow_sell, out_stats


# =============================================================================
# 三、严苛因果标准化器（零同截点/当日截面统计量泄漏）
# =============================================================================

class CausalRollingStandardizer:
    """严格基于 < first_day_k - purge_days 已成熟历史拟合的逐列 (med, sd) 标准化器。

    transform() 仅使用拟合好的标量 (med_j, sd_j) 对每一行独立变换，
    物理杜绝异步唤醒行借用同时间桶或当日截面统计量造成任何横向/前视泄漏。
    """

    def __init__(self, *, clip_z: float = 5.0) -> None:
        self.clip_z = float(clip_z)
        self.feature_names: tuple[str, ...] = ()
        self.med: np.ndarray = np.zeros(0, dtype=np.float64)
        self.sd: np.ndarray = np.ones(0, dtype=np.float64)
        self.fitted_cutoff_day_idx: int | None = None
        self.fitted_n_rows: int = 0

    def fit(
        self,
        X: np.ndarray,
        feature_names: Sequence[str],
        *,
        day_idx: np.ndarray,
        maturity_day_idx: np.ndarray,
        first_day_k: int,
        purge_days: int = DEFAULT_PURGE_DAYS,
    ) -> CausalRollingStandardizer:
        X_arr = np.asarray(X)
        if X_arr.ndim != 2:
            raise ValueError(f"X 必须为二维矩阵，当前 ndim={X_arr.ndim}")
        names = tuple(str(c) for c in feature_names)
        if X_arr.shape[1] != len(names):
            raise ValueError(f"特征列数不匹配: {X_arr.shape[1]} != {len(names)}")
        d_arr = np.asarray(day_idx, dtype=np.int64)
        m_arr = np.asarray(maturity_day_idx, dtype=np.int64)
        if len(d_arr) != X_arr.shape[0] or len(m_arr) != X_arr.shape[0]:
            raise ValueError("day_idx / maturity_day_idx 与 X 行数不一致")
        if purge_days < 0:
            raise ValueError("purge_days 不能为负")
        strict_limit = int(first_day_k) - int(purge_days)
        if len(d_arr) == 0:
            raise CausalLeakageError("CausalRollingStandardizer.fit 传入空成熟训练集")
        if np.any(d_arr >= strict_limit):
            raise CausalLeakageError(
                f"标准化器泄漏：检测到训练行 day_idx={int(d_arr.max())} >= first_day_k - purge ({strict_limit})"
            )
        if np.any(m_arr >= strict_limit):
            raise CausalLeakageError(
                f"标准化器泄漏：检测到未成熟训练行 maturity_day_idx={int(m_arr.max())} >= first_day_k - purge ({strict_limit})"
            )

        p = len(names)
        med = np.zeros(p, dtype=np.float64)
        sd = np.ones(p, dtype=np.float64)
        n_rows = X_arr.shape[0]
        for j in range(p):
            col_1d = np.ascontiguousarray(X_arr[:, j])
            mv, sv = _col_med_sd_from_1d(col_1d, n_rows)
            med[j] = mv
            sd[j] = sv if (math.isfinite(sv) and sv > 1e-8) else 1.0

        self.feature_names = names
        self.med = med
        self.sd = sd
        self.fitted_cutoff_day_idx = strict_limit
        self.fitted_n_rows = n_rows
        return self

    def transform(
        self,
        X: np.ndarray,
        feature_names: Sequence[str] | None = None,
    ) -> np.ndarray:
        if not self.feature_names:
            raise RuntimeError("CausalRollingStandardizer 尚未 fit")
        X_arr = np.asarray(X, dtype=np.float64)
        if X_arr.ndim != 2:
            raise ValueError(f"X 必须为二维矩阵，当前 ndim={X_arr.ndim}")
        if feature_names is not None and tuple(feature_names) != self.feature_names:
            name_to_pos = {n: i for i, n in enumerate(feature_names)}
            missing = [n for n in self.feature_names if n not in name_to_pos]
            if missing:
                raise KeyError(f"transform 缺少已拟合列: {missing}")
            X_arr = X_arr[:, [name_to_pos[n] for n in self.feature_names]]
        elif X_arr.shape[1] != len(self.feature_names):
            raise ValueError(f"transform 列数不匹配: {X_arr.shape[1]} != {len(self.feature_names)}")

        n, p = X_arr.shape
        out = np.empty((n, p), dtype=np.float64)
        cz = self.clip_z
        for j in range(p):
            col = X_arr[:, j]
            mj = float(self.med[j])
            sj = float(self.sd[j])
            filled = np.where(np.isfinite(col), col, mj)
            z = (filled - mj) / sj
            np.clip(z, -cz, cz, out=out[:, j])
        return out

    def fit_transform(
        self,
        X: np.ndarray,
        feature_names: Sequence[str],
        *,
        day_idx: np.ndarray,
        maturity_day_idx: np.ndarray,
        first_day_k: int,
        purge_days: int = DEFAULT_PURGE_DAYS,
    ) -> np.ndarray:
        self.fit(
            X,
            feature_names,
            day_idx=day_idx,
            maturity_day_idx=maturity_day_idx,
            first_day_k=first_day_k,
            purge_days=purge_days,
        )
        return self.transform(X, feature_names)


# =============================================================================
# 四、折内 |corr|<0.70 族内去重 + 时间序列验证集正向净增益准入
# =============================================================================

def _safe_abs_corr_1d(x: np.ndarray, y: np.ndarray) -> float:
    xc = x - float(np.mean(x))
    yc = y - float(np.mean(y))
    nx = float(np.linalg.norm(xc))
    ny = float(np.linalg.norm(yc))
    if nx <= 1e-12 or ny <= 1e-12:
        return 0.0
    return abs(float(np.dot(xc, yc) / (nx * ny)))


def _make_lgb_params(
    *,
    num_threads: int = 1,
    seed: int = 42,
    n_samples: int = 1000,
    num_leaves: int = 15,
    max_depth: int = 4,
    learning_rate: float = 0.05,
    min_data_in_leaf: int = 30,
    lambda_l2: float = 10.0,
) -> dict[str, Any]:
    eff_min_leaf = min(int(min_data_in_leaf), max(5, int(n_samples) // 20))
    return {
        "objective": "regression",
        "metric": "l2",
        "boosting_type": "gbdt",
        "num_leaves": int(num_leaves),
        "max_depth": int(max_depth),
        "min_data_in_leaf": eff_min_leaf,
        "learning_rate": float(learning_rate),
        "feature_fraction": 0.90,
        "bagging_fraction": 0.90,
        "bagging_freq": 1,
        "lambda_l2": float(lambda_l2),
        "max_bin": 63,
        "force_col_wise": True,
        "deterministic": True,
        "verbose": -1,
        "num_threads": max(1, int(num_threads)),
        "seed": int(seed),
    }


def admit_features_mature_fold(
    *,
    X: np.ndarray,
    y: np.ndarray,
    feature_names: Sequence[str],
    day_idx: np.ndarray,
    maturity_day_idx: np.ndarray,
    first_day_k: int,
    registry: FeaturePluginRegistry,
    purge_days: int = DEFAULT_PURGE_DAYS,
    max_family_corr: float = DEFAULT_MAX_FAMILY_CORR,
    min_val_gain: float = 0.0,
    val_frac: float = 0.25,
    num_boost_round: int = 60,
    num_threads: int = 1,
    seed: int = 20261223,
    min_coverage: float = 0.05,
) -> tuple[list[int], list[str], dict[str, Any]]:
    """在严格 < first_day_k - purge_days 成熟历史上完成：
    (1) 时间序列内部切分 D_core / D_val（含 purge 隔离）；
    (2) D_core 快速 LightGBM gain + 单变量相关性按优先级排序，在每个特征族内执行 |corr| < 0.70 贪心去重；
    (3) 在 D_val 上用确定性排列 MSE 净增益筛选正增益特征（保留纯非线性交互项，过滤纯噪声列）。
    """
    import lightgbm as lgb

    names = [str(c) for c in feature_names]
    p = len(names)
    X_arr = np.asarray(X, dtype=np.float64)
    y_arr = np.asarray(y, dtype=np.float64)
    d_arr = np.asarray(day_idx, dtype=np.int64)
    m_arr = np.asarray(maturity_day_idx, dtype=np.int64)

    strict_limit = int(first_day_k) - int(purge_days)
    if np.any(d_arr >= strict_limit) or np.any(m_arr >= strict_limit):
        raise CausalLeakageError(
            f"折内准入泄漏：传入样本越过 first_day_k - purge_days ({strict_limit})"
        )
    if X_arr.shape != (len(y_arr), p) or len(d_arr) != len(y_arr):
        raise ValueError("admit_features_mature_fold 输入维度不匹配")

    fin_y = np.isfinite(y_arr)
    if not np.all(fin_y):
        X_arr, y_arr, d_arr, m_arr = X_arr[fin_y], y_arr[fin_y], d_arr[fin_y], m_arr[fin_y]

    n_tot = len(y_arr)
    if n_tot < 40 or p == 0:
        keep_idx = [j for j in range(p) if n_tot > 0 and float(np.mean(np.isfinite(X_arr[:, j]))) >= min_coverage]
        return keep_idx, [names[j] for j in keep_idx], {
            "strict_limit_day_idx": strict_limit,
            "n_mature_rows": int(n_tot),
            "fallback_small_sample": True,
            "dedup_dropped": [],
            "val_gain_dropped": [],
            "admitted_cols": [names[j] for j in keep_idx],
            "max_within_family_abs_corr": 0.0,
        }

    # 覆盖率与非退化常数过滤
    active_cols: list[int] = []
    cov_dropped: list[str] = []
    for j in range(p):
        col = X_arr[:, j]
        fin = np.isfinite(col)
        if float(np.mean(fin)) < min_coverage or float(np.std(col[fin])) <= 1e-10:
            cov_dropped.append(names[j])
        else:
            active_cols.append(j)
    if not active_cols:
        return [], [], {
            "strict_limit_day_idx": strict_limit,
            "n_mature_rows": int(n_tot),
            "cov_dropped": cov_dropped,
            "dedup_dropped": [],
            "val_gain_dropped": [],
            "admitted_cols": [],
            "max_within_family_abs_corr": 0.0,
        }

    # 时间序列内部切分（严格保证 core 成熟日 < val_first_day - purge_days）
    uniq_days = sorted({int(x) for x in d_arr.tolist()})
    n_u_days = len(uniq_days)
    if n_u_days < 4:
        # 极少数天数场景直接按单调顺序 70/30 切分且保留安全边界
        cut_pos = max(1, int(n_tot * (1.0 - val_frac)))
        core_mask = np.zeros(n_tot, dtype=bool)
        core_mask[:cut_pos] = True
        val_mask = ~core_mask
        core_limit = strict_limit
    else:
        n_val_days = max(1, int(round(n_u_days * float(val_frac))))
        split_pos = max(1, n_u_days - n_val_days)
        val_first_day = uniq_days[split_pos]
        val_mask = d_arr >= val_first_day
        core_limit = val_first_day - int(purge_days)
        core_mask = (d_arr < core_limit) & (m_arr < core_limit)
        if int(core_mask.sum()) < 20:
            # 当 purge 吞噬过多天数时放宽至 val_first_day 无重叠边界（仍严格 < first_day_k - purge）
            core_mask = (d_arr < val_first_day) & (m_arr < val_first_day)
            core_limit = val_first_day

    if int(core_mask.sum()) < 20 or int(val_mask.sum()) < 10:
        return active_cols, [names[j] for j in active_cols], {
            "strict_limit_day_idx": strict_limit,
            "n_mature_rows": int(n_tot),
            "fallback_insufficient_val_split": True,
            "cov_dropped": cov_dropped,
            "dedup_dropped": [],
            "val_gain_dropped": [],
            "admitted_cols": [names[j] for j in active_cols],
            "max_within_family_abs_corr": 0.0,
        }

    # 在 core 上独立拟合标准化器
    act_names = [names[j] for j in active_cols]
    std_core = CausalRollingStandardizer().fit(
        X_arr[core_mask][:, active_cols],
        act_names,
        day_idx=d_arr[core_mask],
        maturity_day_idx=m_arr[core_mask],
        first_day_k=core_limit,
        purge_days=0,
    )
    Z_core = std_core.transform(X_arr[core_mask][:, active_cols], act_names)
    y_core = y_arr[core_mask]
    Z_val = std_core.transform(X_arr[val_mask][:, active_cols], act_names)
    y_val = y_arr[val_mask]

    # 快速浅层 LightGBM 排序分（避免纯非线性交互项 x1*x2 被线性相关性误删）
    p_screen = _make_lgb_params(
        num_threads=num_threads,
        seed=seed,
        n_samples=len(y_core),
        num_leaves=15,
        max_depth=4,
        learning_rate=0.06,
        min_data_in_leaf=20,
        lambda_l2=5.0,
    )
    ds_scr = lgb.Dataset(Z_core.astype(np.float32), label=y_core, free_raw_data=True)
    bst_scr = lgb.train(p_screen, ds_scr, num_boost_round=min(40, int(num_boost_round)))
    gain_imp = np.asarray(bst_scr.feature_importance(importance_type="gain"), dtype=np.float64)
    gain_norm = gain_imp / max(float(np.max(gain_imp)), 1e-12)
    uni_corr = np.array([_safe_abs_corr_1d(Z_core[:, k], y_core) for k in range(len(active_cols))], dtype=np.float64)
    rank_score = gain_norm + 0.15 * uni_corr

    # 族内 |corr| < max_family_corr (0.70) 贪心去重
    by_family: dict[str, list[int]] = {}
    for local_k, col_name in enumerate(act_names):
        fam = registry.family_of(col_name)
        by_family.setdefault(fam, []).append(local_k)

    dedup_kept_local: list[int] = []
    dedup_dropped: list[dict[str, Any]] = []
    max_fam_corr_seen = 0.0

    for fam in sorted(by_family):
        members = sorted(by_family[fam], key=lambda k: (-float(rank_score[k]), act_names[k]))
        kept_in_fam: list[int] = []
        for cand_k in members:
            max_c = 0.0
            drop_by = ""
            for ref_k in kept_in_fam:
                cc = _safe_abs_corr_1d(Z_core[:, cand_k], Z_core[:, ref_k])
                if cc > max_c:
                    max_c = cc
                    drop_by = act_names[ref_k]
            if kept_in_fam and max_c >= float(max_family_corr):
                dedup_dropped.append({
                    "feature": act_names[cand_k],
                    "family": fam,
                    "dropped_by": drop_by,
                    "abs_corr": float(max_c),
                })
            else:
                if kept_in_fam:
                    max_fam_corr_seen = max(max_fam_corr_seen, max_c)
                kept_in_fam.append(cand_k)
        dedup_kept_local.extend(kept_in_fam)

    dedup_kept_local.sort()
    dedup_names = [act_names[k] for k in dedup_kept_local]

    # 时间序列验证集正向净增益准入（排列 MSE 增量 > min_val_gain）
    Z_core_d = Z_core[:, dedup_kept_local].astype(np.float32)
    Z_val_d = Z_val[:, dedup_kept_local].astype(np.float32)
    p_val = _make_lgb_params(
        num_threads=num_threads,
        seed=seed + 17,
        n_samples=len(y_core),
        num_leaves=15,
        max_depth=4,
        learning_rate=0.05,
        min_data_in_leaf=20,
        lambda_l2=8.0,
    )
    ds_val_fit = lgb.Dataset(Z_core_d, label=y_core, free_raw_data=True)
    bst_val = lgb.train(p_val, ds_val_fit, num_boost_round=int(num_boost_round))
    pred_base = bst_val.predict(Z_val_d, num_threads=max(1, int(num_threads))).astype(np.float64)
    mse_base = float(np.mean((y_val - pred_base) ** 2))
    mse_const = float(np.mean((y_val - float(np.mean(y_core))) ** 2))

    rng = np.random.default_rng(seed + 97)
    val_gains: dict[str, float] = {}
    admitted_local_pos: list[int] = []
    val_dropped: list[dict[str, Any]] = []
    n_v = len(y_val)

    for k_d, feat_name in enumerate(dedup_names):
        perm = rng.permutation(n_v)
        Z_perm = Z_val_d.copy()
        Z_perm[:, k_d] = Z_val_d[perm, k_d]
        p_perm = bst_val.predict(Z_perm, num_threads=max(1, int(num_threads))).astype(np.float64)
        mse_perm = float(np.mean((y_val - p_perm) ** 2))
        gain_v = mse_perm - mse_base
        val_gains[feat_name] = float(gain_v)
        if gain_v > float(min_val_gain):
            admitted_local_pos.append(dedup_kept_local[k_d])
        else:
            val_dropped.append({"feature": feat_name, "val_mse_gain": float(gain_v)})

    # 若总体模型优于常数基线但单列增益受弱信号稀释为空集，保留验证集增益最高的前 3 列以免误杀
    if not admitted_local_pos and mse_base < mse_const and dedup_kept_local:
        best_k = max(range(len(dedup_names)), key=lambda idx_k: val_gains[dedup_names[idx_k]])
        admitted_local_pos = [dedup_kept_local[best_k]]

    admitted_orig_indices = [active_cols[k] for k in admitted_local_pos]
    admitted_names = [names[j] for j in admitted_orig_indices]

    # 复核最终准入集合同族最大 |corr| 严格 < max_family_corr
    final_max_fam_corr = 0.0
    for i_a in range(len(admitted_local_pos)):
        fa = registry.family_of(admitted_names[i_a])
        for i_b in range(i_a + 1, len(admitted_local_pos)):
            if registry.family_of(admitted_names[i_b]) != fa:
                continue
            cc = _safe_abs_corr_1d(Z_core[:, admitted_local_pos[i_a]], Z_core[:, admitted_local_pos[i_b]])
            final_max_fam_corr = max(final_max_fam_corr, cc)
    if final_max_fam_corr >= float(max_family_corr):
        raise RuntimeError(
            f"族内去重不变量违约: final_max_fam_corr={final_max_fam_corr:.4f} >= {max_family_corr}"
        )

    audit = {
        "strict_limit_day_idx": strict_limit,
        "n_mature_rows": int(n_tot),
        "n_core_rows": int(np.sum(core_mask)),
        "n_val_rows": int(np.sum(val_mask)),
        "val_mse_const": float(mse_const),
        "val_mse_dedup_lgbm": float(mse_base),
        "cov_dropped": cov_dropped,
        "dedup_dropped_count": len(dedup_dropped),
        "dedup_dropped": dedup_dropped,
        "val_gain_dropped_count": len(val_dropped),
        "val_gain_dropped": val_dropped,
        "admitted_count": len(admitted_names),
        "admitted_cols": admitted_names,
        "max_within_family_abs_corr": float(final_max_fam_corr),
        "max_within_family_abs_corr_before_val_filter": float(max_fam_corr_seen),
    }
    return admitted_orig_indices, admitted_names, audit


# =============================================================================
# 五、未建模行业/风格残差不确定性估算
# =============================================================================

def estimate_unmodeled_industry_style_se_bp(
    *,
    resid_bp: np.ndarray,
    day_idx: np.ndarray,
    industry_id: np.ndarray | None = None,
    min_obs_per_day_ind: int = 3,
) -> float:
    """估算未建模行业/风格日内漂移在残差边际上的不确定性标准误 (bp)。

    当提供 industry_id 时，计算每日各行业组均值相对于全市场日均的超额漂移 RMS；
    若缺失 industry_id，则按日内残差均值离散度与截面波动率下界做保守估计。
    """
    r = np.asarray(resid_bp, dtype=np.float64)
    d = np.asarray(day_idx, dtype=np.int64)
    fin = np.isfinite(r)
    if int(np.sum(fin)) < 20:
        return 0.0
    r_f = r[fin]
    d_f = d[fin]
    if industry_id is not None:
        ind = np.asarray(industry_id)[fin]
        u_days = np.unique(d_f)
        excess_sq: list[float] = []
        for dv in u_days.tolist():
            dm = d_f == dv
            rd = r_f[dm]
            if len(rd) < min_obs_per_day_ind:
                continue
            d_mean = float(np.mean(rd))
            id_d = ind[dm]
            for iv in np.unique(id_d).tolist():
                im = id_d == iv
                if int(np.sum(im)) >= min_obs_per_day_ind:
                    diff = float(np.mean(rd[im])) - d_mean
                    excess_sq.append(diff * diff)
        if excess_sq:
            return float(math.sqrt(float(np.mean(excess_sq))))
    # 无行业分组时保守估计每日残差均值的波动
    u_days, inv = np.unique(d_f, return_inverse=True)
    if len(u_days) >= 3:
        cnt = np.bincount(inv).astype(np.float64)
        sm = np.bincount(inv, weights=r_f)
        day_means = sm / np.maximum(cnt, 1.0)
        return float(np.std(day_means, ddof=1))
    return 0.0


# =============================================================================
# 六、物理分家专模（Grid18Model / ConfirmedWakeupModel）与 Ridge 基线
# =============================================================================

@dataclass
class RegimeModelState:
    regime_name: str
    standardizer: CausalRollingStandardizer
    admitted_cols: tuple[str, ...]
    admitted_col_indices: tuple[int, ...]
    booster: Any
    pava_model: Any
    unmodeled_ind_style_se_bp: float
    residual_se_bp: float
    fold_audit: dict[str, Any] = field(default_factory=dict)


class RegimeLGBMModel:
    """单体制 LightGBM 非线性合成专模（严格因果标准化 + 物理列切片 + 残差不确定性 LCB）。"""

    regime_name: str = "grid18"

    def __init__(
        self,
        *,
        registry: FeaturePluginRegistry | None = None,
        purge_days: int = DEFAULT_PURGE_DAYS,
        max_family_corr: float = DEFAULT_MAX_FAMILY_CORR,
        num_boost_round: int = 120,
        num_leaves: int = 15,
        max_depth: int = 4,
        learning_rate: float = 0.05,
        min_data_in_leaf: int = 25,
        lambda_l2: float = 5.0,
        num_threads: int = 1,
        seed: int = 20261223,
        lcb_z: float = LCB_95_Z,
        pava_min_history: int = 200,
    ) -> None:
        self.registry = registry if registry is not None else build_default_feature_registry()
        self.purge_days = int(purge_days)
        self.max_family_corr = float(max_family_corr)
        self.num_boost_round = int(num_boost_round)
        self.num_leaves = int(num_leaves)
        self.max_depth = int(max_depth)
        self.learning_rate = float(learning_rate)
        self.min_data_in_leaf = int(min_data_in_leaf)
        self.lambda_l2 = float(lambda_l2)
        self.num_threads = max(1, int(num_threads))
        self.seed = int(seed)
        self.lcb_z = float(lcb_z)
        self.pava_min_history = int(pava_min_history)
        self.state: RegimeModelState | None = None

    def _validate_regime_rows(self, trigger_kind: np.ndarray, *, context: str) -> None:
        tk = np.asarray(trigger_kind)
        if self.regime_name == "grid18" and np.any(tk != 0):
            raise ValueError(f"Grid18Model({context}) 拒绝非整点网格唤醒行 (trigger_kind != 0)")
        if self.regime_name == "confirmed_wakeup" and np.any(tk == 0):
            raise ValueError(f"ConfirmedWakeupModel({context}) 拒绝整点网格行 (trigger_kind == 0)")

    def _resolve_regime_columns(
        self,
        feature_names: Sequence[str],
        force_features: Sequence[str] | None,
    ) -> tuple[list[int], list[str]]:
        if force_features is not None:
            for c in force_features:
                if self.regime_name == "confirmed_wakeup" and (
                    c.startswith(CUTOFF_L2_PREFIX)
                    or (self.registry.get(c) is not None and self.registry.get(c).is_cutoff_l2)  # type: ignore[union-attr]
                ):
                    raise ValueError(f"ConfirmedWakeupModel 严禁传入截点 L2 列: {c!r}")
            name_to_idx = {c: i for i, c in enumerate(feature_names)}
            allowed = list(force_features)
            return [name_to_idx[c] for c in allowed], allowed
        allowed = self.registry.select_columns_for_regime(feature_names, self.regime_name)
        name_to_idx = {c: i for i, c in enumerate(feature_names)}
        return [name_to_idx[c] for c in allowed], allowed

    def fit(
        self,
        X: np.ndarray,
        y_bp: np.ndarray,
        feature_names: Sequence[str],
        *,
        trigger_kind: np.ndarray,
        day_idx: np.ndarray,
        maturity_day_idx: np.ndarray,
        first_day_k: int,
        industry_id: np.ndarray | None = None,
        skip_admission: bool = False,
        force_features: Sequence[str] | None = None,
    ) -> RegimeModelState:
        import lightgbm as lgb

        self._validate_regime_rows(trigger_kind, context="fit")
        strict_limit = int(first_day_k) - self.purge_days
        d_arr = np.asarray(day_idx, dtype=np.int64)
        m_arr = np.asarray(maturity_day_idx, dtype=np.int64)
        if np.any(d_arr >= strict_limit) or np.any(m_arr >= strict_limit):
            raise CausalLeakageError(
                f"{self.regime_name}.fit 泄漏：样本越过 first_day_k - purge_days ({strict_limit})"
            )

        reg_col_idx, reg_col_names = self._resolve_regime_columns(feature_names, force_features)
        if not reg_col_names:
            raise ValueError(f"{self.regime_name} 物理列筛选后无可用特征")

        # 物理切片：确认唤醒模型在此之后根本看不到 l2_pre60s_* 任何字节
        X_reg = np.asarray(X, dtype=np.float64)[:, reg_col_idx]
        y_arr = np.asarray(y_bp, dtype=np.float64)

        if skip_admission:
            adm_local_idx = list(range(len(reg_col_names)))
            adm_cols = list(reg_col_names)
            adm_audit: dict[str, Any] = {
                "skipped_admission": True,
                "admitted_cols": adm_cols,
                "strict_limit_day_idx": strict_limit,
            }
        else:
            adm_local_idx, adm_cols, adm_audit = admit_features_mature_fold(
                X=X_reg,
                y=y_arr,
                feature_names=reg_col_names,
                day_idx=d_arr,
                maturity_day_idx=m_arr,
                first_day_k=first_day_k,
                registry=self.registry,
                purge_days=self.purge_days,
                max_family_corr=self.max_family_corr,
                num_boost_round=min(60, self.num_boost_round),
                num_threads=self.num_threads,
                seed=self.seed,
            )

        if not adm_cols:
            # 极端空准入回退常数均值（零特征分裂）
            self.state = RegimeModelState(
                regime_name=self.regime_name,
                standardizer=CausalRollingStandardizer().fit(
                    X_reg[:, :1], reg_col_names[:1],
                    day_idx=d_arr, maturity_day_idx=m_arr,
                    first_day_k=first_day_k, purge_days=self.purge_days,
                ),
                admitted_cols=(),
                admitted_col_indices=(),
                booster=None,
                pava_model=None,
                unmodeled_ind_style_se_bp=estimate_unmodeled_industry_style_se_bp(
                    resid_bp=y_arr, day_idx=d_arr, industry_id=industry_id,
                ),
                residual_se_bp=float(np.std(y_arr, ddof=1)) if len(y_arr) > 1 else 0.0,
                fold_audit={"admission": adm_audit, "booster_num_feature": 0, "empty_admitted_fallback": True},
            )
            return self.state

        # 物理切片：仅用已准入列拟合标准化器与 LightGBM
        X_adm = X_reg[:, adm_local_idx]
        std = CausalRollingStandardizer().fit(
            X_adm,
            adm_cols,
            day_idx=d_arr,
            maturity_day_idx=m_arr,
            first_day_k=first_day_k,
            purge_days=self.purge_days,
        )
        Z_adm = std.transform(X_adm, adm_cols).astype(np.float32)

        params = _make_lgb_params(
            num_threads=self.num_threads,
            seed=self.seed,
            n_samples=len(y_arr),
            num_leaves=self.num_leaves,
            max_depth=self.max_depth,
            learning_rate=self.learning_rate,
            min_data_in_leaf=self.min_data_in_leaf,
            lambda_l2=self.lambda_l2,
        )
        ds = lgb.Dataset(Z_adm, label=y_arr, feature_name=adm_cols, free_raw_data=True)
        booster = lgb.train(params, ds, num_boost_round=self.num_boost_round)
        if int(booster.num_feature()) != len(adm_cols):
            raise RuntimeError(
                f"{self.regime_name} LightGBM 输入列数违约: {booster.num_feature()} != {len(adm_cols)}"
            )

        tr_pred = booster.predict(Z_adm, num_threads=self.num_threads).astype(np.float64)
        tr_resid = y_arr - tr_pred
        ind_style_se = estimate_unmodeled_industry_style_se_bp(
            resid_bp=tr_resid, day_idx=d_arr, industry_id=industry_id,
        )
        resid_se = float(np.std(tr_resid, ddof=1) / math.sqrt(max(1.0, float(len(tr_resid)) / 50.0))) if len(tr_resid) > 2 else 0.0

        pava_model = None
        if len(y_arr) >= self.pava_min_history:
            pava_model = fit_pava_block_hac_lcb(
                hist_scores=tr_pred,
                hist_y_std=y_arr,
                hist_day_idx=d_arr,
                min_history=self.pava_min_history,
                min_block_days=3,
            )

        adm_orig_indices = tuple(reg_col_idx[k] for k in adm_local_idx)
        self.state = RegimeModelState(
            regime_name=self.regime_name,
            standardizer=std,
            admitted_cols=tuple(adm_cols),
            admitted_col_indices=adm_orig_indices,
            booster=booster,
            pava_model=pava_model,
            unmodeled_ind_style_se_bp=float(ind_style_se),
            residual_se_bp=float(resid_se),
            fold_audit={
                "regime_name": self.regime_name,
                "strict_limit_day_idx": strict_limit,
                "n_train_rows": int(len(y_arr)),
                "regime_candidate_cols": reg_col_names,
                "admitted_cols": adm_cols,
                "dropped_cutoff_l2_count": int(
                    sum(1 for c in feature_names if c.startswith(CUTOFF_L2_PREFIX))
                ) if self.regime_name == "confirmed_wakeup" else 0,
                "booster_num_feature": int(booster.num_feature()),
                "unmodeled_ind_style_se_bp": float(ind_style_se),
                "residual_se_bp": float(resid_se),
                "admission": adm_audit,
            },
        )
        return self.state

    def predict(
        self,
        X: np.ndarray,
        feature_names: Sequence[str],
        *,
        trigger_kind: np.ndarray,
        side: np.ndarray | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        """输出 (resid_edge_bp, resid_edge_lcb_bp)。

        若传入 side ('buy' / 'sell')，输出方向化预测（sell 取反号）；
        未传入 side 时默认按 buy 方向（+pred）输出。
        """
        if self.state is None:
            raise RuntimeError(f"{self.regime_name} 尚未 fit")
        self._validate_regime_rows(trigger_kind, context="predict")
        n = np.asarray(X).shape[0]
        if n == 0:
            return np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.float64)

        if self.state.booster is None or not self.state.admitted_cols:
            raw_pred = np.zeros(n, dtype=np.float64)
            pava_se = np.full(n, self.state.residual_se_bp, dtype=np.float64)
        else:
            name_to_idx = {c: i for i, c in enumerate(feature_names)}
            missing = [c for c in self.state.admitted_cols if c not in name_to_idx]
            if missing:
                raise KeyError(f"{self.regime_name}.predict 缺少已准入列: {missing}")
            # 确认唤醒模型绝不访问任何 l2_pre60s_* 列
            if self.regime_name == "confirmed_wakeup":
                bad = [c for c in self.state.admitted_cols if c.startswith(CUTOFF_L2_PREFIX)]
                if bad:
                    raise RuntimeError(f"ConfirmedWakeupModel.predict 违约访问 L2 列: {bad}")
            X_adm = np.asarray(X, dtype=np.float64)[:, [name_to_idx[c] for c in self.state.admitted_cols]]
            Z_adm = self.state.standardizer.transform(X_adm, self.state.admitted_cols).astype(np.float32)
            raw_pred = self.state.booster.predict(Z_adm, num_threads=self.num_threads).astype(np.float64)
            if self.state.pava_model is not None and not self.state.pava_model.is_fallback:
                # 取台阶块 HAC SE（未建模行业/风格不确定性正交叠加）
                blk_edges = self.state.pava_model.block_upper_edges
                if len(blk_edges) == 1:
                    b_id = np.zeros(n, dtype=np.int32)
                else:
                    b_id = np.clip(np.searchsorted(blk_edges[:-1], raw_pred, side="right"), 0, len(blk_edges) - 1)
                blk_se = self.state.pava_model.block_se_hac[b_id]
                pava_se = np.where(np.isfinite(blk_se), blk_se, self.state.residual_se_bp)
            else:
                pava_se = np.full(n, self.state.residual_se_bp, dtype=np.float64)

        if side is not None:
            s_arr = np.asarray(side, dtype=object)
            sgn = np.where(s_arr == "sell", -1.0, 1.0)
            signed_pred = raw_pred * sgn
        else:
            signed_pred = raw_pred

        # 残差不确定性合成：PAVA/模型估计 SE 与未建模行业/风格日内漂移 SE 正交叠加
        total_se = np.sqrt(pava_se ** 2 + float(self.state.unmodeled_ind_style_se_bp) ** 2)
        resid_lcb = signed_pred - self.lcb_z * total_se
        return signed_pred, resid_lcb


class Grid18Model(RegimeLGBMModel):
    """整点 18 网格专模（可使用 l2_pre60s_* + 十档快照 + 桥接特征）。"""

    regime_name = "grid18"


class ConfirmedWakeupModel(RegimeLGBMModel):
    """盘中十档确认唤醒专模（物理剔除全部 l2_pre60s_* 列）。"""

    regime_name = "confirmed_wakeup"


class RidgeBaselineModel:
    """同折成熟历史闭式 Ridge 线性基线，供非线性 LightGBM 严格同台对照。"""

    def __init__(self, *, alpha: float = 10.0, purge_days: int = DEFAULT_PURGE_DAYS) -> None:
        self.alpha = float(alpha)
        self.purge_days = int(purge_days)
        self.standardizer = CausalRollingStandardizer()
        self.weights: np.ndarray = np.zeros(0, dtype=np.float64)
        self.intercept: float = 0.0
        self.feature_names: tuple[str, ...] = ()

    def fit(
        self,
        X: np.ndarray,
        y: np.ndarray,
        feature_names: Sequence[str],
        *,
        day_idx: np.ndarray,
        maturity_day_idx: np.ndarray,
        first_day_k: int,
    ) -> RidgeBaselineModel:
        Z = self.standardizer.fit_transform(
            X, feature_names,
            day_idx=day_idx, maturity_day_idx=maturity_day_idx,
            first_day_k=first_day_k, purge_days=self.purge_days,
        )
        y_arr = np.asarray(y, dtype=np.float64)
        self.intercept = float(np.mean(y_arr))
        yc = y_arr - self.intercept
        p = Z.shape[1]
        gram = Z.T @ Z
        gram[np.diag_indices(p)] += self.alpha
        rhs = Z.T @ yc
        try:
            self.weights = np.linalg.solve(gram, rhs)
        except np.linalg.LinAlgError:
            self.weights, *_ = np.linalg.lstsq(gram, rhs, rcond=1e-8)
        self.feature_names = tuple(feature_names)
        return self

    def predict(self, X: np.ndarray, feature_names: Sequence[str] | None = None) -> np.ndarray:
        Z = self.standardizer.transform(X, feature_names or self.feature_names)
        return Z @ self.weights + self.intercept


# =============================================================================
# 七、双体制分家滚动管道 SplitRegimeSynthPipeline
# =============================================================================

class SplitRegimeSynthPipeline:
    """将整点网格行与盘中确认唤醒行完全物理分家后按扩展折滚动训练与预测。"""

    def __init__(
        self,
        *,
        registry: FeaturePluginRegistry | None = None,
        purge_days: int = DEFAULT_PURGE_DAYS,
        max_family_corr: float = DEFAULT_MAX_FAMILY_CORR,
        phase1_warmup_only: bool = True,
        warmup_cutoff_date: str = WARMUP_CUTOFF_DATE,
        num_boost_round: int = 80,
        num_threads: int = 1,
        seed: int = 20261223,
    ) -> None:
        self.registry = registry if registry is not None else build_default_feature_registry()
        self.purge_days = int(purge_days)
        self.max_family_corr = float(max_family_corr)
        self.phase1_warmup_only = bool(phase1_warmup_only)
        self.warmup_cutoff_date = str(warmup_cutoff_date)
        self.num_boost_round = int(num_boost_round)
        self.num_threads = max(1, int(num_threads))
        self.seed = int(seed)

    def fit_predict_expanding_folds(
        self,
        *,
        X: np.ndarray,
        y_resid_bp: np.ndarray,
        feature_names: Sequence[str],
        dates: Sequence[str] | np.ndarray,
        day_idx: np.ndarray,
        maturity_day_idx: np.ndarray,
        trigger_kind: np.ndarray,
        confirmed_wakeup_mask: np.ndarray,
        fold_first_day_indices: Sequence[int],
        industry_id: np.ndarray | None = None,
    ) -> dict[str, Any]:
        """按扩展折预测双体制 resid_edge_bp 与 resid_edge_lcb_bp（buy 方向基线，sell 取对称反号扣减 SE）。"""
        d_strs = [str(d)[:10] for d in dates]
        firewall_audit: dict[str, Any] | None = None
        if self.phase1_warmup_only:
            firewall_audit = assert_phase1_warmup_label_firewall(d_strs, cutoff_date=self.warmup_cutoff_date)

        n = len(d_strs)
        d_arr = np.asarray(day_idx, dtype=np.int64)
        m_arr = np.asarray(maturity_day_idx, dtype=np.int64)
        tk = np.asarray(trigger_kind)
        cw = np.asarray(confirmed_wakeup_mask, dtype=bool)
        is_grid = tk == 0
        is_conf_wake = (~is_grid) & cw
        dropped_unconf_wake = int(np.sum((~is_grid) & (~cw)))

        pred_buy = np.full(n, np.nan, dtype=np.float64)
        pred_buy_lcb = np.full(n, np.nan, dtype=np.float64)
        pred_sell = np.full(n, np.nan, dtype=np.float64)
        pred_sell_lcb = np.full(n, np.nan, dtype=np.float64)
        regime_label = np.full(n, "dropped_unconfirmed_wakeup", dtype=object)
        regime_label[is_grid] = "grid18"
        regime_label[is_conf_wake] = "confirmed_wakeup"
        evaluated_mask = np.zeros(n, dtype=bool)

        sorted_fds = sorted({int(fd) for fd in fold_first_day_indices})
        fold_audits: list[dict[str, Any]] = []

        for f_i, fd in enumerate(sorted_fds):
            fd_next = sorted_fds[f_i + 1] if (f_i + 1) < len(sorted_fds) else (int(d_arr.max()) + 1 if n > 0 else fd + 1)
            strict_limit = fd - self.purge_days
            tr_base = (d_arr < strict_limit) & (m_arr < strict_limit)
            te_base = (d_arr >= fd) & (d_arr < fd_next)
            f_rec: dict[str, Any] = {
                "fold_idx": f_i,
                "first_day_idx": fd,
                "strict_limit_day_idx": strict_limit,
                "next_fold_day_idx": fd_next,
            }

            for reg_cls, reg_mask, reg_tag in (
                (Grid18Model, is_grid, "grid18"),
                (ConfirmedWakeupModel, is_conf_wake, "confirmed_wakeup"),
            ):
                tr_idx = np.flatnonzero(tr_base & reg_mask)
                te_idx = np.flatnonzero(te_base & reg_mask)
                if len(te_idx) == 0:
                    f_rec[reg_tag] = {"skipped": True, "reason": "no_test_rows"}
                    continue
                if len(tr_idx) < 30:
                    f_rec[reg_tag] = {"skipped": True, "reason": "insufficient_mature_train", "n_train": int(len(tr_idx))}
                    continue

                model = reg_cls(
                    registry=self.registry,
                    purge_days=self.purge_days,
                    max_family_corr=self.max_family_corr,
                    num_boost_round=self.num_boost_round,
                    num_threads=self.num_threads,
                    seed=self.seed + f_i * 13,
                )
                ind_tr = None if industry_id is None else np.asarray(industry_id)[tr_idx]
                st = model.fit(
                    X[tr_idx], y_resid_bp[tr_idx], feature_names,
                    trigger_kind=tk[tr_idx],
                    day_idx=d_arr[tr_idx],
                    maturity_day_idx=m_arr[tr_idx],
                    first_day_k=fd,
                    industry_id=ind_tr,
                )
                pb, pbl = model.predict(
                    X[te_idx], feature_names,
                    trigger_kind=tk[te_idx],
                    side=np.full(len(te_idx), "buy", dtype=object),
                )
                ps, psl = model.predict(
                    X[te_idx], feature_names,
                    trigger_kind=tk[te_idx],
                    side=np.full(len(te_idx), "sell", dtype=object),
                )
                pred_buy[te_idx] = pb
                pred_buy_lcb[te_idx] = pbl
                pred_sell[te_idx] = ps
                pred_sell_lcb[te_idx] = psl
                evaluated_mask[te_idx] = True
                f_rec[reg_tag] = st.fold_audit
            fold_audits.append(f_rec)

        return {
            "firewall_audit": firewall_audit,
            "dropped_unconfirmed_wakeup_count": dropped_unconf_wake,
            "regime_label": regime_label,
            "evaluated_mask": evaluated_mask,
            "resid_edge_buy_bp": pred_buy,
            "resid_edge_buy_lcb_bp": pred_buy_lcb,
            "resid_edge_sell_bp": pred_sell,
            "resid_edge_sell_lcb_bp": pred_sell_lcb,
            "fold_audits": fold_audits,
        }
