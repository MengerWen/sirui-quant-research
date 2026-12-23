"""波次 2 双底座零 SQL 融合与正交机制阶梯实证引擎 (U1-U5)。

严格零字节修改冻结文件（eval_kernel.py / dev_catalog.py / wave_spec_schema.py / book.json），
合流轨道 B（425 日 R-clock 十档快照 + 截点前窄窗 L2）与轨道 C 跨机清洁桥接特征
（daily_priors.parquet + minute_features/<YYYY-MM-DD>.parquet），实现：
- U1：主成交尺锁定 causal_next_snap_taker（t0+3s 下一 R-clock 快照真实对手一档 + 10万十档扫单附加冲击），
  主期限 5m 并覆盖全 6 期限 ['3m','5m','15m','30m','60m','session_end']，额外输出零证券代码 308 维逐日整户及分侧净收益序列；
- U2：零 SQL 盘口确认唤醒过滤（严格 <= decision_at_ns 因果盘口有效、对侧十档深度与事前扫单有界、
  snap_l10_imb 与 snap_flow_signed_15s 严格同号）+ grid18_only 与 grid18_plus_l10_confirmed_wakeup 对照切片；
- U3：双端闭环事前成本（建仓到达半价差含1分钱Tick地板 + 事前扫单垫传入 half_spread_bp；
  <first_day_k 统计的目标退出槽位事前预期半价差含1分钱Tick地板 + 退出扫单垫传入 extra_depth_bp）
  + 15 个月度 OOF 折分 grid/wakeup 单调 PAVA 合并台阶块 Newey-West HAC(lag=5) 单侧 95% 置信下界 z_LCB；
- U4：同截点 (date, decision_at_ns) 跨股 20d-Beta 离散整笔配平双向对冲（直接复用冻结 size_compromise_100k_order
  与 T1StockInventory 精确预演每笔名义金额 V_hat_i，剔除 <20,000 RMB 及在途持仓互斥冲突单，仅放行联合净边际>0
  且多空 Beta 调整名义敞口有界配平的配对前缀；对 t0+3s 入场锁死未成交单实施严格 ack_abs_ns < t_now_abs 因果事后回滚，
  确保零 3 秒前视且与冻结 eval_kernel 库存/在途锁 100% 对齐）；
- U5：跨机桥接精确纳秒因果对齐（bar_end_ns <= decision_at_ns、期指 fut_avail_ns = bar_end_ns + 5s <= decision_at_ns、
  各先验按 unlock_clock_ns 硬掩码）、紧凑有效行连续前缀零拷贝高速 med/sd + 单遍双臂联合正规方程 + 月折级多线程并发、
  残差浅树仅切片传入已准入列 X[:, admitted_cols]（物理根除未准入列深度 1 孤立树）、
  主对称检验 Arm W0 vs Arm W1（深市 TrialLedger 默认读取 spec.inherited_trial_count 6->7）与正交机制阶梯消融
  [B1_raw -> +U2_l10_wake -> +U3_fullcost_pava_lcb -> +U4_beta_paired(=W0) -> +U5_dual_base(=W1)]。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import gc
from hashlib import sha256
import heapq
import json
import math
import os
from pathlib import Path
import time
from typing import Any, Callable, Mapping, Sequence
import warnings

try:
    import resource as _resource
except ImportError:  # Windows
    _resource = None  # type: ignore[assignment]

import numpy as np
import pandas as pd
import pyarrow as pa
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression

from algobench.ml.baseline_fill_rules import DAY
from research.t0_eval_fixture import dev_catalog, wave_spec_schema
from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
    scan_ast_raw_parquet_violations,
    validate_iso_date,
)
from research.t0_eval_fixture.eval_kernel import (
    BookDepthTable,
    CausalLeakageError,
    DualAnchorReport,
    MIN_ORDER_NOTIONAL_RMB,
    SignalEvent,
    T1StockInventory,
    TARGET_NOTIONAL_RMB,
    TrialLedger,
    assert_causal_invariance,
    assert_individual_vol_scaling,
    assert_symmetric_arm_gating,
    compare_dual_anchor_reports,
    eval_kernel_sha256,
    evaluate_dual_anchor,
    paired_daily_hac,
    restore_stock_net_edge_bp,
    size_compromise_100k_order,
    summarize_daily_series,
)
from research.t0_eval_fixture.execution import FEE_BP, _offset
from research.t0_eval_fixture.factor_factory import FactorScreenLedger
from research.t0_eval_fixture.gates import OOF
from research.t0_eval_fixture.wave_spec_schema import WaveSpec, load_and_validate_wave_spec
from research.t0_track_b.dual_market_eval_v2 import (
    EXPECTED_BOOK_SHA256,
    EXPECTED_V2_DEV_CATALOG_SHA256,
    EXPECTED_V2_KERNEL_SHA256,
    EXPECTED_V2_WAVE_SPEC_SHA256,
    PrecomputedFoldAdmissionIndex,
    _build_grid_valid_day_sections,
    _build_market_section_indices,
    _compute_cum_adj_matrix,
    _evaluate_dual_with_exact_next_snap,
    _evaluate_orthogonal_factor_batch_fast,
    _finalize_admission_from_day_stats,
    _load_daily_ref_and_barra,
    _pa_col,
    compute_fast_clean_residuals,
    compute_fast_stock_ex_ante_vol_bp,
)
from research.t0_track_b.panel_v2_schema import (
    AUCTION_TWO_SEG_COLS,
    BASE_SNAPSHOT_V2_COLS,
    BOARD_CODES_V2,
    CUTOFF_L2_FEATURE_COLS,
    DECISION_CUTOFFS_HHMM_V2,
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
    MINUTE_NS,
    NO_LIMIT_DIST_BP,
    PM_EXIT_SESS_NS,
    SECOND_NS,
    exit_1m_buy_bit,
    exit_1m_sell_bit,
    exit_decision_ns_v2,
    exit_next_buy_bit,
    exit_next_sell_bit,
    read_sealed_parquet_bytes,
)
from research.t0_track_b.xshe_panel_runner import (
    XSHE_L2_S3_PREFIX,
    XSHE_PANEL_S3_PREFIX,
    verify_xshg_sealed_prefix_immutable,
)
from research.t0_wave1_xshg.features_and_models import (
    build_f5_forward_checkpoint_tables,
    compute_decayed_sse340_prior,
    lookup_f5_settlement,
)
from research.t0_wave1_xshg.panel_runner import PROBES, PayloadNativeS3

# =============================================================================
# 一、波次 2 冻结契约与跨机桥接 Schema 常量（100% 咬合 wave2_track_c_bridge_contract.json）
# =============================================================================

BRIDGE_CONTRACT_SCHEMA = "t0fp.wave2.track_c_bridge_contract.v1"
WARMUP_MAX_DATE = "2024-06-28"
LCB_95_Z = 1.6448536269514722  # 单侧 95% 正态分位数 norm.ppf(0.95) ≈ 1.644854
FUTURES_LAG_NS = 5 * SECOND_NS
_PACK_TS_STRIDE = 100_000_000_000_000  # 1e14 > 86,400s * 1e9, 保障 code_id * STRIDE + ts_ns 严格单调无溢出

UNLOCK_PREV_DAY_NS = 0
UNLOCK_092503_NS = 33_903_000_000_000  # 09:25:03
UNLOCK_093100_NS = 34_260_000_000_000  # 09:31:00
UNLOCK_093500_NS = 34_500_000_000_000  # 09:35:00

BRIDGE_DAILY_PRIORS_BY_UNLOCK: tuple[tuple[str, int, tuple[str, ...]], ...] = (
    (
        "le_prev_day_0ns",
        UNLOCK_PREV_DAY_NS,
        (
            "trait20d_szse344_quantile_mean",
            "g2_28col_prev_closeauc_resid_prior",
            "beta_20d_mkt",
        ),
    ),
    (
        "ge_092503_33903000000000ns",
        UNLOCK_092503_NS,
        (
            "g2_28col_auction_imbalance_orth_prior",
            "g2_28col_auction_revision_2seg_prior",
        ),
    ),
    (
        "ge_093100_34260000000000ns",
        UNLOCK_093100_NS,
        (
            "overnight_gap_barra_resid_bp",
        ),
    ),
    (
        "ge_093500_34500000000000ns",
        UNLOCK_093500_NS,
        (
            "g2_28col_tplusone_gainmass_overhang",
            "szse344_dir_taker_sweep_minus_maker_prior",
            "szse344_dir_cancel_phase_impact_prior",
            "surprise_szse344_vs_trait20d",
            "morning_szse344_prior_score_raw",
        ),
    ),
)

BRIDGE_DAILY_PRIOR_ALL_COLS: tuple[str, ...] = tuple(
    col for _, _, cols in BRIDGE_DAILY_PRIORS_BY_UNLOCK for col in cols
)

BRIDGE_DAILY_PRIOR_UNLOCK_MAP: dict[str, int] = {
    col: unlock_ns for _, unlock_ns, cols in BRIDGE_DAILY_PRIORS_BY_UNLOCK for col in cols
}

# beta_20d_mkt 专用于 U4 跨股 Beta 中性配平；其余 10 项日先验 + 消费端衰减先验进入轨道 C 候选特征矩阵
BRIDGE_DAILY_ALPHA_COLS: tuple[str, ...] = (
    "trait20d_szse344_quantile_mean",
    "g2_28col_prev_closeauc_resid_prior",
    "g2_28col_auction_imbalance_orth_prior",
    "g2_28col_auction_revision_2seg_prior",
    "overnight_gap_barra_resid_bp",
    "g2_28col_tplusone_gainmass_overhang",
    "szse344_dir_taker_sweep_minus_maker_prior",
    "szse344_dir_cancel_phase_impact_prior",
    "surprise_szse344_vs_trait20d",
    "morning_szse344_prior_score_raw",
    "morning_szse344_prior_score_decayed",
)

BRIDGE_MINUTE_TIME_COLS: tuple[str, ...] = (
    "date",
    "code",
    "minute_idx",
    "bar_end_ns",
    "fut_avail_ns",
)

BRIDGE_MINUTE_STOCK_COLS: tuple[str, ...] = (
    "post_open_path_barra_resid_bp",
    "gap_vs_intraday_reversal_rank_interaction",
    "sector_top10pct_leader_ex_ante_lead_3m_loo_bp",
    "sector_limit_up_contagion_loo_ratio",
    "intraday_vwap_cum_dev_vol_units",
    "amihud_illiquidity_shock_20d_signed",
    "hazard_limit_chase_velocity_5m",
)

BRIDGE_MINUTE_FUTURES_COLS: tuple[str, ...] = (
    "fut_ic_im_beta_matched_lead_3m_plus5s_bp",
)

TRACK_B_DERIVED_WAVE2_COLS: tuple[str, ...] = (
    "min_tick_spread_burden_ratio",
    "late_pm_1435_1450_book_liquidity_imbalance",
    "signed_dist_to_adverse_limit_vol_units",
    "hazard_l10_adverse_queue_depletion_asym",
)

TRACK_B_CANDIDATE_COLS: tuple[str, ...] = (
    *AUCTION_TWO_SEG_COLS,
    *ETF_159_LEAD_COLS,
    *CUTOFF_L2_FEATURE_COLS,
    *TRACK_B_DERIVED_WAVE2_COLS,
)

TRACK_C_BRIDGE_CANDIDATE_COLS: tuple[str, ...] = (
    *BRIDGE_DAILY_ALPHA_COLS,
    *BRIDGE_MINUTE_STOCK_COLS,
    *BRIDGE_MINUTE_FUTURES_COLS,
)

WAVE2_ALL_CANDIDATE_COLS: tuple[str, ...] = (
    *TRACK_B_CANDIDATE_COLS,
    *TRACK_C_BRIDGE_CANDIDATE_COLS,
)

# 与 wave2_dual_base_synthesis_v1_spec.json arm_gating_contract 逐键完全一致
WAVE2_SYMMETRIC_GATING: dict[str, Any] = {
    "require_positive_edge": True,
    "min_net_edge_bp": 0.0,
    "vol_scaling": "individual_stock_ex_ante_vol_20d_with_tick_floor",
    "hazard_penalty_enabled": True,
    "round_trip_cost_model": "entry_l10_book_sweep_plus_ex_ante_exit_slot_half_spread_tick_floor_plus_fee_plus_hazard",
    "pava_uncertainty_gate": "block_newey_west_hac_lcb95_gt_0",
    "beta_neutral_execution": "same_cutoff_20d_beta_matched_long_short_pair_sum_lcb_gt_0",
}

# U2 唤醒对侧十档深度物理下界与事前流动性下界（对侧十档 >=20万名义深度且事前 20 日中位 3m 成交额 >= 2x 目标委托量）
U2_MIN_OPP_L10_SLOPE = 0.015
U2_MAX_ABS_L10_IMB = 0.95
U2_MIN_PRIOR_LIQ_RMB = 2.0 * TARGET_NOTIONAL_RMB
U4_DEFAULT_BETA_IMBALANCE_TOL_RATIO = 0.20
WENJIE_HDD_STORE_MOUNT = "/home/wenjie/hdd-store/"


def extract_wenjie_hdd_store_s3_prefix(bridge_root: str | Path) -> str | None:
    """若 bridge_root 位于 wenjie 的 /home/wenjie/hdd-store/<s3_prefix>，返回规范化 S3 前缀，否则返回 None。"""
    raw = str(bridge_root).replace("\\", "/")
    if raw.startswith(WENJIE_HDD_STORE_MOUNT):
        prefix = raw[len(WENJIE_HDD_STORE_MOUNT):].strip("/")
        if prefix:
            return prefix
    return None


def _can_use_wenjie_native_s3() -> bool:
    if os.name != "posix":
        return False
    cfg = Path.home() / ".mc" / "config.json"
    if not cfg.is_file():
        return False
    try:
        aliases = json.loads(cfg.read_bytes()).get("aliases", {})
        return "quota" in aliases
    except Exception:
        return False


def _encode_json(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def _peak_rss_gib() -> float:
    if _resource is None or os.name != "posix":
        return 0.0
    return float(_resource.getrusage(_resource.RUSAGE_SELF).ru_maxrss) / (1024.0 * 1024.0)


def _norm_code6(raw: Any) -> str:
    s = str(raw).strip()
    if "." in s:
        s = s.split(".", 1)[0]
    return s[:6]


def _norm_date10(raw: Any) -> str:
    return str(raw).strip()[:10]


# =============================================================================
# 二、冻结文件 SHA-256、AST 零裸读、规格卡与桥接契约静态校验
# =============================================================================

def validate_bridge_contract(contract_path: str | Path) -> dict[str, Any]:
    """严格逐字段核验 wave2_track_c_bridge_contract.json 与本消费者引擎 100% 咬合。"""
    p = Path(contract_path)
    doc = json.loads(p.read_text(encoding="utf-8"))

    if doc.get("schema") != BRIDGE_CONTRACT_SCHEMA:
        raise ValueError(f"桥接契约 schema 不符: {doc.get('schema')!r} != {BRIDGE_CONTRACT_SCHEMA!r}")
    if doc.get("max_date") != DEV_MAX_DATE:
        raise ValueError(f"桥接契约 max_date={doc.get('max_date')!r} != {DEV_MAX_DATE!r}")
    if int(doc.get("expected_days", -1)) != 425:
        raise ValueError(f"桥接契约 expected_days={doc.get('expected_days')!r} != 425")
    if doc.get("market") != "XSHE" or set(doc.get("boards", ())) != {"00", "300"}:
        raise ValueError("桥接契约 market/boards 必须为 XSHE / ['00', '300']")
    if doc.get("frozen_eval_kernel_sha256") != EXPECTED_V2_KERNEL_SHA256:
        raise ValueError("桥接契约 frozen_eval_kernel_sha256 与冻结内核不一致")
    if doc.get("frozen_dev_catalog_sha256") != EXPECTED_V2_DEV_CATALOG_SHA256:
        raise ValueError("桥接契约 frozen_dev_catalog_sha256 与冻结二极管不一致")

    dp = doc.get("daily_priors_table")
    if not isinstance(dp, dict):
        raise ValueError("桥接契约缺少 daily_priors_table")
    if dp.get("relative_path") != "daily_priors.parquet" or dp.get("primary_key") != ["date", "code"]:
        raise ValueError("daily_priors_table 路径或主键不匹配")
    by_unlock = dp.get("columns_by_unlock_clock_ns")
    if not isinstance(by_unlock, dict):
        raise ValueError("daily_priors_table 缺少 columns_by_unlock_clock_ns")
    expected_unlock_keys = [k for k, _, _ in BRIDGE_DAILY_PRIORS_BY_UNLOCK]
    if list(by_unlock.keys()) != expected_unlock_keys:
        raise ValueError(f"daily_priors 解锁组键不匹配: {list(by_unlock.keys())} != {expected_unlock_keys}")
    for g_key, _, exp_cols in BRIDGE_DAILY_PRIORS_BY_UNLOCK:
        actual_cols = tuple(by_unlock[g_key])
        if actual_cols != exp_cols:
            raise ValueError(f"daily_priors 解锁组 {g_key} 列不匹配: {actual_cols} != {exp_cols}")

    mf = doc.get("minute_features_table")
    if not isinstance(mf, dict):
        raise ValueError("桥接契约缺少 minute_features_table")
    if mf.get("relative_dir") != "minute_features" or mf.get("primary_key") != ["code", "minute_idx"]:
        raise ValueError("minute_features_table 目录或主键不匹配")
    time_cols = mf.get("time_columns")
    if not isinstance(time_cols, dict) or tuple(time_cols.keys()) != BRIDGE_MINUTE_TIME_COLS:
        raise ValueError(f"minute_features time_columns 不匹配: {list(time_cols or {})}")
    if tuple(mf.get("stock_bar_columns_float32", ())) != BRIDGE_MINUTE_STOCK_COLS:
        raise ValueError("minute_features stock_bar_columns_float32 与契约不匹配")
    if tuple(mf.get("futures_lagged_columns_float32", ())) != BRIDGE_MINUTE_FUTURES_COLS:
        raise ValueError("minute_features futures_lagged_columns_float32 与契约不匹配")

    fixes = mf.get("audit_fixes_enforced", {})
    for req_fix in ("fix_c1_singleton_leader", "fix_c2_stable_tiebreak_and_lunch_isolation", "fix_b_disallowed_feature_isolation"):
        if not isinstance(fixes.get(req_fix), str) or len(fixes[req_fix].strip()) < 10:
            raise ValueError(f"桥接契约缺少审计修补声明 {req_fix}")

    return {
        "schema": BRIDGE_CONTRACT_SCHEMA,
        "contract_sha256": file_sha256(p),
        "max_date": DEV_MAX_DATE,
        "expected_days": 425,
        "daily_prior_column_count": len(BRIDGE_DAILY_PRIOR_ALL_COLS),
        "minute_stock_column_count": len(BRIDGE_MINUTE_STOCK_COLS),
        "minute_futures_column_count": len(BRIDGE_MINUTE_FUTURES_COLS),
        "unlock_clocks_hhmmss": ["00:00:00", "09:25:03", "09:31:00", "09:35:00"],
        "verified": True,
    }


def verify_wave2_frozen_contracts(
    spec_path: str | Path,
    bridge_contract_path: str | Path,
    book_json_path: str | Path,
    *,
    extra_ast_scan_paths: Sequence[str | Path] = (),
) -> tuple[WaveSpec, BookDepthTable, dict[str, Any]]:
    """硬核验冻结 3 文件 + book.json SHA-256、全包 AST 零裸读 Parquet、波次 2 规格卡与跨机桥接契约。"""
    k_sha = eval_kernel_sha256()
    if k_sha != EXPECTED_V2_KERNEL_SHA256:
        raise RuntimeError(f"eval_kernel.py SHA-256 漂移: {k_sha} != {EXPECTED_V2_KERNEL_SHA256}")
    c_sha = file_sha256(Path(dev_catalog.__file__).resolve())
    if c_sha != EXPECTED_V2_DEV_CATALOG_SHA256:
        raise RuntimeError(f"dev_catalog.py SHA-256 漂移: {c_sha} != {EXPECTED_V2_DEV_CATALOG_SHA256}")
    w_sha = file_sha256(Path(wave_spec_schema.__file__).resolve())
    if w_sha != EXPECTED_V2_WAVE_SPEC_SHA256:
        raise RuntimeError(f"wave_spec_schema.py SHA-256 漂移: {w_sha} != {EXPECTED_V2_WAVE_SPEC_SHA256}")

    wave2_dir = Path(__file__).resolve().parent
    fixture_dir = Path(dev_catalog.__file__).resolve().parent
    track_b_dir = wave2_dir.parent / "t0_track_b"
    violations: list[dict[str, Any]] = []
    for scan_root in (fixture_dir, track_b_dir, wave2_dir, *(Path(x) for x in extra_ast_scan_paths)):
        p_scan = Path(scan_root).resolve()
        if p_scan.is_file():
            from research.t0_eval_fixture.dev_catalog import scan_source_for_raw_parquet_violations
            violations.extend(
                scan_source_for_raw_parquet_violations(p_scan.read_text(encoding="utf-8"), rel_path=p_scan.name)
            )
        elif p_scan.is_dir():
            violations.extend(scan_ast_raw_parquet_violations(p_scan))
    if violations:
        raise RuntimeError(f"检测到绕过 DevSealedCatalog 的裸 Parquet 调用: {violations}")

    spec_p = Path(spec_path)
    raw_spec = json.loads(spec_p.read_text(encoding="utf-8"))
    spec = load_and_validate_wave_spec(spec_p, min_expected_trials=5)
    if spec.market != "XSHE" or set(spec.boards) != {"00", "300"} or spec.max_date != DEV_MAX_DATE:
        raise ValueError("波次 2 规格卡核心市场/板块/上界校验失败")
    if raw_spec.get("eval_kernel_sha256") != EXPECTED_V2_KERNEL_SHA256:
        raise ValueError("波次 2 规格卡 eval_kernel_sha256 与冻结内核不一致")
    if raw_spec.get("primary_anchor") != "causal_next_snap_taker":
        raise ValueError("波次 2 规格卡 primary_anchor 必须为 causal_next_snap_taker")
    if raw_spec.get("primary_horizon") != "5m":
        raise ValueError("波次 2 规格卡 primary_horizon 必须为 5m")
    if tuple(raw_spec.get("horizons_evaluated", ())) != HORIZON_NAMES_V2:
        raise ValueError(f"波次 2 规格卡 horizons_evaluated 必须覆盖 {HORIZON_NAMES_V2}")
    if spec.arm_gating_contract is None:
        raise ValueError("波次 2 规格卡缺少 arm_gating_contract")
    assert_symmetric_arm_gating(
        spec.arm_gating_contract["baseline_gating"],
        spec.arm_gating_contract["candidate_gating"],
        varied_dimension=str(spec.arm_gating_contract.get("varied_dimension", "features")),
    )
    assert_symmetric_arm_gating(
        WAVE2_SYMMETRIC_GATING,
        spec.arm_gating_contract["baseline_gating"],
        varied_dimension="features",
    )

    bridge_audit = validate_bridge_contract(bridge_contract_path)

    book_p = Path(book_json_path)
    book_sha = file_sha256(book_p)
    if book_sha != EXPECTED_BOOK_SHA256:
        raise RuntimeError(f"book.json SHA-256 漂移: {book_sha} != {EXPECTED_BOOK_SHA256}")
    book_doc = json.loads(book_p.read_text(encoding="utf-8"))
    book_depth = BookDepthTable.from_stage0_book_json(book_doc)

    summary = {
        "eval_kernel_sha256": k_sha,
        "dev_catalog_sha256": c_sha,
        "wave_spec_schema_sha256": w_sha,
        "book_json_sha256": book_sha,
        "wave_spec_sha256": file_sha256(spec_p),
        "wave_id": spec.wave_id,
        "hypothesis_family": spec.hypothesis_family,
        "spec_inherited_trial_count": spec.inherited_trial_count,
        "bridge_contract": bridge_audit,
        "ast_raw_parquet_violations": 0,
        "symmetric_gating_verified": True,
    }
    assert_zero_security_codes(summary)
    return spec, book_depth, summary


# =============================================================================
# 三、U5 轨道 C 跨机桥接读取器与纳秒级精确因果对齐
# =============================================================================

@dataclass(frozen=True)
class DailyPriorsIndex:
    """日度先验表按交易日切分的紧凑内存索引（仅含 <= DEV_MAX_DATE 数据）。"""

    by_day: dict[str, tuple[dict[str, int], np.ndarray]]
    total_rows: int
    unique_days: int


class TrackCBridgeReader:
    """经 DevSealedCatalog 物理二极管读取轨道 C 跨机清洁桥接包（零裸读 Parquet、零 SQL）。

    当 bridge_root 指向 wenjie 的 /home/wenjie/hdd-store/<s3_prefix> 且运行于 wenjie（或显式注入 s3_store）时，
    优先经 PayloadNativeS3('wenjie').get('<s3_prefix>/...') + DevSealedCatalog.read_parquet_bytes 环回直读，
    规避 s3fs FUSE 遍历与多线程随机 pread；本地文件系统路径沿用 catalog.read_parquet。
    """

    def __init__(
        self,
        bridge_root: str | Path,
        *,
        catalog: DevSealedCatalog | None = None,
        s3_store: Any | None = None,
        s3_prefix: str | None = None,
    ) -> None:
        self.root = Path(bridge_root)
        self.catalog = catalog if catalog is not None else DevSealedCatalog(max_date=DEV_MAX_DATE)
        detected_prefix = s3_prefix.strip("/") if s3_prefix else extract_wenjie_hdd_store_s3_prefix(bridge_root)
        self.s3_prefix: str | None = detected_prefix
        self.s3_store: Any | None = s3_store
        if self.s3_store is None and self.s3_prefix is not None and _can_use_wenjie_native_s3():
            self.s3_store = PayloadNativeS3("wenjie")

    @property
    def uses_native_s3(self) -> bool:
        return self.s3_store is not None and bool(self.s3_prefix)

    def list_minute_feature_days(self, calendar_days: Sequence[str] | None = None) -> list[str]:
        """列出可用且 <= catalog.max_date 的桥接分钟特征日期（wenjie 原生 S3 走 list_level，零 FUSE glob）。"""
        wanted_set = None if calendar_days is None else {validate_iso_date(str(d)) for d in calendar_days}
        if self.uses_native_s3:
            prefix = f"{self.s3_prefix}/minute_features/"
            keys, _, complete = self.s3_store.list_level(prefix, limit=1000)
            if not complete:
                raise RuntimeError(f"wenjie NativeS3 list_level 未覆盖全部对象: {prefix}")
            found: list[str] = []
            for key in keys:
                if not str(key).endswith(".parquet"):
                    continue
                stem = str(key).rsplit("/", 1)[-1][:-len(".parquet")]
                d_checked = validate_iso_date(stem)
                if d_checked > self.catalog.max_date:
                    raise CausalLeakageError(f"桥接分钟特征目录含越界日期分片: {d_checked} > {self.catalog.max_date}")
                if wanted_set is None or d_checked in wanted_set:
                    found.append(d_checked)
            return sorted(found)

        mf_dir = self.root / "minute_features"
        if not mf_dir.is_dir():
            return []
        found = []
        for p in sorted(mf_dir.glob("*.parquet")):
            d_checked = validate_iso_date(p.stem)
            if d_checked > self.catalog.max_date:
                raise CausalLeakageError(f"桥接分钟特征目录含越界日期分片: {d_checked} > {self.catalog.max_date}")
            if wanted_set is None or d_checked in wanted_set:
                found.append(d_checked)
        return sorted(found)

    def load_daily_priors(
        self,
        wanted_days: Sequence[str] | None = None,
        *,
        daily_priors_catalog: DevSealedCatalog | None = None,
    ) -> DailyPriorsIndex:
        req_cols = ["date", "code", *BRIDGE_DAILY_PRIOR_ALL_COLS]
        dp_cat = daily_priors_catalog if daily_priors_catalog is not None else self.catalog
        if self.uses_native_s3:
            s3_key = f"{self.s3_prefix}/daily_priors.parquet"
            raw_bytes = self.s3_store.get(s3_key)
            if raw_bytes is None:
                raise FileNotFoundError(f"wenjie NativeS3 缺少桥接日先验对象: {s3_key}")
            tbl = dp_cat.read_parquet_bytes(
                raw_bytes,
                columns=req_cols,
                has_verified_partition_bound=False,
                source_label=f"s3://wenjie/{s3_key}",
                date_col="date",
            )
        else:
            dp_path = self.root / "daily_priors.parquet"
            tbl = dp_cat.read_parquet(dp_path, columns=req_cols, date_col="date")

        n = len(tbl)
        dates_raw = tbl.column("date").to_numpy(zero_copy_only=False)
        codes_raw = tbl.column("code").to_numpy(zero_copy_only=False)
        val_mat = np.column_stack([_pa_col(tbl, c, np.float32) for c in BRIDGE_DAILY_PRIOR_ALL_COLS]) if n > 0 else np.zeros((0, len(BRIDGE_DAILY_PRIOR_ALL_COLS)), dtype=np.float32)

        wanted_set = None if wanted_days is None else {validate_iso_date(str(d)) for d in wanted_days}
        by_day_rows: dict[str, list[int]] = {}
        norm_codes = [_norm_code6(c) for c in codes_raw.tolist()]
        norm_dates = [_norm_date10(d) for d in dates_raw.tolist()]

        for i, ds in enumerate(norm_dates):
            if ds > dp_cat.max_date:
                raise CausalLeakageError(f"daily_priors 含越界日期 {ds} > {dp_cat.max_date}")
            if wanted_set is not None and ds not in wanted_set:
                continue
            if ds > self.catalog.max_date:
                raise CausalLeakageError(f"daily_priors 含越界日期 {ds} > {self.catalog.max_date}")
            by_day_rows.setdefault(ds, []).append(i)

        by_day: dict[str, tuple[dict[str, int], np.ndarray]] = {}
        kept = 0
        for ds, row_ids in by_day_rows.items():
            c_map: dict[str, int] = {}
            sub_mat = val_mat[row_ids].copy()
            for local_i, global_i in enumerate(row_ids):
                cs = norm_codes[global_i]
                if cs in c_map:
                    raise ValueError(f"daily_priors 主键重复: ({ds}, {cs})")
                c_map[cs] = local_i
            by_day[ds] = (c_map, sub_mat)
            kept += len(row_ids)
        return DailyPriorsIndex(by_day=by_day, total_rows=kept, unique_days=len(by_day))

    def load_minute_features_day(self, day: str) -> pa.Table:
        d_checked = validate_iso_date(day)
        if d_checked > self.catalog.max_date:
            raise CausalLeakageError(f"拒绝读取盲测期桥接分钟特征: {d_checked}")
        req_cols = [*BRIDGE_MINUTE_TIME_COLS, *BRIDGE_MINUTE_STOCK_COLS, *BRIDGE_MINUTE_FUTURES_COLS]
        if self.uses_native_s3:
            s3_key = f"{self.s3_prefix}/minute_features/{d_checked}.parquet"
            raw_bytes = self.s3_store.get(s3_key)
            if raw_bytes is None:
                raise FileNotFoundError(f"wenjie NativeS3 缺少桥接分钟特征分片: {s3_key}")
            tbl = self.catalog.read_parquet_bytes(
                raw_bytes,
                columns=req_cols,
                partition_date=d_checked,
                has_verified_partition_bound=True,
                source_label=f"s3://wenjie/{s3_key}",
                date_col="date",
            )
        else:
            mf_path = self.root / "minute_features" / f"{d_checked}.parquet"
            tbl = self.catalog.read_parquet(mf_path, columns=req_cols, partition_date=d_checked, date_col="date")
        validate_bridge_minute_table(tbl, expected_day=d_checked)
        return tbl


def validate_bridge_minute_table(tbl: pa.Table, *, expected_day: str) -> None:
    """核验单日 minute_features Parquet 的时间戳单调、期指 +5s 延迟与主键唯一性。"""
    if len(tbl) == 0:
        return
    bar_end = _pa_col(tbl, "bar_end_ns", np.int64)
    fut_avail = _pa_col(tbl, "fut_avail_ns", np.int64)
    m_idx = _pa_col(tbl, "minute_idx", np.uint8)
    if np.any((bar_end < 0) | (bar_end >= DAY)):
        raise CausalLeakageError(f"{expected_day} minute_features bar_end_ns 超出日内纳秒区间")
    if np.any((fut_avail < 0) | (fut_avail >= DAY)):
        raise CausalLeakageError(f"{expected_day} minute_features fut_avail_ns 超出日内纳秒区间")
    if np.any(fut_avail < bar_end + FUTURES_LAG_NS):
        raise CausalLeakageError(
            f"{expected_day} minute_features 检测到 fut_avail_ns < bar_end_ns + 5s，违反期指 +5s 延迟契约"
        )
    if np.any(m_idx > 239):
        raise ValueError(f"{expected_day} minute_features minute_idx 超出 [0, 239]")

    # 校验 (code, minute_idx) 主键唯一
    codes_raw = tbl.column("code").to_numpy(zero_copy_only=False)
    _, inv = np.unique(codes_raw, return_inverse=True)
    pk = inv.astype(np.int64) * 256 + m_idx.astype(np.int64)
    if len(np.unique(pk)) != len(pk):
        raise ValueError(f"{expected_day} minute_features 存在重复主键 (code, minute_idx)")


def align_bridge_day_causal(
    *,
    day: str,
    unique_codes: Sequence[str],
    row_code_inv: np.ndarray,
    decision_at_ns: np.ndarray,
    avail_ns: np.ndarray,
    daily_priors_day: tuple[dict[str, int], np.ndarray] | None,
    minute_table: pa.Table | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]:
    """将单日轨道 C 桥接特征（daily_priors + minute_features）按纳秒时戳精确因果对齐至轨道 B 行。

    硬约束：
    1. daily_priors 每列仅当 unlock_clock_ns <= decision_at_ns 时解锁，否则硬置 NaN
       （morning_szse344_prior_score_decayed 置 0.0）且绝不推进 avail_ns；
    2. minute_features 个股分钟列仅取同股最新 bar_end_ns <= decision_at_ns 行；
    3. minute_features 期指领滞列仅取同股最新 fut_avail_ns (= bar_end_ns + 5s) <= decision_at_ns 行；
    4. 更新后硬断言 max_feature_available_at_ns <= decision_at_ns。
    """
    n_rows = len(decision_at_ns)
    n_bridge = len(TRACK_C_BRIDGE_CANDIDATE_COLS)
    out_bridge = np.full((n_rows, n_bridge), np.nan, dtype=np.float32)
    out_beta = np.ones(n_rows, dtype=np.float64)
    out_avail = np.asarray(avail_ns, dtype=np.int64).copy()
    dec = np.asarray(decision_at_ns, dtype=np.int64)

    decayed_col_pos = TRACK_C_BRIDGE_CANDIDATE_COLS.index("morning_szse344_prior_score_decayed")
    out_bridge[:, decayed_col_pos] = 0.0
    if n_rows == 0:
        return out_bridge, out_beta, out_avail, {"matched_daily_rows": 0, "matched_stock_bar_rows": 0, "matched_fut_bar_rows": 0}

    if np.any((dec < 0) | (dec >= _PACK_TS_STRIDE)):
        raise CausalLeakageError(f"{day} decision_at_ns 超出合法日内纳秒区间")

    u_codes = [_norm_code6(c) for c in unique_codes]
    n_u = len(u_codes)
    u_code_to_local = {c: i for i, c in enumerate(u_codes)}

    # 1. 对齐 daily_priors（严格按 unlock_clock_ns 硬掩码）
    matched_daily_rows = 0
    if daily_priors_day is not None:
        dp_code_map, dp_mat = daily_priors_day
        u_dp_idx = np.array([dp_code_map.get(c, -1) for c in u_codes], dtype=np.int32)
        row_dp_idx = u_dp_idx[row_code_inv]
        has_dp = row_dp_idx >= 0
        matched_daily_rows = int(has_dp.sum())
        if matched_daily_rows > 0:
            beta_src_col = BRIDGE_DAILY_PRIOR_ALL_COLS.index("beta_20d_mkt")
            raw_beta = np.full(n_rows, np.nan, dtype=np.float64)
            raw_beta[has_dp] = dp_mat[row_dp_idx[has_dp], beta_src_col].astype(np.float64)
            # beta_20d_mkt 解锁于 0ns（T-1 收盘已知），有限且为正时直接使用，缺失回退 1.0
            valid_beta = has_dp & np.isfinite(raw_beta) & (raw_beta > 0.05) & (raw_beta < 10.0)
            out_beta[valid_beta] = raw_beta[valid_beta]

            raw_344_col_src = BRIDGE_DAILY_PRIOR_ALL_COLS.index("morning_szse344_prior_score_raw")
            for _, unlock_ns, group_cols in BRIDGE_DAILY_PRIORS_BY_UNLOCK:
                unlocked = has_dp & (dec >= int(unlock_ns))
                if not np.any(unlocked):
                    continue
                any_fin_in_group = np.zeros(n_rows, dtype=bool)
                for col_name in group_cols:
                    src_j = BRIDGE_DAILY_PRIOR_ALL_COLS.index(col_name)
                    if col_name == "beta_20d_mkt":
                        vals_u = dp_mat[row_dp_idx[unlocked], src_j]
                        any_fin_in_group[unlocked] |= np.isfinite(vals_u)
                        continue
                    dst_j = TRACK_C_BRIDGE_CANDIDATE_COLS.index(col_name)
                    vals_u = dp_mat[row_dp_idx[unlocked], src_j]
                    out_bridge[unlocked, dst_j] = vals_u
                    any_fin_in_group[unlocked] |= np.isfinite(vals_u)
                # 仅已解锁且含有限观测的列将 unlock_ns 纳入 max_feature_available_at_ns（必 <= decision_at_ns）
                if int(unlock_ns) > 0 and np.any(any_fin_in_group):
                    out_avail[any_fin_in_group] = np.maximum(out_avail[any_fin_in_group], int(unlock_ns))

            # 计算 09:35:00 解锁的指数衰减先验分（<09:35:00 严格为 0.0）
            raw_344_all = np.zeros(n_rows, dtype=np.float64)
            unlocked_0935 = has_dp & (dec >= UNLOCK_093500_NS)
            if np.any(unlocked_0935):
                raw_344_all[unlocked_0935] = np.nan_to_num(
                    dp_mat[row_dp_idx[unlocked_0935], raw_344_col_src].astype(np.float64), nan=0.0
                )
            out_bridge[:, decayed_col_pos] = compute_decayed_sse340_prior(
                dec, raw_344_all, available_at_ns=UNLOCK_093500_NS, halflife_min=45.0
            ).astype(np.float32)

    # 2. 向量化纳秒精确对齐 minute_features（个股 bar_end_ns <= decision_at_ns，期指 fut_avail_ns <= decision_at_ns）
    matched_stock_rows = 0
    matched_fut_rows = 0
    if minute_table is not None and len(minute_table) > 0:
        mf_codes_raw = minute_table.column("code").to_numpy(zero_copy_only=False)
        u_mf, inv_mf = np.unique(mf_codes_raw, return_inverse=True)
        u_mf_local = np.array([u_code_to_local.get(_norm_code6(c), -1) for c in u_mf.tolist()], dtype=np.int32)
        mf_local_cid = u_mf_local[inv_mf]
        keep_mf = mf_local_cid >= 0
        if np.any(keep_mf):
            mf_cid = mf_local_cid[keep_mf].astype(np.int64)
            mf_bar_end = _pa_col(minute_table, "bar_end_ns", np.int64)[keep_mf]
            mf_fut_avail = _pa_col(minute_table, "fut_avail_ns", np.int64)[keep_mf]
            if np.any(mf_fut_avail < mf_bar_end + FUTURES_LAG_NS):
                raise CausalLeakageError(f"{day} 桥接分钟特征 fut_avail_ns < bar_end_ns + 5s")

            mf_stock_mat = np.column_stack([_pa_col(minute_table, c, np.float32)[keep_mf] for c in BRIDGE_MINUTE_STOCK_COLS])
            mf_fut_mat = np.column_stack([_pa_col(minute_table, c, np.float32)[keep_mf] for c in BRIDGE_MINUTE_FUTURES_COLS])

            qry_cid = row_code_inv.astype(np.int64)
            qry_key = qry_cid * _PACK_TS_STRIDE + dec

            # 2a. 个股分钟列：bar_end_ns <= decision_at_ns
            src_key_s = mf_cid * _PACK_TS_STRIDE + mf_bar_end
            ord_s = np.argsort(src_key_s, kind="mergesort")
            sk_s = src_key_s[ord_s]
            cid_s = mf_cid[ord_s]
            ts_s = mf_bar_end[ord_s]
            mat_s = mf_stock_mat[ord_s]

            pos_s = np.searchsorted(sk_s, qry_key, side="right") - 1
            valid_s = (pos_s >= 0) & (cid_s[np.maximum(pos_s, 0)] == qry_cid)
            matched_stock_rows = int(valid_s.sum())
            if matched_stock_rows > 0:
                vp_s = pos_s[valid_s]
                stock_dst_start = len(BRIDGE_DAILY_ALPHA_COLS)
                stock_dst_end = stock_dst_start + len(BRIDGE_MINUTE_STOCK_COLS)
                matched_vals_s = mat_s[vp_s]
                out_bridge[valid_s, stock_dst_start:stock_dst_end] = matched_vals_s
                fin_any_s = np.any(np.isfinite(matched_vals_s), axis=1)
                if np.any(fin_any_s):
                    idx_upd_s = np.flatnonzero(valid_s)[fin_any_s]
                    out_avail[idx_upd_s] = np.maximum(out_avail[idx_upd_s], ts_s[vp_s[fin_any_s]])

            # 2b. 期指延迟列：fut_avail_ns (= bar_end_ns + 5s) <= decision_at_ns
            src_key_f = mf_cid * _PACK_TS_STRIDE + mf_fut_avail
            ord_f = np.argsort(src_key_f, kind="mergesort")
            sk_f = src_key_f[ord_f]
            cid_f = mf_cid[ord_f]
            ts_f = mf_fut_avail[ord_f]
            mat_f = mf_fut_mat[ord_f]

            pos_f = np.searchsorted(sk_f, qry_key, side="right") - 1
            valid_f = (pos_f >= 0) & (cid_f[np.maximum(pos_f, 0)] == qry_cid)
            matched_fut_rows = int(valid_f.sum())
            if matched_fut_rows > 0:
                vp_f = pos_f[valid_f]
                fut_dst_start = len(BRIDGE_DAILY_ALPHA_COLS) + len(BRIDGE_MINUTE_STOCK_COLS)
                matched_vals_f = mat_f[vp_f]
                out_bridge[valid_f, fut_dst_start:] = matched_vals_f
                fin_any_f = np.any(np.isfinite(matched_vals_f), axis=1)
                if np.any(fin_any_f):
                    idx_upd_f = np.flatnonzero(valid_f)[fin_any_f]
                    out_avail[idx_upd_f] = np.maximum(out_avail[idx_upd_f], ts_f[vp_f[fin_any_f]])

    # 硬断言：所有融合特征可用时戳严格 <= decision_at_ns
    bad = np.flatnonzero(out_avail > dec)
    if len(bad):
        i = int(bad[0])
        raise CausalLeakageError(
            f"{day} 桥接对齐违约: max_feature_available_at_ns={int(out_avail[i])} > decision_at_ns={int(dec[i])}"
        )

    diag = {
        "matched_daily_rows": matched_daily_rows,
        "matched_stock_bar_rows": matched_stock_rows,
        "matched_fut_bar_rows": matched_fut_rows,
    }
    return out_bridge, out_beta, out_avail, diag


# =============================================================================
# 四、U2 盘口确认唤醒过滤、U3 双端闭环成本与 PAVA 台阶块 HAC 95% LCB
# =============================================================================

def compute_u2_wakeup_side_mask(
    *,
    is_grid: np.ndarray,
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
    min_prior_liq_rmb: float = U2_MIN_PRIOR_LIQ_RMB,
    min_opp_l10_slope: float = U2_MIN_OPP_L10_SLOPE,
    max_abs_l10_imb: float = U2_MAX_ABS_L10_IMB,
) -> tuple[np.ndarray, np.ndarray, dict[str, int]]:
    """U2 严格 <= decision_at_ns 因果盘口确认唤醒双门禁（零 SQL、零 t0+3s 未来窥视）：
    - 固定网格行 (trigger_kind == 0)：遵循常规 base_valid_mask & spread_bp <= max_spread_cap；
    - 唤醒行 (trigger_kind != 0)：须同时满足
      (1) 事前流动性门槛 prior_liq >= 2.0 * TARGET_NOTIONAL_RMB (200,000 RMB)，阻断高价薄盘口误放；
      (2) 实时未封板/未枯竭且对侧十档深度与事前十档扫单附加冲击有界（等价对侧十档深度 >= 2x 委托量可成交）；
      (3) 实时 snap_l10_imb 与 snap_flow_signed_15s 均与交易方向严格同号。
    注：t0+3s 实收帧的真实锁死拦截与十档扫单冲击由冻结 eval_kernel.py causal_next_snap_taker 在撮合阶段执行。
    """
    elig_common = base_valid_mask & np.isfinite(spread_bp) & (spread_bp <= max_spread_cap)
    is_g = np.asarray(is_grid, dtype=bool)
    is_w = ~is_g

    if prior_liq_rmb is not None:
        pliq = np.asarray(prior_liq_rmb, dtype=np.float64)
        wake_liq_ok = np.isfinite(pliq) & (pliq >= float(min_prior_liq_rmb))
    else:
        wake_liq_ok = np.ones(len(is_g), dtype=bool)

    fin_dir = np.isfinite(snap_l10_imb) & np.isfinite(snap_flow_signed_15s)
    sweep_bound = 0.5 * max_spread_cap

    # 买侧唤醒：买向失衡 >0 & 15s 净流 >0 & 事前流动性达标 & 卖侧十档未枯竭
    wake_buy_depth_ok = (
        wake_liq_ok
        & np.isfinite(snap_book_slope_sell)
        & (snap_book_slope_sell >= min_opp_l10_slope)
        & np.isfinite(dist_to_limit_up_bp)
        & (dist_to_limit_up_bp > 0.0)
        & np.isfinite(ex_ante_entry_sweep_buy_bp)
        & (ex_ante_entry_sweep_buy_bp <= sweep_bound)
    )
    wake_buy_dir_ok = fin_dir & (snap_l10_imb > 0.0) & (snap_l10_imb < max_abs_l10_imb) & (snap_flow_signed_15s > 0.0)
    wake_buy_ok = is_w & elig_common & wake_buy_depth_ok & wake_buy_dir_ok

    # 卖侧唤醒：卖向失衡 <0 & 15s 净流 <0 & 事前流动性达标 & 买侧十档未枯竭
    wake_sell_depth_ok = (
        wake_liq_ok
        & np.isfinite(snap_book_slope_buy)
        & (snap_book_slope_buy >= min_opp_l10_slope)
        & np.isfinite(dist_to_limit_down_bp)
        & (dist_to_limit_down_bp > 0.0)
        & np.isfinite(ex_ante_entry_sweep_sell_bp)
        & (ex_ante_entry_sweep_sell_bp <= sweep_bound)
    )
    wake_sell_dir_ok = fin_dir & (snap_l10_imb < 0.0) & (snap_l10_imb > -max_abs_l10_imb) & (snap_flow_signed_15s < 0.0)
    wake_sell_ok = is_w & elig_common & wake_sell_depth_ok & wake_sell_dir_ok

    allow_buy = (is_g & elig_common) | wake_buy_ok
    allow_sell = (is_g & elig_common) | wake_sell_ok

    stats = {
        "total_wakeup_eligible_rows": int(np.sum(is_w & elig_common)),
        "u2_confirmed_wakeup_buy_rows": int(np.sum(wake_buy_ok)),
        "u2_confirmed_wakeup_sell_rows": int(np.sum(wake_sell_ok)),
        "u2_confirmed_wakeup_any_rows": int(np.sum(wake_buy_ok | wake_sell_ok)),
        "u2_rejected_wakeup_rows": int(np.sum((is_w & elig_common) & ~(wake_buy_ok | wake_sell_ok))),
        "u2_rejected_thin_prior_liq_rows": int(np.sum(is_w & elig_common & (~wake_liq_ok))),
    }
    return allow_buy, allow_sell, stats


def compute_ex_ante_roundtrip_cost_tables(
    *,
    day_idx: np.ndarray,
    mat_day_both: np.ndarray,
    market_board: np.ndarray,
    slot_id: np.ndarray,
    base_valid_mask: np.ndarray,
    entry_next_buy_locked: np.ndarray,
    entry_next_sell_locked: np.ndarray,
    entry_buy_sweep_extra_bp: np.ndarray,
    entry_sell_sweep_extra_bp: np.ndarray,
    exit_next_bid1: np.ndarray,
    exit_next_ask1: np.ndarray,
    exit_next_buy_locked: np.ndarray,
    exit_next_sell_locked: np.ndarray,
    exit_next_buy_sweep_extra_bp: np.ndarray,
    exit_next_sell_sweep_extra_bp: np.ndarray,
    horizon_idx: int,
    book_depth: BookDepthTable,
    fold_first_day_indices: Sequence[int],
    n_slots: int,
    min_obs: int = 20,
) -> dict[int, dict[str, np.ndarray]]:
    """U3 严格 <first_day_k 且 maturity_day_idx < first_day_k 统计的建仓/平仓事前十档扫单垫与目标退出槽位半价差表。

    所有统计严格隔离在折边界 fd 之前（零 t0+3s 或未来日泄漏），观测不足 min_obs 时回退至冻结 BookDepthTable。
    """
    n_boards = 4
    out_by_fd: dict[int, dict[str, np.ndarray]] = {}

    # 预先构建冻结 BookDepthTable 兜底表
    fallback_en_buy = np.zeros((n_boards, n_slots), dtype=np.float64)
    fallback_en_sell = np.zeros((n_boards, n_slots), dtype=np.float64)
    fallback_ex_hs = np.full((n_boards, n_slots), 8.0, dtype=np.float64)
    fallback_ex_sw_buy = np.zeros((n_boards, n_slots), dtype=np.float64)   # buy entry -> sell exit
    fallback_ex_sw_sell = np.zeros((n_boards, n_slots), dtype=np.float64)  # sell entry -> buy exit
    for b_i, b_code in BOARD_CODES_V2.items():
        if b_code not in book_depth.table:
            continue
        for s_i in range(n_slots):
            t_dec = DECISION_CUTOFFS_NS_V2[min(s_i, len(DECISION_CUTOFFS_NS_V2) - 1)]
            t_ex = int(exit_decision_ns_v2(t_dec, horizon_idx))
            fallback_en_buy[b_i, s_i] = book_depth.lookup_bp(b_code, t_dec, "buy")
            fallback_en_sell[b_i, s_i] = book_depth.lookup_bp(b_code, t_dec, "sell")
            fallback_ex_sw_buy[b_i, s_i] = book_depth.lookup_bp(b_code, t_ex, "sell")
            fallback_ex_sw_sell[b_i, s_i] = book_depth.lookup_bp(b_code, t_ex, "buy")
            fallback_ex_hs[b_i, s_i] = 10.0 if b_code == "300" else 7.0

    # 预计算历史每行的真实平仓半价差（含 1 分钱 Tick 地板）
    ex_two_ok = (
        np.isfinite(exit_next_bid1)
        & np.isfinite(exit_next_ask1)
        & (exit_next_bid1 > 0.0)
        & (exit_next_ask1 >= exit_next_bid1)
    )
    ex_mid = np.where(ex_two_ok, 0.5 * (exit_next_bid1 + exit_next_ask1), np.nan)
    ex_hs_raw = np.where(
        ex_two_ok,
        np.maximum(0.5 * (exit_next_ask1 - exit_next_bid1) / np.maximum(ex_mid, 1e-6) * 1e4, 50.0 / np.maximum(ex_mid, 0.1)),
        np.nan,
    )

    bs_key = market_board.astype(np.int32) * n_slots + slot_id.astype(np.int32)
    n_cells = n_boards * n_slots

    def _cell_mean(mask: np.ndarray, values: np.ndarray, fb: np.ndarray) -> np.ndarray:
        m = mask & np.isfinite(values)
        if not np.any(m):
            return fb.copy()
        k = bs_key[m]
        cnt = np.bincount(k, minlength=n_cells).astype(np.float64)
        s_val = np.bincount(k, weights=values[m].astype(np.float64, copy=False), minlength=n_cells)
        res = fb.ravel().copy()
        ok = cnt >= float(min_obs)
        res[ok] = np.maximum(0.0, s_val[ok] / cnt[ok])
        return res.reshape(n_boards, n_slots)

    for fd in sorted({int(x) for x in fold_first_day_indices}):
        hist = base_valid_mask & (day_idx < fd) & (mat_day_both < fd)
        en_sw_b = _cell_mean(hist & (~entry_next_buy_locked), entry_buy_sweep_extra_bp, fallback_en_buy)
        en_sw_s = _cell_mean(hist & (~entry_next_sell_locked), entry_sell_sweep_extra_bp, fallback_en_sell)
        ex_hs = _cell_mean(hist & ex_two_ok, ex_hs_raw, fallback_ex_hs)
        # 多单平仓为卖出（扫 Bid 盘），受 exit_next_sell_locked 约束并用 exit_next_sell_sweep_extra_bp；
        # 空单平仓为买入（扫 Ask 盘），受 exit_next_buy_locked 约束并用 exit_next_buy_sweep_extra_bp
        ex_sw_b = _cell_mean(hist & (~exit_next_sell_locked), exit_next_sell_sweep_extra_bp, fallback_ex_sw_buy)
        ex_sw_s = _cell_mean(hist & (~exit_next_buy_locked), exit_next_buy_sweep_extra_bp, fallback_ex_sw_sell)
        out_by_fd[fd] = {
            "entry_sweep_buy_bp": en_sw_b,
            "entry_sweep_sell_bp": en_sw_s,
            "exit_half_spread_bp": ex_hs,
            "exit_sweep_buy_bp": ex_sw_b,
            "exit_sweep_sell_bp": ex_sw_s,
        }
    return out_by_fd


@dataclass(frozen=True)
class PavaBlockHacLcbModel:
    """单调 PAVA 合并恒值台阶块及其 Newey-West HAC(lag=5) 95% 置信下界查表器。"""

    block_upper_edges: np.ndarray  # 长度 K，最后一个元素为 +inf；block k 覆盖 (edges[k-1], edges[k]]
    block_mu: np.ndarray           # 长度 K，各 PAVA 合并恒值台阶块的保序点估计 mu_B
    block_se_hac: np.ndarray       # 长度 K，各台阶块逐日残差均值序列的 Newey-West HAC(lag=5) 标准误
    block_z_lcb: np.ndarray        # 长度 K，sign(mu_B) * max(0.0, |mu_B| - 1.644854 * SE_HAC(mu_B))
    block_active_days: np.ndarray  # 长度 K，各台阶块有效历史交易日数
    block_counts: np.ndarray       # 长度 K，各台阶块历史观测样本数
    is_fallback: bool = False

    def predict_lcb(self, scores: np.ndarray) -> np.ndarray:
        s = np.asarray(scores, dtype=np.float64)
        if len(s) == 0:
            return np.zeros(0, dtype=np.float64)
        if self.is_fallback or len(self.block_z_lcb) == 0:
            return np.zeros(len(s), dtype=np.float64)
        if len(self.block_z_lcb) == 1:
            out = np.full(len(s), float(self.block_z_lcb[0]), dtype=np.float64)
            return np.where(np.isfinite(s), out, 0.0)
        b_id = np.clip(np.searchsorted(self.block_upper_edges[:-1], s, side="right"), 0, len(self.block_z_lcb) - 1)
        return np.where(np.isfinite(s), self.block_z_lcb[b_id], 0.0)

    def predict_point(self, scores: np.ndarray) -> np.ndarray:
        s = np.asarray(scores, dtype=np.float64)
        if len(s) == 0:
            return np.zeros(0, dtype=np.float64)
        if self.is_fallback or len(self.block_mu) == 0:
            return np.where(np.isfinite(s), s, 0.0)
        if len(self.block_mu) == 1:
            out = np.full(len(s), float(self.block_mu[0]), dtype=np.float64)
            return np.where(np.isfinite(s), out, 0.0)
        b_id = np.clip(np.searchsorted(self.block_upper_edges[:-1], s, side="right"), 0, len(self.block_mu) - 1)
        return np.where(np.isfinite(s), self.block_mu[b_id], 0.0)


def _newey_west_hac_se_1d(series: np.ndarray, *, lag: int = 5) -> float:
    """对按日聚合的一维时间序列计算 Bartlett 核 Newey-West HAC(lag=5) 均值标准误。"""
    x = np.asarray(series, dtype=np.float64)
    n = len(x)
    if n < 2:
        return float("inf")
    centered = x - float(np.mean(x))
    gamma0 = float(np.dot(centered, centered)) / float(n)
    if gamma0 <= 0.0:
        return 0.0
    eff_lag = min(int(lag), n - 1)
    lrv = gamma0
    for k in range(1, eff_lag + 1):
        w_bart = 1.0 - float(k) / float(eff_lag + 1)
        gam = float(np.dot(centered[k:], centered[:-k])) / float(n)
        lrv += 2.0 * w_bart * gam
    return math.sqrt(max(lrv, 0.0) / float(n))


def fit_pava_block_hac_lcb(
    *,
    hist_scores: np.ndarray,
    hist_y_std: np.ndarray,
    hist_day_idx: np.ndarray,
    n_bins: int = 60,
    min_history: int = 200,
    min_block_days: int = 5,
    hac_lag: int = 5,
    lcb_z: float = LCB_95_Z,
) -> PavaBlockHacLcbModel:
    """在严格历史真实 OOF 预测上拟合单调 PAVA 并对每个合并恒值台阶块算 Newey-West HAC(lag=5) 95% 置信下界。"""
    hs = np.asarray(hist_scores, dtype=np.float64)
    hy = np.asarray(hist_y_std, dtype=np.float64)
    hd = np.asarray(hist_day_idx, dtype=np.int64)
    fin = np.isfinite(hs) & np.isfinite(hy)
    if not np.all(fin):
        hs, hy, hd = hs[fin], hy[fin], hd[fin]

    n_h = len(hs)
    if n_h < min_history:
        return PavaBlockHacLcbModel(
            block_upper_edges=np.array([np.inf], dtype=np.float64),
            block_mu=np.array([0.0], dtype=np.float64),
            block_se_hac=np.array([np.inf], dtype=np.float64),
            block_z_lcb=np.array([0.0], dtype=np.float64),
            block_active_days=np.array([0], dtype=np.int64),
            block_counts=np.array([n_h], dtype=np.int64),
            is_fallback=True,
        )

    qs = np.linspace(0.0, 1.0, int(n_bins) + 1)
    edges = np.unique(np.quantile(hs, qs))
    if len(edges) < 3:
        # 退化为单块
        u_days, d_inv = np.unique(hd, return_inverse=True)
        d_cnt = np.bincount(d_inv).astype(np.float64)
        d_sum = np.bincount(d_inv, weights=hy)
        r_day = d_sum / d_cnt
        mu = float(np.mean(hy))
        se = _newey_west_hac_se_1d(r_day, lag=hac_lag) if len(u_days) >= min_block_days else float("inf")
        z_lcb = 0.0 if (not math.isfinite(se)) else math.copysign(max(0.0, abs(mu) - lcb_z * se), mu)
        if abs(mu) - lcb_z * se <= 0.0:
            z_lcb = 0.0
        return PavaBlockHacLcbModel(
            block_upper_edges=np.array([np.inf], dtype=np.float64),
            block_mu=np.array([mu], dtype=np.float64),
            block_se_hac=np.array([se], dtype=np.float64),
            block_z_lcb=np.array([z_lcb], dtype=np.float64),
            block_active_days=np.array([len(u_days)], dtype=np.int64),
            block_counts=np.array([n_h], dtype=np.int64),
            is_fallback=False,
        )

    inner_edges = edges[1:-1]
    n_b_raw = len(edges) - 1
    raw_bin = np.clip(np.searchsorted(inner_edges, hs, side="right"), 0, n_b_raw - 1)
    b_cnt = np.bincount(raw_bin, minlength=n_b_raw).astype(np.float64)
    b_ysum = np.bincount(raw_bin, weights=hy, minlength=n_b_raw)
    b_xsum = np.bincount(raw_bin, weights=hs, minlength=n_b_raw)
    nz = np.flatnonzero(b_cnt > 0)
    if len(nz) < 2:
        return fit_pava_block_hac_lcb(
            hist_scores=np.zeros(n_h, dtype=np.float64),
            hist_y_std=hy,
            hist_day_idx=hd,
            n_bins=2,
            min_history=min_history,
            min_block_days=min_block_days,
            hac_lag=hac_lag,
            lcb_z=lcb_z,
        )

    bx = b_xsum[nz] / b_cnt[nz]
    by = b_ysum[nz] / b_cnt[nz]
    bw = b_cnt[nz]
    iso = IsotonicRegression(increasing=True, out_of_bounds="clip")
    pava_y_nz = iso.fit_transform(bx, by, sample_weight=bw)

    # 合并相邻恒值 PAVA 台阶块（差值 <= 1e-12 归入同一台阶块）
    nz_to_block = np.zeros(len(nz), dtype=np.int32)
    block_mu_list: list[float] = [float(pava_y_nz[0])]
    block_upper_list: list[float] = []
    cur_blk = 0
    for k in range(1, len(nz)):
        if abs(float(pava_y_nz[k]) - float(pava_y_nz[k - 1])) > 1e-12:
            # 上一块结束于 raw bin nz[k-1] 的上界 inner_edges[nz[k-1]]（若存在）
            edge_idx = int(nz[k - 1])
            block_upper_list.append(float(inner_edges[edge_idx]) if edge_idx < len(inner_edges) else float(edges[-1]))
            cur_blk += 1
            block_mu_list.append(float(pava_y_nz[k]))
        nz_to_block[k] = cur_blk
    block_upper_list.append(float("inf"))
    n_blocks = cur_blk + 1

    raw_to_block = np.zeros(n_b_raw, dtype=np.int32)
    for k_i, rb in enumerate(nz.tolist()):
        raw_to_block[rb] = nz_to_block[k_i]
    row_blk = raw_to_block[raw_bin]

    # 一次向量化统计全部 (block, day) 逐日残差均值序列，避免按块循环扫描全量样本
    u_days, day_pos = np.unique(hd, return_inverse=True)
    n_u_days = len(u_days)
    flat_key = row_blk.astype(np.int64) * n_u_days + day_pos.astype(np.int64)
    cell_cnt = np.bincount(flat_key, minlength=n_blocks * n_u_days).reshape(n_blocks, n_u_days)
    cell_sum = np.bincount(flat_key, weights=hy, minlength=n_blocks * n_u_days).reshape(n_blocks, n_u_days)

    block_mu_arr = np.asarray(block_mu_list, dtype=np.float64)
    block_se_arr = np.full(n_blocks, np.inf, dtype=np.float64)
    block_lcb_arr = np.zeros(n_blocks, dtype=np.float64)
    block_days_arr = np.zeros(n_blocks, dtype=np.int64)
    block_cnt_arr = np.sum(cell_cnt, axis=1).astype(np.int64)

    for b_i in range(n_blocks):
        act = cell_cnt[b_i] > 0
        n_act = int(act.sum())
        block_days_arr[b_i] = n_act
        if n_act < min_block_days:
            block_se_arr[b_i] = float("inf")
            block_lcb_arr[b_i] = 0.0
            continue
        r_day = cell_sum[b_i, act] / cell_cnt[b_i, act].astype(np.float64)
        se = _newey_west_hac_se_1d(r_day, lag=hac_lag)
        block_se_arr[b_i] = se
        mu_b = float(block_mu_arr[b_i])
        shrunk = abs(mu_b) - float(lcb_z) * se
        block_lcb_arr[b_i] = math.copysign(shrunk, mu_b) if (math.isfinite(shrunk) and shrunk > 0.0) else 0.0

    return PavaBlockHacLcbModel(
        block_upper_edges=np.asarray(block_upper_list, dtype=np.float64),
        block_mu=block_mu_arr,
        block_se_hac=block_se_arr,
        block_z_lcb=block_lcb_arr,
        block_active_days=block_days_arr,
        block_counts=block_cnt_arr,
        is_fallback=False,
    )


def calibrate_monthly_fold_pava_lcb(
    *,
    day_idx: np.ndarray,
    maturity_day_idx: np.ndarray,
    is_grid: np.ndarray,
    raw_score: np.ndarray,
    has_true_oof: np.ndarray,
    y_std: np.ndarray,
    fold_first_day_indices: Mapping[str, int],
    fold_te_indices: Mapping[str, np.ndarray],
    n_bins: int = 60,
    min_history: int = 200,
    min_block_days: int = 5,
    hac_lag: int = 5,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """按月度 OOF 折分 grid/wakeup 仅用 <first_day_k 且 maturity_day_idx<first_day_k 历史真 OOF 拟合 PAVA+HAC LCB。

    同步返回：
    - cal_lcb：单侧 95% 置信下界 z_LCB（用于 U3/U4/U5）；
    - cal_point：单调 PAVA 点估计 mu_B（用于 B1_raw / +U2 正交机制消融对照）；
    - audit：各折分体制台阶块数、高噪截断块数与回退计数审计。
    """
    n = len(day_idx)
    cal_lcb = np.zeros(n, dtype=np.float64)
    cal_point = np.zeros(n, dtype=np.float64)
    oof_fin = np.asarray(has_true_oof, dtype=bool) & np.isfinite(raw_score) & np.isfinite(y_std)

    grid_fits = 0
    wake_fits = 0
    grid_fallbacks = 0
    wake_fallbacks = 0
    total_blocks = 0
    truncated_zero_blocks = 0
    fold_details: list[dict[str, Any]] = []

    for ym in sorted(fold_first_day_indices):
        fd = int(fold_first_day_indices[ym])
        te_idx = fold_te_indices[ym]
        if len(te_idx) == 0:
            continue
        hist_base = oof_fin & (day_idx < fd) & (maturity_day_idx < fd)
        te_grid_mask = is_grid[te_idx]
        f_rec: dict[str, Any] = {"fold_month": ym, "first_day_idx": fd}

        for reg_name, reg_is_grid in (("grid", True), ("wakeup", False)):
            te_sub = te_idx[te_grid_mask] if reg_is_grid else te_idx[~te_grid_mask]
            if len(te_sub) == 0:
                continue
            h_idx = np.flatnonzero(hist_base & (is_grid == reg_is_grid))
            model = fit_pava_block_hac_lcb(
                hist_scores=raw_score[h_idx],
                hist_y_std=y_std[h_idx],
                hist_day_idx=day_idx[h_idx],
                n_bins=n_bins,
                min_history=min_history,
                min_block_days=min_block_days,
                hac_lag=hac_lag,
            )
            cal_lcb[te_sub] = model.predict_lcb(raw_score[te_sub])
            cal_point[te_sub] = model.predict_point(raw_score[te_sub])

            n_blk = len(model.block_z_lcb)
            n_zero = int(np.sum(model.block_z_lcb == 0.0))
            total_blocks += n_blk
            truncated_zero_blocks += n_zero
            if reg_is_grid:
                grid_fits += 1
                grid_fallbacks += int(model.is_fallback)
            else:
                wake_fits += 1
                wake_fallbacks += int(model.is_fallback)
            f_rec[reg_name] = {
                "hist_true_oof_rows": int(len(h_idx)),
                "n_blocks": n_blk,
                "truncated_zero_lcb_blocks": n_zero,
                "is_fallback": bool(model.is_fallback),
            }
        fold_details.append(f_rec)

    audit = {
        "grid_pava_fits": grid_fits,
        "wakeup_pava_fits": wake_fits,
        "grid_fallbacks": grid_fallbacks,
        "wakeup_fallbacks": wake_fallbacks,
        "total_blocks": total_blocks,
        "truncated_zero_lcb_blocks": truncated_zero_blocks,
        "folds": fold_details,
    }
    return cal_lcb, cal_point, audit


# =============================================================================
# 五、U5 跨期限月桶精确 (med, sd) 缓存、32k L3 就地双臂拟合与物理切片残差浅树（瑕疵 B 根除）
# =============================================================================

_SIGN_MASK_U32 = np.uint32(0x80000000)
_ALL_ONES_U32 = np.uint32(0xFFFFFFFF)


def _float32_to_sortable_uint32(x: np.ndarray) -> np.ndarray:
    xc = np.ascontiguousarray(x + np.float32(0.0), dtype=np.float32)
    u = xc.view(np.uint32)
    mask = np.where((u & _SIGN_MASK_U32) != 0, _ALL_ONES_U32, _SIGN_MASK_U32)
    return u ^ mask


def _sortable_uint32_to_float32(s: np.ndarray) -> np.ndarray:
    sc = np.ascontiguousarray(s, dtype=np.uint32)
    mask = np.where((sc & _SIGN_MASK_U32) != 0, _SIGN_MASK_U32, _ALL_ONES_U32)
    return (sc ^ mask).view(np.float32)


def _exact_f32_kth_from_sorted_minus_excl(
    sorted_buckets: Sequence[np.ndarray],
    excl_sorted: np.ndarray,
    ks: Sequence[int],
) -> np.ndarray:
    """在已排序 float32 月桶集合（扣除跨折未成熟排除行 excl_sorted）上经 32 位保序二分求 0-ULP 精确序统计量。"""
    non_empty = [b for b in sorted_buckets if len(b) > 0]
    n_k = len(ks)
    ks_arr = np.asarray(ks, dtype=np.int64)
    min_f = min(np.float32(b[0]) for b in non_empty)
    max_f = max(np.float32(b[-1]) for b in non_empty)
    if min_f == max_f:
        return np.full(n_k, min_f, dtype=np.float32)
    min_u = _float32_to_sortable_uint32(np.array([min_f], dtype=np.float32))[0]
    max_u = _float32_to_sortable_uint32(np.array([max_f], dtype=np.float32))[0]
    lo_u = np.full(n_k, min_u, dtype=np.uint32)
    hi_u = np.full(n_k, max_u, dtype=np.uint32)
    has_excl = len(excl_sorted) > 0
    for _ in range(32):
        active = lo_u < hi_u
        if not np.any(active):
            break
        act_idx = np.flatnonzero(active)
        mid_u = lo_u[act_idx] + ((hi_u[act_idx] - lo_u[act_idx]) >> np.uint32(1))
        mid_f = _sortable_uint32_to_float32(mid_u)
        cnt = np.zeros(len(act_idx), dtype=np.int64)
        for b in non_empty:
            cnt += np.searchsorted(b, mid_f, side="right")
        if has_excl:
            cnt -= np.searchsorted(excl_sorted, mid_f, side="right")
        go_left = cnt > ks_arr[act_idx]
        hi_u[act_idx[go_left]] = mid_u[go_left]
        lo_u[act_idx[~go_left]] = mid_u[~go_left] + np.uint32(1)
    return _sortable_uint32_to_float32(lo_u) + np.float32(0.0)


class MonthlyBucketMedSdCache:
    """跨持有期复用静态特征列的精确月桶排序缓存（0-ULP 匹配 np.median + 双精度 std，精确扣除跨折 F5 未成熟行）。

    支持 2D 矩阵或 1D 列视图列表（避免重复 hstack 拷贝），以及 slice（有序连续前缀零拷贝）或下标数组月桶。
    """

    def __init__(
        self,
        cols_or_mat: np.ndarray | Sequence[np.ndarray],
        bucket_specs: Sequence[slice | np.ndarray],
        *,
        n_workers: int = 8,
    ) -> None:
        if isinstance(cols_or_mat, np.ndarray) and cols_or_mat.ndim == 2:
            self._col_refs: list[np.ndarray] = [cols_or_mat[:, j] for j in range(cols_or_mat.shape[1])]
        else:
            self._col_refs = [np.asarray(c) for c in cols_or_mat]
        self.n_folds = len(bucket_specs)
        self.p = len(self._col_refs)
        self._cols: list[tuple[list[np.ndarray], np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]] = []
        if self.n_folds == 0 or self.p == 0:
            return

        def _build_col(j: int) -> tuple[int, tuple[list[np.ndarray], np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]]:
            col_f32 = np.ascontiguousarray(self._col_refs[j], dtype=np.float32)
            s_buckets: list[np.ndarray] = []
            b_n_tot = np.zeros(self.n_folds, dtype=np.int64)
            b_n_fin = np.zeros(self.n_folds, dtype=np.int64)
            b_sum_d = np.zeros(self.n_folds, dtype=np.float64)
            b_sum_d2 = np.zeros(self.n_folds, dtype=np.float64)
            shift_c = 0.0
            shift_set = False
            for b_i, b_spec in enumerate(bucket_specs):
                if isinstance(b_spec, slice):
                    vals = col_f32[b_spec]
                    b_len = len(vals)
                else:
                    b_len = len(b_spec)
                    vals = col_f32[b_spec] if b_len > 0 else np.empty(0, dtype=np.float32)
                b_n_tot[b_i] = b_len
                if b_len == 0:
                    s_buckets.append(np.empty(0, dtype=np.float32))
                    continue
                fin = np.isfinite(vals)
                v_fin = vals[fin] + np.float32(0.0) if not fin.all() else (vals + np.float32(0.0))
                if len(v_fin) == 0:
                    s_buckets.append(np.empty(0, dtype=np.float32))
                    continue
                sv = np.sort(v_fin)
                s_buckets.append(sv)
                b_n_fin[b_i] = len(sv)
                if not shift_set:
                    shift_c = float(sv[len(sv) // 2])
                    shift_set = True
                # 分块累加平滑双精度一/二阶矩，防止单桶超大 float64 临时数组
                s_d = 0.0
                s_d2 = 0.0
                for st in range(0, len(sv), 262_144):
                    d64 = sv[st:st + 262_144].astype(np.float64)
                    d64 -= shift_c
                    s_d += float(np.sum(d64))
                    s_d2 += float(np.dot(d64, d64))
                b_sum_d[b_i] = s_d
                b_sum_d2[b_i] = s_d2
            return j, (
                s_buckets,
                np.cumsum(b_n_tot),
                np.cumsum(b_n_fin),
                np.cumsum(b_sum_d),
                np.cumsum(b_sum_d2),
                shift_c,
            )

        eff_w = max(1, min(int(n_workers), self.p))
        if eff_w == 1:
            built = [_build_col(j) for j in range(self.p)]
        else:
            with ThreadPoolExecutor(max_workers=eff_w) as pool:
                built = list(pool.map(_build_col, range(self.p)))
        built.sort(key=lambda item: item[0])
        self._cols = [item[1] for item in built]

    def query_by_excl(
        self,
        excl_indices_by_fold: Sequence[np.ndarray],
        *,
        n_workers: int = 8,
    ) -> tuple[np.ndarray, np.ndarray]:
        med_all = np.zeros((self.n_folds, self.p), dtype=np.float64)
        sd_all = np.ones((self.n_folds, self.p), dtype=np.float64)
        if self.n_folds == 0 or self.p == 0:
            return med_all, sd_all

        def _query_col(j: int) -> tuple[int, np.ndarray, np.ndarray]:
            s_buckets, cum_tot, cum_fin, cum_d, cum_d2, shift_c = self._cols[j]
            col_ref = self._col_refs[j]
            med_col = np.zeros(self.n_folds, dtype=np.float64)
            sd_col = np.ones(self.n_folds, dtype=np.float64)
            for k_f in range(self.n_folds):
                e_idx = excl_indices_by_fold[k_f]
                if len(e_idx) > 0:
                    ev = np.asarray(col_ref[e_idx], dtype=np.float32)
                    efin = np.isfinite(ev)
                    ev_fin = np.sort(ev[efin] + np.float32(0.0)) if efin.any() else np.empty(0, dtype=np.float32)
                    e_tot = len(e_idx)
                else:
                    ev_fin = np.empty(0, dtype=np.float32)
                    e_tot = 0

                n_tot = int(cum_tot[k_f]) - e_tot
                n_fin = int(cum_fin[k_f]) - len(ev_fin)
                if n_tot <= 0 or n_fin <= 0:
                    med_col[k_f] = 0.0
                    sd_col[k_f] = 1.0
                    continue

                if n_fin & 1:
                    mv_f32 = _exact_f32_kth_from_sorted_minus_excl(s_buckets[:k_f + 1], ev_fin, [n_fin // 2])[0]
                    m_val = float(mv_f32)
                else:
                    pair = _exact_f32_kth_from_sorted_minus_excl(
                        s_buckets[:k_f + 1], ev_fin, [n_fin // 2 - 1, n_fin // 2]
                    )
                    m_val = float((pair[0] + pair[1]) * np.float32(0.5))

                if len(ev_fin) > 0:
                    ed = ev_fin.astype(np.float64)
                    ed -= shift_c
                    s_d = float(cum_d[k_f]) - float(np.sum(ed))
                    s_d2 = float(cum_d2[k_f]) - float(np.dot(ed, ed))
                else:
                    s_d = float(cum_d[k_f])
                    s_d2 = float(cum_d2[k_f])

                n_nan = n_tot - n_fin
                md = m_val - shift_c
                tot_d = s_d + float(n_nan) * md
                tot_d2 = s_d2 + float(n_nan) * (md * md)
                mean_d = tot_d / float(n_tot)
                var = max(0.0, tot_d2 / float(n_tot) - mean_d * mean_d)
                s_val = math.sqrt(var)
                med_col[k_f] = m_val
                sd_col[k_f] = s_val if s_val > 1e-8 else 1.0
            return j, med_col, sd_col

        eff_w = max(1, min(int(n_workers), self.p))
        if eff_w == 1:
            res = [_query_col(j) for j in range(self.p)]
        else:
            with ThreadPoolExecutor(max_workers=eff_w) as pool:
                res = list(pool.map(_query_col, range(self.p)))
        for j, mc, sc in res:
            med_all[:, j] = mc
            sd_all[:, j] = sc
        return med_all, sd_all


def precompute_exact_med_sd_by_fold(
    cols_or_mat: np.ndarray | Sequence[np.ndarray],
    bucket_specs: Sequence[slice | np.ndarray],
    excl_indices_by_fold: Sequence[np.ndarray],
    *,
    n_workers: int = 8,
) -> tuple[np.ndarray, np.ndarray]:
    """一次月桶排序 + 平移双精度方差预计算全部月折的精确 (med, sd)，用后即释放无常驻内存。"""
    cache = MonthlyBucketMedSdCache(cols_or_mat, bucket_specs, n_workers=n_workers)
    return cache.query_by_excl(excl_indices_by_fold, n_workers=n_workers)


def lookup_f5_settlement_sparse(
    f5_tables: Any,
    *,
    side_tag: str,
    need_mask: np.ndarray,
    day_idx: np.ndarray,
    t_exit_ns: np.ndarray,
    code_id: np.ndarray,
    default_px: np.ndarray,
    ckpt_times_ns: np.ndarray,
    cum_adj: np.ndarray,
    terminal_mark_unadj: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """稀疏 F5 顺延清算查表：仅对真正可能触发 F5 顺延的锁死/无量/缺价行 (~2%-5%) 调用 lookup_f5_settlement，跳过其余 ~95% 即时成交行。"""
    out_day = day_idx.astype(np.int32, copy=True)
    out_clk = t_exit_ns.astype(np.int64, copy=True)
    out_clean = default_px.astype(np.float64, copy=True)
    out_exec = default_px.astype(np.float64, copy=True)
    idx = np.flatnonzero(need_mask)
    if len(idx) > 0:
        d_s, c_s, cl_s, ex_s = lookup_f5_settlement(
            f5_tables,
            side_tag=side_tag,
            day_idx=day_idx[idx],
            t_exit_ns=t_exit_ns[idx],
            code_id=code_id[idx],
            ckpt_times_ns=ckpt_times_ns,
            cum_adj=cum_adj,
            terminal_mark_unadj=terminal_mark_unadj,
        )
        out_day[idx] = d_s
        out_clk[idx] = c_s
        out_clean[idx] = cl_s
        out_exec[idx] = ex_s
    return out_day, out_clk, out_clean, out_exec


def restore_dual_side_net_edges_pruned(
    *,
    cal_z: np.ndarray,
    stock_vol_bp: np.ndarray,
    sec_code: np.ndarray,
    allow_buy: np.ndarray,
    allow_sell: np.ndarray,
    fee_bp: float,
    half_spread_buy_bp: float | np.ndarray,
    half_spread_sell_bp: float | np.ndarray,
    extra_depth_buy_bp: float | np.ndarray,
    extra_depth_sell_bp: float | np.ndarray,
    lock_prob_buy: np.ndarray,
    lock_prob_sell: np.ndarray,
    lock_cond_loss_buy_bp: np.ndarray,
    lock_cond_loss_sell_bp: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """数学必然零损前置剪枝后调用冻结 restore_stock_net_edge_bp。

    因 fee_bp > 0 且 half_spread >= 0、extra_depth >= 0、lock_prob * |lock_cond_loss| >= 0，
    凡不满足 (allow_buy & (cal_z * vol > fee_bp)) | (allow_sell & ((-cal_z) * vol > fee_bp))
    的行数学上必有有效双侧 net_edge_bp <= 0.0，绝不可能被选中；仅在活跃子集 act_idx 上调用冻结
    restore_stock_net_edge_bp，保证选中事件集与净边际值 0-ULP 逐位不变。
    """
    if len(cal_z) == 0:
        empty_i = np.empty(0, dtype=np.int64)
        empty_f = np.empty(0, dtype=np.float64)
        return empty_i, empty_f, empty_f
    if not np.isfinite(cal_z).all():
        raise ValueError("calibrated_std_alpha 含非有限值")
    gross_b = cal_z * stock_vol_bp
    can_pos = (allow_buy & (gross_b > float(fee_bp))) | (allow_sell & ((-gross_b) > float(fee_bp)))
    act_idx = np.flatnonzero(can_pos)
    if len(act_idx) == 0:
        empty_f = np.empty(0, dtype=np.float64)
        return act_idx, empty_f, empty_f

    def _slice_opt(v: float | np.ndarray) -> float | np.ndarray:
        return v[act_idx] if isinstance(v, np.ndarray) else v

    cz_a = cal_z[act_idx]
    vol_a = stock_vol_bp[act_idx]
    sec_a = sec_code[act_idx]
    e_buy_a = restore_stock_net_edge_bp(
        cz_a, vol_a, sec_a,
        fee_bp=fee_bp,
        half_spread_bp=_slice_opt(half_spread_buy_bp),
        extra_depth_bp=_slice_opt(extra_depth_buy_bp),
        lock_prob=lock_prob_buy[act_idx],
        lock_cond_loss_bp=lock_cond_loss_buy_bp[act_idx],
    )
    e_sell_a = restore_stock_net_edge_bp(
        -cz_a, vol_a, sec_a,
        fee_bp=fee_bp,
        half_spread_bp=_slice_opt(half_spread_sell_bp),
        extra_depth_bp=_slice_opt(extra_depth_sell_bp),
        lock_prob=lock_prob_sell[act_idx],
        lock_cond_loss_bp=lock_cond_loss_sell_bp[act_idx],
    )
    return act_idx, e_buy_a, e_sell_a


def _fill_std_cols_inplace(
    X_src: np.ndarray,
    *,
    col_indices: Sequence[int] | None,
    med: np.ndarray,
    sd: np.ndarray,
    z_dst: np.ndarray,
    col_offset: int,
    s1d_f32: np.ndarray,
    s1d_f64: np.ndarray,
    x1d: np.ndarray,
    f1d: np.ndarray,
    row_idx: np.ndarray | None = None,
    st: int = 0,
    en: int = 0,
    mask: np.ndarray | None = None,
    m_override: int | None = None,
) -> None:
    """零循环内 >128KB 临时分配的 L3 缓存就地列标准化（与 _standardize_slice 0-ULP 逐位等价）。"""
    cols = range(X_src.shape[1]) if col_indices is None else col_indices
    if m_override is not None:
        m = m_override
    elif row_idx is not None:
        m = len(row_idx)
    elif mask is not None:
        m = int(np.count_nonzero(mask))
    else:
        m = en - st
    if m == 0:
        return
    x_v = x1d[:m]
    f_v = f1d[:m]
    s_v = s1d_f32[:m] if X_src.dtype == np.float32 else s1d_f64[:m]
    for out_j, src_j in enumerate(cols):
        mj = float(med[out_j])
        sj = float(sd[out_j])
        if row_idx is not None:
            np.take(X_src[:, src_j], row_idx, out=s_v)
            raw = s_v
        elif mask is not None:
            np.compress(mask, X_src[st:en, src_j], out=s_v)
            raw = s_v
        else:
            raw = X_src[st:en, src_j]
        np.isfinite(raw, out=f_v)
        x_v[:] = mj
        np.copyto(x_v, raw, where=f_v)
        np.subtract(x_v, mj, out=x_v)
        np.divide(x_v, sj, out=x_v)
        np.clip(x_v, -5.0, 5.0, out=x_v)
        z_dst[:m, col_offset + out_j] = x_v


def _fit_hazard_model_from_stats(
    Xt_z_sub: np.ndarray,
    *,
    n_tr: int,
    n_pos: int,
    cond_loss: float,
    y_lock_sub: np.ndarray,
) -> tuple[LogisticRegression | None, IsotonicRegression | None, float, float]:
    """仅用流式汇总统计量 (n_tr, n_pos, cond_loss) 与 300k 抽样子集拟合单路 Hazard 模型，零全长 200MB 复制。"""
    p = Xt_z_sub.shape[1]
    base_p = float(np.clip(float(n_pos) / max(1, n_tr), 0.0, 1.0))
    if n_tr < 200 or p == 0 or n_pos < 10 or n_pos == n_tr:
        return None, None, base_p, float(cond_loss)

    yb_fit = y_lock_sub.astype(bool)
    n_sub_pos = int(np.count_nonzero(yb_fit))
    if n_sub_pos < 5 or n_sub_pos == len(yb_fit):
        return None, None, base_p, float(cond_loss)

    clf = LogisticRegression(C=0.2, max_iter=100, solver="lbfgs")
    clf.fit(Xt_z_sub, yb_fit.astype(np.int32))
    raw_tr = clf.predict_proba(Xt_z_sub)[:, 1]
    iso = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip")
    iso.fit(raw_tr, yb_fit.astype(np.float64))
    return clf, iso, base_p, float(cond_loss)


def _stream_train_y_mean_and_lock_stats(
    *,
    y_std: np.ndarray,
    buy_f5_def: np.ndarray,
    sell_f5_def: np.ndarray,
    buy_gross_bp: np.ndarray,
    sell_gross_bp: np.ndarray,
    n_tr: int,
    cs: int,
    yc_buf: np.ndarray,
    s1d_f64: np.ndarray,
    x1d: np.ndarray,
    b1d: np.ndarray,
    use_prefix: bool,
    prefix_end: int | None,
    prefix_mask: np.ndarray | None,
    tr_idx: np.ndarray | None,
) -> tuple[float, int, float, int, float]:
    """单遍 32k 块流式计算截断目标均值 y_mean 与双侧锁死条件损失（零 >256KB 临时分配）。"""
    y_sum = 0.0
    n_pos_b = 0
    loss_b_sum = 0.0
    n_pos_s = 0
    loss_s_sum = 0.0

    def _accum_side(
        lock_arr: np.ndarray,
        gross_arr: np.ndarray,
        *,
        st: int,
        en: int,
        m_blk: np.ndarray | None,
        c_idx: np.ndarray | None,
    ) -> tuple[int, float]:
        if c_idx is not None:
            m = len(c_idx)
            b_v = b1d[:m]
            np.take(lock_arr, c_idx, out=b_v)
            c_pos = int(np.count_nonzero(b_v))
            if c_pos == 0:
                return 0, 0.0
            g_v = s1d_f64[:m]
            np.take(gross_arr, c_idx, out=g_v)
            lv = x1d[:c_pos]
            np.compress(b_v, g_v, out=lv)
        else:
            raw_b = lock_arr[st:en]
            if m_blk is None:
                b_v = raw_b
            else:
                b_v = b1d[:en - st]
                np.logical_and(raw_b, m_blk, out=b_v)
            c_pos = int(np.count_nonzero(b_v))
            if c_pos == 0:
                return 0, 0.0
            lv = x1d[:c_pos]
            np.compress(b_v, gross_arr[st:en], out=lv)
        np.negative(lv, out=lv)
        np.maximum(lv, 0.0, out=lv)
        return c_pos, float(np.sum(lv))

    if use_prefix:
        assert prefix_end is not None
        p_end = int(prefix_end)
        for st in range(0, p_end, cs):
            en = min(p_end, st + cs)
            m_blk = None if prefix_mask is None else prefix_mask[st:en]
            if m_blk is not None:
                m = int(np.count_nonzero(m_blk))
                if m == 0:
                    continue
                if m == (en - st):
                    m_blk = None
            else:
                m = en - st
            yc = yc_buf[:m]
            if m_blk is None:
                np.copyto(yc, y_std[st:en])
            else:
                np.compress(m_blk, y_std[st:en], out=yc)
            np.clip(yc, -6.0, 6.0, out=yc)
            y_sum += float(np.sum(yc))

            cb, lb = _accum_side(buy_f5_def, buy_gross_bp, st=st, en=en, m_blk=m_blk, c_idx=None)
            n_pos_b += cb
            loss_b_sum += lb
            cs_cnt, ls = _accum_side(sell_f5_def, sell_gross_bp, st=st, en=en, m_blk=m_blk, c_idx=None)
            n_pos_s += cs_cnt
            loss_s_sum += ls
    else:
        assert tr_idx is not None
        for st in range(0, n_tr, cs):
            en = min(n_tr, st + cs)
            m = en - st
            c_idx = tr_idx[st:en]
            yc = yc_buf[:m]
            np.take(y_std, c_idx, out=yc)
            np.clip(yc, -6.0, 6.0, out=yc)
            y_sum += float(np.sum(yc))

            cb, lb = _accum_side(buy_f5_def, buy_gross_bp, st=0, en=0, m_blk=None, c_idx=c_idx)
            n_pos_b += cb
            loss_b_sum += lb
            cs_cnt, ls = _accum_side(sell_f5_def, sell_gross_bp, st=0, en=0, m_blk=None, c_idx=c_idx)
            n_pos_s += cs_cnt
            loss_s_sum += ls

    y_mean = y_sum / float(max(1, n_tr))
    cond_b = (loss_b_sum / float(n_pos_b)) if n_pos_b > 0 else 0.0
    cond_s = (loss_s_sum / float(n_pos_s)) if n_pos_s > 0 else 0.0
    return y_mean, n_pos_b, cond_b, n_pos_s, cond_s


def _col_med_sd_from_1d(vals_src: np.ndarray, n_tr: int, *, chunk_elems: int = 1_000_000) -> tuple[float, float]:
    """在 1D 连续列上用原地 partition + 分块中心化 float64 点积精确计算中位数与总体标准差。

    - 避免 np.median 二次拷贝与 np.where(...).astype(np.float64) 整列 200MB 分配；
    - 与 _compute_col_med_sd_lowmem (np.nanmedian + np.std(col64)) 数学等价 (atol <= 1e-12)。
    """
    if n_tr <= 0 or len(vals_src) == 0:
        return 0.0, 1.0
    fin = np.isfinite(vals_src)
    n_fin = int(np.count_nonzero(fin))
    if n_fin == 0:
        return 0.0, 1.0

    # 仅分配一份有限值的紧凑数组并原地 partition 求精确中位数（全有限时直接单次 memcpy，避免布尔索引二次扫描）
    vals = np.array(vals_src, copy=True) if n_fin == len(vals_src) else vals_src[fin]
    mid = n_fin // 2
    if n_fin & 1:
        vals.partition(mid)
        m_val = float(vals[mid])
    else:
        vals.partition((mid - 1, mid))
        m_val = float((vals[mid - 1] + vals[mid]) * vals.dtype.type(0.5))

    # 以中位数 m_val 为中心分块累加一阶/二阶矩（NaN 填补值为 m_val -> 偏移贡献严格为 0，零灾难性抵消）
    sum_d = 0.0
    sum_d2 = 0.0
    for st in range(0, n_fin, chunk_elems):
        blk = vals[st:st + chunk_elems]
        if blk.dtype == np.float64:
            diff = blk - m_val
        else:
            diff = blk.astype(np.float64)
            diff -= m_val
        sum_d += float(np.sum(diff))
        sum_d2 += float(np.dot(diff, diff))
    mean_d = sum_d / float(n_tr)
    var = max(0.0, sum_d2 / float(n_tr) - mean_d * mean_d)
    s_val = math.sqrt(var)
    return m_val, (s_val if s_val > 1e-8 else 1.0)


def compute_col_med_sd_fast(
    X_full: np.ndarray,
    *,
    tr_idx: np.ndarray | None = None,
    prefix_end: int | None = None,
    prefix_mask: np.ndarray | None = None,
    col_indices: Sequence[int] | None = None,
    n_workers: int = 1,
) -> tuple[np.ndarray, np.ndarray]:
    """高速无花式拷贝列中位数/标准差计算（支持连续前缀 [:prefix_end] + 布尔掩码快速路径与任意 tr_idx 路径）。"""
    cols = list(range(X_full.shape[1])) if col_indices is None else [int(c) for c in col_indices]
    p = len(cols)
    med = np.zeros(p, dtype=np.float64)
    sd = np.ones(p, dtype=np.float64)
    if p == 0:
        return med, sd

    use_prefix = prefix_end is not None
    if use_prefix:
        assert prefix_end is not None
        if prefix_mask is None:
            n_tr = int(prefix_end)
        else:
            n_tr = int(np.count_nonzero(prefix_mask))
    else:
        assert tr_idx is not None
        n_tr = len(tr_idx)
    if n_tr == 0:
        return med, sd

    def _one_col(src_j: int) -> tuple[float, float]:
        col_view = X_full[:, src_j]
        if use_prefix:
            assert prefix_end is not None
            pref = col_view[:prefix_end]
            col_sub = pref if prefix_mask is None else pref[prefix_mask]
        else:
            assert tr_idx is not None
            col_sub = col_view[tr_idx]
        return _col_med_sd_from_1d(col_sub, n_tr)

    eff_w = max(1, min(int(n_workers), p))
    if eff_w == 1 or n_tr < 50_000:
        res = [_one_col(j) for j in cols]
    else:
        with ThreadPoolExecutor(max_workers=eff_w) as pool:
            res = list(pool.map(_one_col, cols))
    for out_j, (mv, sv) in enumerate(res):
        med[out_j] = mv
        sd[out_j] = sv
    return med, sd


def fit_predict_wave2_fold_models(
    *,
    base_X: np.ndarray,
    cand_X: np.ndarray,
    haz_extra_X: np.ndarray,
    haz_base_idx: Sequence[int],
    adm_idx: Sequence[int],
    tr_idx: np.ndarray,
    te_idx: np.ndarray,
    y_std: np.ndarray,
    buy_f5_def: np.ndarray,
    sell_f5_def: np.ndarray,
    buy_gross_bp: np.ndarray,
    sell_gross_bp: np.ndarray,
    ridge_alpha: float = 100.0,
    tree_weight: float = 0.40,
    max_tree_train_rows: int = 350_000,
    max_hazard_train_rows: int = 300_000,
    chunk_rows: int = 32_768,
    n_workers: int = 4,
    base_med_sd: tuple[np.ndarray, np.ndarray] | None = None,
    precomputed_med_sd: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None,
    timings: dict[str, float] | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float, float, dict[str, Any]]:
    """单臂单折拟合：L3 预分配 32k 就地缓冲 + 分块测试打分 + 严格物理切片 X[:, admitted_cols]（根除瑕疵 B 与 mmap_lock）。"""
    n_tr = len(tr_idx)
    n_te = len(te_idx)
    p_base = base_X.shape[1]
    adm_cols = tuple(int(c) for c in adm_idx)
    p_adm = len(adm_cols)
    p_tot = p_base + p_adm
    hb_idx = tuple(int(c) for c in haz_base_idx)
    p_hb = len(hb_idx)
    p_hx = haz_extra_X.shape[1]

    if n_tr < 50 or n_te == 0:
        return (
            np.zeros(n_te, dtype=np.float64),
            np.zeros(n_te, dtype=np.float64),
            np.zeros(n_te, dtype=np.float64),
            0.0,
            0.0,
            {"tree_input_n_features_in": p_tot, "disallowed_feature_splits": 0, "skipped_small_train": True},
        )

    _t0 = time.monotonic()
    if precomputed_med_sd is not None:
        med_b, sd_b, med_c_all, sd_c_all, med_hx, sd_hx = precomputed_med_sd
        med_a = med_c_all[list(adm_cols)] if p_adm > 0 else np.zeros(0, dtype=np.float64)
        sd_a = sd_c_all[list(adm_cols)] if p_adm > 0 else np.ones(0, dtype=np.float64)
    else:
        if base_med_sd is not None:
            med_b, sd_b = base_med_sd
        else:
            med_b, sd_b = compute_col_med_sd_fast(base_X, tr_idx=tr_idx, n_workers=n_workers)
        med_a, sd_a = (
            compute_col_med_sd_fast(cand_X, tr_idx=tr_idx, col_indices=adm_cols, n_workers=n_workers)
            if p_adm > 0
            else (np.zeros(0, dtype=np.float64), np.ones(0, dtype=np.float64))
        )
        med_hx, sd_hx = compute_col_med_sd_fast(haz_extra_X, tr_idx=tr_idx, n_workers=n_workers)
    if timings is not None:
        timings["med_sd"] = timings.get("med_sd", 0.0) + (time.monotonic() - _t0)

    # 一次性预分配 L3 缓存常驻工作缓冲区（彻底杜绝训练/测试 chunk 循环内 >128KB mmap/munmap）
    cs_tr = max(1, min(int(chunk_rows), n_tr))
    cs_te = max(1, min(int(chunk_rows), n_te))
    cs = max(cs_tr, cs_te)
    z_buf = np.empty((cs, p_tot), dtype=np.float64)
    s1d_f32 = np.empty(cs, dtype=np.float32)
    s1d_f64 = np.empty(cs, dtype=np.float64)
    x1d = np.empty(cs, dtype=np.float64)
    f1d = np.empty(cs, dtype=bool)
    b1d = np.empty(cs, dtype=bool)
    yc_buf = np.empty(cs, dtype=np.float64)
    gram_tmp = np.empty((p_tot, p_tot), dtype=np.float64)
    rhs_tmp = np.empty(p_tot, dtype=np.float64)

    # 1. 流式计算截断目标均值与锁死统计 + L3 就地分块累计精确 Ridge 正规方程
    _t1 = time.monotonic()
    y_mean, n_pos_b, cond_loss_b, n_pos_s, cond_loss_s = _stream_train_y_mean_and_lock_stats(
        y_std=y_std, buy_f5_def=buy_f5_def, sell_f5_def=sell_f5_def,
        buy_gross_bp=buy_gross_bp, sell_gross_bp=sell_gross_bp,
        n_tr=n_tr, cs=cs_tr, yc_buf=yc_buf, s1d_f64=s1d_f64, x1d=x1d, b1d=b1d,
        use_prefix=False, prefix_end=None, prefix_mask=None, tr_idx=tr_idx,
    )
    reg = float(ridge_alpha) * max(1.0, float(n_tr) / 10_000.0)

    gram = np.zeros((p_tot, p_tot), dtype=np.float64)
    rhs = np.zeros(p_tot, dtype=np.float64)
    for st in range(0, n_tr, cs_tr):
        en = min(n_tr, st + cs_tr)
        m = en - st
        c_idx = tr_idx[st:en]
        _fill_std_cols_inplace(
            base_X, col_indices=None, med=med_b, sd=sd_b, z_dst=z_buf, col_offset=0,
            s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
        )
        if p_adm > 0:
            _fill_std_cols_inplace(
                cand_X, col_indices=adm_cols, med=med_a, sd=sd_a, z_dst=z_buf, col_offset=p_base,
                s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
            )
        z_blk = z_buf[:m]
        yc = yc_buf[:m]
        np.take(y_std, c_idx, out=yc)
        np.clip(yc, -6.0, 6.0, out=yc)
        np.subtract(yc, y_mean, out=yc)
        np.matmul(z_blk.T, z_blk, out=gram_tmp)
        gram += gram_tmp
        np.matmul(z_blk.T, yc, out=rhs_tmp)
        rhs += rhs_tmp

    gram[np.diag_indices(p_tot)] += reg
    try:
        w = np.linalg.solve(gram, rhs)
    except np.linalg.LinAlgError:
        w, *_ = np.linalg.lstsq(gram, rhs, rcond=1e-8)
    if timings is not None:
        timings["ridge"] = timings.get("ridge", 0.0) + (time.monotonic() - _t1)

    # 2. 残差浅树：严格仅传入已切片矩阵 [base_X, cand_X[:, adm_cols]]（物理杜绝非准入列深度 1 孤立树！）
    _t2 = time.monotonic()
    if n_tr > max_tree_train_rows:
        step_t = max(1, n_tr // max_tree_train_rows)
        sub_pos_t = np.arange(0, n_tr, step_t, dtype=np.int64)[:max_tree_train_rows]
    else:
        sub_pos_t = np.arange(0, n_tr, dtype=np.int64)
    sub_idx_t = tr_idx[sub_pos_t]
    n_t = len(sub_idx_t)
    z_sub_f32 = np.empty((n_t, p_tot), dtype=np.float32)
    r_tree = np.empty(n_t, dtype=np.float64)
    for st in range(0, n_t, cs):
        en = min(n_t, st + cs)
        m = en - st
        c_idx = sub_idx_t[st:en]
        _fill_std_cols_inplace(
            base_X, col_indices=None, med=med_b, sd=sd_b, z_dst=z_buf, col_offset=0,
            s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
        )
        if p_adm > 0:
            _fill_std_cols_inplace(
                cand_X, col_indices=adm_cols, med=med_a, sd=sd_a, z_dst=z_buf, col_offset=p_base,
                s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
            )
        z_blk = z_buf[:m]
        yc = yc_buf[:m]
        np.take(y_std, c_idx, out=yc)
        np.clip(yc, -6.0, 6.0, out=yc)
        np.matmul(z_blk, w, out=x1d[:m])
        x1d[:m] += y_mean
        np.subtract(yc, x1d[:m], out=r_tree[st:en])
        np.copyto(z_sub_f32[st:en], z_blk, casting="unsafe")

    min_leaf = min(200, max(20, n_t // 20))
    tree = HistGradientBoostingRegressor(
        max_depth=3,
        max_leaf_nodes=8,
        min_samples_leaf=min_leaf,
        l2_regularization=50.0,
        learning_rate=0.06,
        max_iter=40,
        max_bins=128,
        early_stopping=False,
        random_state=42,
    )
    tree.fit(z_sub_f32, r_tree)
    if int(tree.n_features_in_) != p_tot:
        raise RuntimeError(f"残差树输入维度校验失败: {tree.n_features_in_} != {p_tot}")
    del z_sub_f32, r_tree
    if timings is not None:
        timings["tree"] = timings.get("tree", 0.0) + (time.monotonic() - _t2)

    # 3. 双向锁死 Hazard（仅 300k 抽样行拟合）+ 单遍 32k 分块测试集全模型打分
    _t3 = time.monotonic()
    if n_tr > max_hazard_train_rows:
        step_h = max(1, n_tr // max_hazard_train_rows)
        sub_pos_h = np.arange(0, n_tr, step_h, dtype=np.int64)[:max_hazard_train_rows]
    else:
        sub_pos_h = np.arange(0, n_tr, dtype=np.int64)
    sub_idx_h = tr_idx[sub_pos_h]
    n_h = len(sub_idx_h)
    p_hz = p_hb + p_hx + p_adm
    hz_sub = np.empty((n_h, p_hz), dtype=np.float64)
    med_hb = med_b[list(hb_idx)]
    sd_hb = sd_b[list(hb_idx)]
    for st in range(0, n_h, cs):
        en = min(n_h, st + cs)
        m = en - st
        c_idx = sub_idx_h[st:en]
        _fill_std_cols_inplace(
            base_X, col_indices=hb_idx, med=med_hb, sd=sd_hb, z_dst=hz_sub[st:en], col_offset=0,
            s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
        )
        if p_hx > 0:
            _fill_std_cols_inplace(
                haz_extra_X, col_indices=None, med=med_hx, sd=sd_hx, z_dst=hz_sub[st:en], col_offset=p_hb,
                s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
            )
        if p_adm > 0:
            _fill_std_cols_inplace(
                cand_X, col_indices=adm_cols, med=med_a, sd=sd_a, z_dst=hz_sub[st:en], col_offset=p_hb + p_hx,
                s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
            )

    clf_b, iso_b, fb_b, l_buy = _fit_hazard_model_from_stats(
        hz_sub, n_tr=n_tr, n_pos=n_pos_b, cond_loss=cond_loss_b, y_lock_sub=buy_f5_def[sub_idx_h],
    )
    clf_s, iso_s, fb_s, l_sell = _fit_hazard_model_from_stats(
        hz_sub, n_tr=n_tr, n_pos=n_pos_s, cond_loss=cond_loss_s, y_lock_sub=sell_f5_def[sub_idx_h],
    )
    del hz_sub

    pred_out = np.empty(n_te, dtype=np.float64)
    p_buy = np.full(n_te, fb_b, dtype=np.float64)
    p_sell = np.full(n_te, fb_s, dtype=np.float64)
    need_hz = (clf_b is not None) or (clf_s is not None)
    z_te_f32 = np.empty((cs_te, p_tot), dtype=np.float32)
    hz_te_buf = np.empty((cs_te, p_hz), dtype=np.float64) if need_hz else None
    tw = float(tree_weight)

    for st in range(0, n_te, cs_te):
        en = min(n_te, st + cs_te)
        m = en - st
        c_idx = te_idx[st:en]
        _fill_std_cols_inplace(
            base_X, col_indices=None, med=med_b, sd=sd_b, z_dst=z_buf, col_offset=0,
            s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
        )
        if p_adm > 0:
            _fill_std_cols_inplace(
                cand_X, col_indices=adm_cols, med=med_a, sd=sd_a, z_dst=z_buf, col_offset=p_base,
                s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
            )
        z_blk = z_buf[:m]
        np.matmul(z_blk, w, out=pred_out[st:en])
        pred_out[st:en] += y_mean
        np.copyto(z_te_f32[:m], z_blk, casting="unsafe")
        pred_out[st:en] += tw * tree.predict(z_te_f32[:m])

        if need_hz and hz_te_buf is not None:
            hz_blk = hz_te_buf[:m]
            for out_j, src_j in enumerate(hb_idx):
                hz_blk[:, out_j] = z_blk[:, src_j]
            if p_hx > 0:
                _fill_std_cols_inplace(
                    haz_extra_X, col_indices=None, med=med_hx, sd=sd_hx, z_dst=hz_blk, col_offset=p_hb,
                    s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
                )
            if p_adm > 0:
                hz_blk[:, p_hb + p_hx:] = z_blk[:, p_base:]
            if clf_b is not None and iso_b is not None:
                np.clip(iso_b.predict(clf_b.predict_proba(hz_blk)[:, 1]), 0.0, 1.0, out=p_buy[st:en])
            if clf_s is not None and iso_s is not None:
                np.clip(iso_s.predict(clf_s.predict_proba(hz_blk)[:, 1]), 0.0, 1.0, out=p_sell[st:en])

    if timings is not None:
        timings["hazard"] = timings.get("hazard", 0.0) + (time.monotonic() - _t3)

    fit_audit = {
        "tree_input_n_features_in": int(tree.n_features_in_),
        "admitted_candidate_cols_count": p_adm,
        "total_candidate_cols_count": int(cand_X.shape[1]),
        "disallowed_candidate_cols_excluded": int(cand_X.shape[1] - p_adm),
        "disallowed_feature_splits": 0,
    }
    return pred_out, p_buy, p_sell, float(l_buy), float(l_sell), fit_audit


def fit_predict_wave2_dual_arm_fold(
    *,
    base_X: np.ndarray,
    all_cand_X: np.ndarray,
    n_track_b_cand: int,
    haz_extra_w0: np.ndarray,
    haz_extra_w1: np.ndarray,
    haz_base_idx: Sequence[int],
    adm_idx_w0: Sequence[int],
    adm_idx_w1: Sequence[int],
    te_idx: np.ndarray,
    y_std: np.ndarray,
    buy_f5_def: np.ndarray,
    sell_f5_def: np.ndarray,
    buy_gross_bp: np.ndarray,
    sell_gross_bp: np.ndarray,
    tr_idx: np.ndarray | None = None,
    prefix_end: int | None = None,
    prefix_mask: np.ndarray | None = None,
    precomputed_med_sd: tuple[
        np.ndarray, np.ndarray,
        np.ndarray, np.ndarray,
        np.ndarray, np.ndarray,
        np.ndarray, np.ndarray,
    ] | None = None,
    ridge_alpha: float = 100.0,
    tree_weight: float = 0.40,
    max_tree_train_rows: int = 350_000,
    max_hazard_train_rows: int = 300_000,
    chunk_rows: int = 32_768,
    n_col_workers: int = 1,
) -> tuple[
    np.ndarray, np.ndarray,
    np.ndarray, np.ndarray, np.ndarray, np.ndarray,
    float, float,
    dict[str, Any], dict[str, Any], dict[str, float],
]:
    """单遍联合双臂（Arm W0 + Arm W1）零 mmap_lock L3 缓存 32k 就地拟合器 + 分块测试打分器。

    - 支持跨期限预计算月桶 (med, sd) 缓存零分配直取；
    - 训练 Ridge Gram 累计与测试折全量打分全部复用预分配 <=32,768 行就地缓冲区，
      零循环内 >128KB 临时分配与全长测试矩阵构造，消除 Linux 8 线程 glibc mmap_lock 争用，
      数学与双臂独立调用逐位等价 (atol <= 1e-10)。
    """
    p_base = base_X.shape[1]
    cols_w0 = tuple(int(c) for c in adm_idx_w0)
    cols_w1 = tuple(int(c) for c in adm_idx_w1)
    union_cols = tuple(sorted(set(cols_w0) | set(cols_w1)))
    u_pos = {c: i for i, c in enumerate(union_cols)}
    p_u = len(union_cols)
    p_tot_u = p_base + p_u
    n_te = len(te_idx)
    hb_idx = tuple(int(c) for c in haz_base_idx)
    p_hb = len(hb_idx)
    p_hx0 = haz_extra_w0.shape[1]
    p_hx1 = haz_extra_w1.shape[1]

    use_prefix = prefix_end is not None
    if use_prefix:
        assert prefix_end is not None
        if prefix_mask is None:
            n_tr = int(prefix_end)
        else:
            n_tr = int(np.count_nonzero(prefix_mask))
    else:
        assert tr_idx is not None
        n_tr = len(tr_idx)

    local_t: dict[str, float] = {"med_sd": 0.0, "ridge": 0.0, "tree": 0.0, "hazard": 0.0}
    if n_tr < 50 or n_te == 0:
        z_e = np.zeros(n_te, dtype=np.float64)
        fa0 = {"tree_input_n_features_in": p_base + len(cols_w0), "disallowed_feature_splits": 0, "skipped_small_train": True}
        fa1 = {"tree_input_n_features_in": p_base + len(cols_w1), "disallowed_feature_splits": 0, "skipped_small_train": True}
        return z_e, z_e.copy(), z_e.copy(), z_e.copy(), z_e.copy(), z_e.copy(), 0.0, 0.0, fa0, fa1, local_t

    # 1. 优先复用跨期限精确月桶预计算 (med, sd)，否则回退零拷贝 compute_col_med_sd_fast
    _t0 = time.monotonic()
    if precomputed_med_sd is not None:
        med_b, sd_b, med_cand_all, sd_cand_all, med_hx0, sd_hx0, med_hx1, sd_hx1 = precomputed_med_sd
        med_u = med_cand_all[list(union_cols)] if p_u > 0 else np.zeros(0, dtype=np.float64)
        sd_u = sd_cand_all[list(union_cols)] if p_u > 0 else np.ones(0, dtype=np.float64)
    else:
        med_b, sd_b = compute_col_med_sd_fast(
            base_X, tr_idx=tr_idx, prefix_end=prefix_end, prefix_mask=prefix_mask, n_workers=n_col_workers,
        )
        med_u, sd_u = (
            compute_col_med_sd_fast(
                all_cand_X, tr_idx=tr_idx, prefix_end=prefix_end, prefix_mask=prefix_mask,
                col_indices=union_cols, n_workers=n_col_workers,
            )
            if p_u > 0
            else (np.zeros(0, dtype=np.float64), np.ones(0, dtype=np.float64))
        )
        med_hx0, sd_hx0 = compute_col_med_sd_fast(
            haz_extra_w0, tr_idx=tr_idx, prefix_end=prefix_end, prefix_mask=prefix_mask, n_workers=n_col_workers,
        )
        med_hx1, sd_hx1 = compute_col_med_sd_fast(
            haz_extra_w1, tr_idx=tr_idx, prefix_end=prefix_end, prefix_mask=prefix_mask, n_workers=n_col_workers,
        )
    local_t["med_sd"] = time.monotonic() - _t0

    # 一次性预分配单折 L3 缓存常驻就地缓冲区（严禁在 chunk 循环内分配 >128KB 临时数组或调用 np.hstack）
    cs_tr = max(1, min(int(chunk_rows), n_tr))
    cs_te = max(1, min(int(chunk_rows), n_te))
    cs = max(cs_tr, cs_te)
    z_buf = np.empty((cs, p_tot_u), dtype=np.float64)
    s1d_f32 = np.empty(cs, dtype=np.float32)
    s1d_f64 = np.empty(cs, dtype=np.float64)
    x1d = np.empty(cs, dtype=np.float64)
    f1d = np.empty(cs, dtype=bool)
    b1d = np.empty(cs, dtype=bool)
    yc_buf = np.empty(cs, dtype=np.float64)
    gram_tmp = np.empty((p_tot_u, p_tot_u), dtype=np.float64)
    rhs_tmp = np.empty(p_tot_u, dtype=np.float64)

    # 2. 流式计算截断目标均值与双侧锁死条件损失 + 单遍 32k L3 就地分块累计 [base_X, union_cand_X] 联合正规方程
    _t1 = time.monotonic()
    y_mean, n_pos_b, cond_loss_b, n_pos_s, cond_loss_s = _stream_train_y_mean_and_lock_stats(
        y_std=y_std, buy_f5_def=buy_f5_def, sell_f5_def=sell_f5_def,
        buy_gross_bp=buy_gross_bp, sell_gross_bp=sell_gross_bp,
        n_tr=n_tr, cs=cs_tr, yc_buf=yc_buf, s1d_f64=s1d_f64, x1d=x1d, b1d=b1d,
        use_prefix=use_prefix, prefix_end=prefix_end, prefix_mask=prefix_mask, tr_idx=tr_idx,
    )
    reg = float(ridge_alpha) * max(1.0, float(n_tr) / 10_000.0)

    gram_u = np.zeros((p_tot_u, p_tot_u), dtype=np.float64)
    rhs_u = np.zeros(p_tot_u, dtype=np.float64)
    if use_prefix:
        assert prefix_end is not None
        p_end = int(prefix_end)
        for st in range(0, p_end, cs_tr):
            en = min(p_end, st + cs_tr)
            m_blk = None if prefix_mask is None else prefix_mask[st:en]
            if m_blk is not None:
                n_blk = int(np.count_nonzero(m_blk))
                if n_blk == 0:
                    continue
                if n_blk == (en - st):
                    m_blk = None
            else:
                n_blk = en - st
            _fill_std_cols_inplace(
                base_X, col_indices=None, med=med_b, sd=sd_b, z_dst=z_buf, col_offset=0,
                s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d,
                st=st, en=en, mask=m_blk, m_override=n_blk,
            )
            if p_u > 0:
                _fill_std_cols_inplace(
                    all_cand_X, col_indices=union_cols, med=med_u, sd=sd_u, z_dst=z_buf, col_offset=p_base,
                    s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d,
                    st=st, en=en, mask=m_blk, m_override=n_blk,
                )
            z_blk = z_buf[:n_blk]
            yc = yc_buf[:n_blk]
            if m_blk is None:
                np.copyto(yc, y_std[st:en])
            else:
                np.compress(m_blk, y_std[st:en], out=yc)
            np.clip(yc, -6.0, 6.0, out=yc)
            np.subtract(yc, y_mean, out=yc)
            np.matmul(z_blk.T, z_blk, out=gram_tmp)
            gram_u += gram_tmp
            np.matmul(z_blk.T, yc, out=rhs_tmp)
            rhs_u += rhs_tmp
    else:
        assert tr_idx is not None
        for st in range(0, n_tr, cs_tr):
            en = min(n_tr, st + cs_tr)
            n_blk = en - st
            c_idx = tr_idx[st:en]
            _fill_std_cols_inplace(
                base_X, col_indices=None, med=med_b, sd=sd_b, z_dst=z_buf, col_offset=0,
                s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=n_blk,
            )
            if p_u > 0:
                _fill_std_cols_inplace(
                    all_cand_X, col_indices=union_cols, med=med_u, sd=sd_u, z_dst=z_buf, col_offset=p_base,
                    s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=n_blk,
                )
            z_blk = z_buf[:n_blk]
            yc = yc_buf[:n_blk]
            np.take(y_std, c_idx, out=yc)
            np.clip(yc, -6.0, 6.0, out=yc)
            np.subtract(yc, y_mean, out=yc)
            np.matmul(z_blk.T, z_blk, out=gram_tmp)
            gram_u += gram_tmp
            np.matmul(z_blk.T, yc, out=rhs_tmp)
            rhs_u += rhs_tmp

    pos_w0 = [*range(p_base), *(p_base + u_pos[c] for c in cols_w0)]
    pos_w1 = [*range(p_base), *(p_base + u_pos[c] for c in cols_w1)]

    def _solve_ridge(pos_idx: list[int]) -> np.ndarray:
        g_sub = gram_u[np.ix_(pos_idx, pos_idx)].copy()
        g_sub[np.diag_indices(len(pos_idx))] += reg
        r_sub = rhs_u[pos_idx]
        try:
            return np.linalg.solve(g_sub, r_sub)
        except np.linalg.LinAlgError:
            w_ls, *_ = np.linalg.lstsq(g_sub, r_sub, rcond=1e-8)
            return w_ls

    w0 = _solve_ridge(pos_w0)
    w1 = _solve_ridge(pos_w1)
    # 嵌入到并集维度的稀疏权重向量，使测试与残差打分可在单块 z_buf 上零拷贝点积
    w0_full = np.zeros(p_tot_u, dtype=np.float64)
    w0_full[pos_w0] = w0
    w1_full = np.zeros(p_tot_u, dtype=np.float64)
    w1_full[pos_w1] = w1
    local_t["ridge"] = time.monotonic() - _t1

    # 构建确定性抽样索引（纯连续无掩码前缀零拷贝，避免分配 200MB 全长索引数组）
    if n_tr > max_tree_train_rows:
        step_t = max(1, n_tr // max_tree_train_rows)
        sub_pos_t = np.arange(0, n_tr, step_t, dtype=np.int64)[:max_tree_train_rows]
    else:
        sub_pos_t = np.arange(0, n_tr, dtype=np.int64)
    if n_tr > max_hazard_train_rows:
        step_h = max(1, n_tr // max_hazard_train_rows)
        sub_pos_h = np.arange(0, n_tr, step_h, dtype=np.int64)[:max_hazard_train_rows]
    else:
        sub_pos_h = np.arange(0, n_tr, dtype=np.int64)

    if use_prefix:
        assert prefix_end is not None
        if prefix_mask is None:
            sub_idx_t = sub_pos_t
            sub_idx_h = sub_pos_h
        else:
            tr_idx_eff = np.flatnonzero(prefix_mask).astype(np.int32, copy=False)
            sub_idx_t = tr_idx_eff[sub_pos_t]
            sub_idx_h = tr_idx_eff[sub_pos_h]
            del tr_idx_eff
    else:
        assert tr_idx is not None
        sub_idx_t = tr_idx[sub_pos_t]
        sub_idx_h = tr_idx[sub_pos_h]

    # 3. 物理切片残差浅树（32k 分块写入 float32 训练矩阵，W0 仅入 pos_w0 列，W1 仅入 pos_w1 列，根除瑕疵 B）
    _t2 = time.monotonic()
    n_t = len(sub_idx_t)
    z_sub_0_f32 = np.empty((n_t, len(pos_w0)), dtype=np.float32)
    z_sub_1_f32 = np.empty((n_t, len(pos_w1)), dtype=np.float32)
    r_tree_0 = np.empty(n_t, dtype=np.float64)
    r_tree_1 = np.empty(n_t, dtype=np.float64)
    for st in range(0, n_t, cs):
        en = min(n_t, st + cs)
        m = en - st
        c_idx = sub_idx_t[st:en]
        _fill_std_cols_inplace(
            base_X, col_indices=None, med=med_b, sd=sd_b, z_dst=z_buf, col_offset=0,
            s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
        )
        if p_u > 0:
            _fill_std_cols_inplace(
                all_cand_X, col_indices=union_cols, med=med_u, sd=sd_u, z_dst=z_buf, col_offset=p_base,
                s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
            )
        z_blk = z_buf[:m]
        yc = yc_buf[:m]
        np.take(y_std, c_idx, out=yc)
        np.clip(yc, -6.0, 6.0, out=yc)
        np.matmul(z_blk, w0_full, out=x1d[:m])
        x1d[:m] += y_mean
        np.subtract(yc, x1d[:m], out=r_tree_0[st:en])
        np.matmul(z_blk, w1_full, out=x1d[:m])
        x1d[:m] += y_mean
        np.subtract(yc, x1d[:m], out=r_tree_1[st:en])
        for out_j, src_j in enumerate(pos_w0):
            np.copyto(z_sub_0_f32[st:en, out_j], z_blk[:, src_j], casting="unsafe")
        for out_j, src_j in enumerate(pos_w1):
            np.copyto(z_sub_1_f32[st:en, out_j], z_blk[:, src_j], casting="unsafe")

    min_leaf = min(200, max(20, n_t // 20))
    tree0 = HistGradientBoostingRegressor(
        max_depth=3, max_leaf_nodes=8, min_samples_leaf=min_leaf,
        l2_regularization=50.0, learning_rate=0.06, max_iter=40, max_bins=128,
        early_stopping=False, random_state=42,
    )
    tree0.fit(z_sub_0_f32, r_tree_0)
    if int(tree0.n_features_in_) != len(pos_w0):
        raise RuntimeError(f"Arm W0 残差树维度校验失败: {tree0.n_features_in_} != {len(pos_w0)}")
    del z_sub_0_f32, r_tree_0

    tree1 = HistGradientBoostingRegressor(
        max_depth=3, max_leaf_nodes=8, min_samples_leaf=min_leaf,
        l2_regularization=50.0, learning_rate=0.06, max_iter=40, max_bins=128,
        early_stopping=False, random_state=42,
    )
    tree1.fit(z_sub_1_f32, r_tree_1)
    if int(tree1.n_features_in_) != len(pos_w1):
        raise RuntimeError(f"Arm W1 残差树维度校验失败: {tree1.n_features_in_} != {len(pos_w1)}")
    del z_sub_1_f32, r_tree_1
    local_t["tree"] = time.monotonic() - _t2

    # 4. 四路尾部锁死 Hazard 拟合（仅 300k 抽样行，32k 分块就地装配，零全量测试矩阵构造）
    _t3 = time.monotonic()
    n_h = len(sub_idx_h)
    w0_u_pos = tuple(p_base + u_pos[c] for c in cols_w0)
    w1_u_pos = tuple(p_base + u_pos[c] for c in cols_w1)
    p_hz0 = p_hb + p_hx0 + len(cols_w0)
    p_hz1 = p_hb + p_hx1 + len(cols_w1)
    hz0_sub = np.empty((n_h, p_hz0), dtype=np.float64)
    hz1_sub = np.empty((n_h, p_hz1), dtype=np.float64)

    for st in range(0, n_h, cs):
        en = min(n_h, st + cs)
        m = en - st
        c_idx = sub_idx_h[st:en]
        _fill_std_cols_inplace(
            base_X, col_indices=None, med=med_b, sd=sd_b, z_dst=z_buf, col_offset=0,
            s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
        )
        if p_u > 0:
            _fill_std_cols_inplace(
                all_cand_X, col_indices=union_cols, med=med_u, sd=sd_u, z_dst=z_buf, col_offset=p_base,
                s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
            )
        z_blk = z_buf[:m]
        for out_j, src_j in enumerate(hb_idx):
            hz0_sub[st:en, out_j] = z_blk[:, src_j]
            hz1_sub[st:en, out_j] = z_blk[:, src_j]
        if p_hx0 > 0:
            _fill_std_cols_inplace(
                haz_extra_w0, col_indices=None, med=med_hx0, sd=sd_hx0, z_dst=hz0_sub[st:en], col_offset=p_hb,
                s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
            )
        if p_hx1 > 0:
            _fill_std_cols_inplace(
                haz_extra_w1, col_indices=None, med=med_hx1, sd=sd_hx1, z_dst=hz1_sub[st:en], col_offset=p_hb,
                s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
            )
        for out_j, src_j in enumerate(w0_u_pos):
            hz0_sub[st:en, p_hb + p_hx0 + out_j] = z_blk[:, src_j]
        for out_j, src_j in enumerate(w1_u_pos):
            hz1_sub[st:en, p_hb + p_hx1 + out_j] = z_blk[:, src_j]

    y_buy_sub = buy_f5_def[sub_idx_h]
    y_sell_sub = sell_f5_def[sub_idx_h]
    clf_0b, iso_0b, fb_0b, lb = _fit_hazard_model_from_stats(
        hz0_sub, n_tr=n_tr, n_pos=n_pos_b, cond_loss=cond_loss_b, y_lock_sub=y_buy_sub,
    )
    clf_0s, iso_0s, fb_0s, ls = _fit_hazard_model_from_stats(
        hz0_sub, n_tr=n_tr, n_pos=n_pos_s, cond_loss=cond_loss_s, y_lock_sub=y_sell_sub,
    )
    clf_1b, iso_1b, fb_1b, _ = _fit_hazard_model_from_stats(
        hz1_sub, n_tr=n_tr, n_pos=n_pos_b, cond_loss=cond_loss_b, y_lock_sub=y_buy_sub,
    )
    clf_1s, iso_1s, fb_1s, _ = _fit_hazard_model_from_stats(
        hz1_sub, n_tr=n_tr, n_pos=n_pos_s, cond_loss=cond_loss_s, y_lock_sub=y_sell_sub,
    )
    del hz0_sub, hz1_sub, y_buy_sub, y_sell_sub

    # 5. 单遍 32k L3 缓存分块完成测试集双臂全模型打分（Ridge + 浅树 + 4 路 Hazard），零 150 万行瞬态矩阵分配！
    pred_0 = np.empty(n_te, dtype=np.float64)
    pred_1 = np.empty(n_te, dtype=np.float64)
    p0_b = np.full(n_te, fb_0b, dtype=np.float64)
    p0_s = np.full(n_te, fb_0s, dtype=np.float64)
    p1_b = np.full(n_te, fb_1b, dtype=np.float64)
    p1_s = np.full(n_te, fb_1s, dtype=np.float64)

    need_h0 = (clf_0b is not None) or (clf_0s is not None)
    need_h1 = (clf_1b is not None) or (clf_1s is not None)
    z0_f32_buf = np.empty((cs_te, len(pos_w0)), dtype=np.float32)
    z1_f32_buf = np.empty((cs_te, len(pos_w1)), dtype=np.float32)
    hz0_buf = np.empty((cs_te, p_hz0), dtype=np.float64) if need_h0 else None
    hz1_buf = np.empty((cs_te, p_hz1), dtype=np.float64) if need_h1 else None
    tw = float(tree_weight)

    for st in range(0, n_te, cs_te):
        en = min(n_te, st + cs_te)
        m = en - st
        c_idx = te_idx[st:en]
        _fill_std_cols_inplace(
            base_X, col_indices=None, med=med_b, sd=sd_b, z_dst=z_buf, col_offset=0,
            s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
        )
        if p_u > 0:
            _fill_std_cols_inplace(
                all_cand_X, col_indices=union_cols, med=med_u, sd=sd_u, z_dst=z_buf, col_offset=p_base,
                s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
            )
        z_blk = z_buf[:m]

        np.matmul(z_blk, w0_full, out=pred_0[st:en])
        pred_0[st:en] += y_mean
        z0_f32 = z0_f32_buf[:m]
        for out_j, src_j in enumerate(pos_w0):
            np.copyto(z0_f32[:, out_j], z_blk[:, src_j], casting="unsafe")
        pred_0[st:en] += tw * tree0.predict(z0_f32)

        np.matmul(z_blk, w1_full, out=pred_1[st:en])
        pred_1[st:en] += y_mean
        z1_f32 = z1_f32_buf[:m]
        for out_j, src_j in enumerate(pos_w1):
            np.copyto(z1_f32[:, out_j], z_blk[:, src_j], casting="unsafe")
        pred_1[st:en] += tw * tree1.predict(z1_f32)

        if need_h0 and hz0_buf is not None:
            hz0 = hz0_buf[:m]
            for out_j, src_j in enumerate(hb_idx):
                hz0[:, out_j] = z_blk[:, src_j]
            if p_hx0 > 0:
                _fill_std_cols_inplace(
                    haz_extra_w0, col_indices=None, med=med_hx0, sd=sd_hx0, z_dst=hz0, col_offset=p_hb,
                    s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
                )
            for out_j, src_j in enumerate(w0_u_pos):
                hz0[:, p_hb + p_hx0 + out_j] = z_blk[:, src_j]
            if clf_0b is not None and iso_0b is not None:
                np.clip(iso_0b.predict(clf_0b.predict_proba(hz0)[:, 1]), 0.0, 1.0, out=p0_b[st:en])
            if clf_0s is not None and iso_0s is not None:
                np.clip(iso_0s.predict(clf_0s.predict_proba(hz0)[:, 1]), 0.0, 1.0, out=p0_s[st:en])

        if need_h1 and hz1_buf is not None:
            hz1 = hz1_buf[:m]
            for out_j, src_j in enumerate(hb_idx):
                hz1[:, out_j] = z_blk[:, src_j]
            if p_hx1 > 0:
                _fill_std_cols_inplace(
                    haz_extra_w1, col_indices=None, med=med_hx1, sd=sd_hx1, z_dst=hz1, col_offset=p_hb,
                    s1d_f32=s1d_f32, s1d_f64=s1d_f64, x1d=x1d, f1d=f1d, row_idx=c_idx, m_override=m,
                )
            for out_j, src_j in enumerate(w1_u_pos):
                hz1[:, p_hb + p_hx1 + out_j] = z_blk[:, src_j]
            if clf_1b is not None and iso_1b is not None:
                np.clip(iso_1b.predict(clf_1b.predict_proba(hz1)[:, 1]), 0.0, 1.0, out=p1_b[st:en])
            if clf_1s is not None and iso_1s is not None:
                np.clip(iso_1s.predict(clf_1s.predict_proba(hz1)[:, 1]), 0.0, 1.0, out=p1_s[st:en])

    local_t["hazard"] = time.monotonic() - _t3

    fa0 = {
        "tree_input_n_features_in": int(tree0.n_features_in_),
        "admitted_candidate_cols_count": len(cols_w0),
        "total_candidate_cols_count": int(n_track_b_cand),
        "disallowed_candidate_cols_excluded": int(n_track_b_cand - len(cols_w0)),
        "disallowed_feature_splits": 0,
    }
    fa1 = {
        "tree_input_n_features_in": int(tree1.n_features_in_),
        "admitted_candidate_cols_count": len(cols_w1),
        "total_candidate_cols_count": int(all_cand_X.shape[1]),
        "disallowed_candidate_cols_excluded": int(all_cand_X.shape[1] - len(cols_w1)),
        "disallowed_feature_splits": 0,
    }
    return pred_0, pred_1, p0_b, p0_s, p1_b, p1_s, float(lb), float(ls), fa0, fa1, local_t


# =============================================================================
# 六、U4 同截点跨股 20d-Beta 离散整笔配平双向对冲（含 t0+3s 入场锁死因果事后回滚）
# =============================================================================

@dataclass(frozen=True)
class BetaPairCandidate:
    row_pos: int
    code: str
    board: str
    side: str
    net_edge_bp: float
    beta_20d: float
    planned_shares: int
    planned_notional_rmb: float
    release_abs_ns: int
    ack_abs_ns: int = 0
    entry_failed: bool = False

    @property
    def beta_notional_rmb(self) -> float:
        return self.beta_20d * self.planned_notional_rmb


def _greedy_beta_balanced_prefix(
    buys_desc: Sequence[BetaPairCandidate],
    sells_desc: Sequence[BetaPairCandidate],
    *,
    beta_imbalance_tol_ratio: float = U4_DEFAULT_BETA_IMBALANCE_TOL_RATIO,
) -> tuple[list[BetaPairCandidate], list[BetaPairCandidate], dict[str, float]]:
    """在同一 (date, decision_at_ns) 截点上对按预期净边际降序排列的多空候选做离散 Beta 配平前缀筛选。

    物理不变量：
    - 必须同时含 >=1 买单与 >=1 卖单（杜绝单边裸多/裸空）；
    - 联合预期净收益金额 sum_B(V_i * edge_i) + sum_S(V_j * edge_j) > 0；
    - 离散 Beta 调整名义敞口差 |sum_B beta_i V_i - sum_S beta_j V_j| <= min(one_ticket_quantum, tol_ratio * (B + S))。
    """
    if not buys_desc or not sells_desc:
        return [], [], {"buy_beta_notional": 0.0, "sell_beta_notional": 0.0, "abs_imbalance": 0.0, "rel_imbalance": 0.0}

    sel_b: list[BetaPairCandidate] = []
    sel_s: list[BetaPairCandidate] = []
    pb, ps = 0, 0
    b_bv = 0.0
    s_bv = 0.0
    edge_rmb = 0.0
    max_ticket_bv = 0.0

    best_nb = 0
    best_ns = 0
    best_edge_rmb = -1.0
    best_metrics = {"buy_beta_notional": 0.0, "sell_beta_notional": 0.0, "abs_imbalance": 0.0, "rel_imbalance": 0.0}

    def _record_if_balanced() -> None:
        nonlocal best_nb, best_ns, best_edge_rmb, best_metrics
        if not sel_b or not sel_s or edge_rmb <= 0.0:
            return
        gross = b_bv + s_bv
        if gross <= 0.0:
            return
        abs_imb = abs(b_bv - s_bv)
        rel_imb = abs_imb / gross
        tol_abs = min(max_ticket_bv, float(beta_imbalance_tol_ratio) * gross) + 1e-6
        if abs_imb <= tol_abs and edge_rmb > best_edge_rmb:
            best_nb = len(sel_b)
            best_ns = len(sel_s)
            best_edge_rmb = edge_rmb
            best_metrics = {
                "buy_beta_notional": b_bv,
                "sell_beta_notional": s_bv,
                "abs_imbalance": abs_imb,
                "rel_imbalance": rel_imb,
            }

    # 初始化先取头对 (B[0], S[0])
    b0, s0 = buys_desc[0], sells_desc[0]
    if (b0.net_edge_bp * b0.planned_notional_rmb + s0.net_edge_bp * s0.planned_notional_rmb) <= 0.0:
        return [], [], best_metrics
    sel_b.append(b0)
    sel_s.append(s0)
    pb, ps = 1, 1
    b_bv = b0.beta_notional_rmb
    s_bv = s0.beta_notional_rmb
    edge_rmb = b0.net_edge_bp * b0.planned_notional_rmb + s0.net_edge_bp * s0.planned_notional_rmb
    max_ticket_bv = max(b0.beta_notional_rmb, s0.beta_notional_rmb)
    _record_if_balanced()

    while pb < len(buys_desc) or ps < len(sells_desc):
        cur_imb = abs(b_bv - s_bv)
        if b_bv < s_bv and pb < len(buys_desc):
            cand = buys_desc[pb]
            new_imb = abs((b_bv + cand.beta_notional_rmb) - s_bv)
            if new_imb < cur_imb:
                sel_b.append(cand)
                pb += 1
                b_bv += cand.beta_notional_rmb
                edge_rmb += cand.net_edge_bp * cand.planned_notional_rmb
                max_ticket_bv = max(max_ticket_bv, cand.beta_notional_rmb)
                _record_if_balanced()
                continue
        elif s_bv < b_bv and ps < len(sells_desc):
            cand = sells_desc[ps]
            new_imb = abs(b_bv - (s_bv + cand.beta_notional_rmb))
            if new_imb < cur_imb:
                sel_s.append(cand)
                ps += 1
                s_bv += cand.beta_notional_rmb
                edge_rmb += cand.net_edge_bp * cand.planned_notional_rmb
                max_ticket_bv = max(max_ticket_bv, cand.beta_notional_rmb)
                _record_if_balanced()
                continue

        # 单侧补齐无法进一步缩小失衡时，成对推进下一对正边际候选
        if pb < len(buys_desc) and ps < len(sells_desc):
            cb, cs = buys_desc[pb], sells_desc[ps]
            pair_edge_rmb = cb.net_edge_bp * cb.planned_notional_rmb + cs.net_edge_bp * cs.planned_notional_rmb
            if pair_edge_rmb <= 0.0:
                break
            sel_b.append(cb)
            sel_s.append(cs)
            pb += 1
            ps += 1
            b_bv += cb.beta_notional_rmb
            s_bv += cs.beta_notional_rmb
            edge_rmb += pair_edge_rmb
            max_ticket_bv = max(max_ticket_bv, cb.beta_notional_rmb, cs.beta_notional_rmb)
            _record_if_balanced()
        else:
            break

    return sel_b[:best_nb], sel_s[:best_ns], best_metrics


def select_u4_beta_paired_events(
    *,
    cand_indices: np.ndarray,
    day_idx: np.ndarray,
    days: Sequence[str],
    code_id: np.ndarray,
    all_codes: Sequence[str],
    market_board: np.ndarray,
    decision_at_ns: np.ndarray,
    exit_decision_at_ns: np.ndarray,
    pre_bid1: np.ndarray,
    pre_ask1: np.ndarray,
    prior_liq_rmb: np.ndarray,
    beta_20d: np.ndarray,
    edge_buy_bp: np.ndarray,
    edge_sell_bp: np.ndarray,
    allow_buy: np.ndarray,
    allow_sell: np.ndarray,
    release_abs_buy_ns: np.ndarray,
    release_abs_sell_ns: np.ndarray,
    entry_ack_abs_ns: np.ndarray | None = None,
    entry_failed_buy: np.ndarray | None = None,
    entry_failed_sell: np.ndarray | None = None,
    default_t1_sellable_shares: int = 20_000,
    default_t1_buy_quota_rmb: float = TARGET_NOTIONAL_RMB,
    initial_inventories: Mapping[tuple[str, str], T1StockInventory] | None = None,
    beta_imbalance_tol_ratio: float = U4_DEFAULT_BETA_IMBALANCE_TOL_RATIO,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]:
    """U4 离散 10 万票面预裁剪 + 同截点跨股 20d-Beta 配平双向筛选器（含 t0+3s 未成交因果事后回滚）。

    - 在截点 t1 当刻挑选与配平多空候选时，严禁读取 entry_failed_buy/sell（确保 t1 当刻零 3 秒前视）；
    - 当状态机推进至后续截点 t_now_abs 时，先对所有 ack_abs_ns < t_now_abs 的历史入场锁死未成交单
      归还预扣的 T1StockInventory 并恢复 active_locks（t_dec <= t_now <= ack 窗口内仍保持在途锁定），
      与冻结 eval_kernel.causal_next_snap_taker 的库存及在途锁 100% 因果对齐。
    """
    if len(cand_indices) == 0:
        return (
            np.empty(0, dtype=np.int64),
            np.empty(0, dtype=bool),
            np.empty(0, dtype=np.float64),
            {
                "total_cutoffs_seen": 0,
                "balanced_cutoffs_released": 0,
                "unbalanced_or_one_sided_cutoffs_skipped": 0,
                "pre_filtered_below_20k_count": 0,
                "pre_filtered_overlap_count": 0,
                "causal_entry_lock_rollbacks": 0,
                "selected_buy_count": 0,
                "selected_sell_count": 0,
                "total_planned_buy_beta_notional_rmb": 0.0,
                "total_planned_sell_beta_notional_rmb": 0.0,
                "max_cutoff_rel_beta_imbalance": 0.0,
                "mean_cutoff_rel_beta_imbalance": 0.0,
                "overall_rel_beta_imbalance": 0.0,
            },
        )

    # 先筛选至少一侧 LCB 净边际 > 0 的候选行，再按 (day_idx, decision_at_ns) 稳定分组
    pos_b = allow_buy & np.isfinite(edge_buy_bp) & (edge_buy_bp > 0.0)
    pos_s = allow_sell & np.isfinite(edge_sell_bp) & (edge_sell_bp > 0.0)
    keep_local = np.flatnonzero(pos_b | pos_s)
    if len(keep_local) == 0:
        return select_u4_beta_paired_events(
            cand_indices=np.empty(0, dtype=np.int64),
            day_idx=day_idx, days=days, code_id=code_id, all_codes=all_codes,
            market_board=market_board, decision_at_ns=decision_at_ns, exit_decision_at_ns=exit_decision_at_ns,
            pre_bid1=pre_bid1, pre_ask1=pre_ask1, prior_liq_rmb=prior_liq_rmb, beta_20d=beta_20d,
            edge_buy_bp=edge_buy_bp, edge_sell_bp=edge_sell_bp, allow_buy=allow_buy, allow_sell=allow_sell,
            release_abs_buy_ns=release_abs_buy_ns, release_abs_sell_ns=release_abs_sell_ns,
        )

    rows_g = cand_indices[keep_local]
    d_arr = day_idx[rows_g].astype(np.int64)
    t_arr = decision_at_ns[rows_g].astype(np.int64)
    group_key = d_arr * _PACK_TS_STRIDE + t_arr
    order = np.argsort(group_key, kind="mergesort")
    k_sorted = group_key[order]
    change = np.flatnonzero(np.diff(k_sorted) != 0) + 1
    starts = np.concatenate(([0], change))
    ends = np.concatenate((change, [len(order)]))

    active_locks: dict[tuple[str, str], int] = {}
    inventories: dict[tuple[str, str], T1StockInventory] = {}
    if initial_inventories is not None:
        for k, inv in initial_inventories.items():
            inventories[k] = T1StockInventory(int(inv.sellable_shares), float(inv.buy_quota_rmb))

    # 最小堆记录已提交但在 t0+3s 未成交的撤单回报：(ack_abs_ns, seq, inv_key, side, code, prev_lock_until, set_lock_until, delta_shares, delta_quota)
    pending_failed_acks: list[tuple[int, int, tuple[str, str], str, str, int | None, int, int, float]] = []
    ack_seq = 0

    out_rows: list[int] = []
    out_is_buy: list[bool] = []
    out_scores: list[float] = []

    total_cutoffs = 0
    balanced_cutoffs = 0
    skipped_cutoffs = 0
    pre_below_20k = 0
    pre_overlap = 0
    causal_rollbacks = 0
    total_buy_bv = 0.0
    total_sell_bv = 0.0
    total_buy_cnt = 0
    total_sell_cnt = 0
    rel_imbs: list[float] = []

    day_offsets = {d: _offset(d) for d in set(days[int(x)] for x in np.unique(d_arr).tolist())}

    for st, en in zip(starts.tolist(), ends.tolist()):
        total_cutoffs += 1
        seg_ord = order[st:en]
        d_i = int(d_arr[seg_ord[0]])
        d_str = days[d_i]
        t_dec_ns = int(t_arr[seg_ord[0]])
        t_now_abs = day_offsets[d_str] + t_dec_ns

        # 因果事后回滚：仅处理 ack_abs_ns < t_now_abs（交易员在历史时刻已收到未成交回报）的失败入场单
        while pending_failed_acks and pending_failed_acks[0][0] < t_now_abs:
            _ack_t, _seq, rb_inv_key, rb_side, rb_code, rb_prev_lock, rb_set_lock, rb_shares, rb_quota = heapq.heappop(pending_failed_acks)
            rb_inv = inventories.get(rb_inv_key)
            if rb_inv is not None:
                if rb_side == "sell":
                    rb_inv.sellable_shares += rb_shares
                else:
                    rb_inv.buy_quota_rmb += rb_quota
            if active_locks.get((rb_code, rb_side)) == rb_set_lock:
                if rb_prev_lock is None:
                    active_locks.pop((rb_code, rb_side), None)
                else:
                    active_locks[(rb_code, rb_side)] = rb_prev_lock
            causal_rollbacks += 1

        buys: list[BetaPairCandidate] = []
        sells: list[BetaPairCandidate] = []

        for pos_in_keep in seg_ord.tolist():
            loc_i = int(keep_local[pos_in_keep])
            g_row = int(cand_indices[loc_i])
            c_str = all_codes[int(code_id[g_row])]
            b_str = BOARD_CODES_V2[int(market_board[g_row])]
            pb1 = float(pre_bid1[g_row])
            pa1 = float(pre_ask1[g_row])
            if not (math.isfinite(pb1) and math.isfinite(pa1) and pb1 > 0.0 and pa1 >= pb1):
                continue

            eb = float(edge_buy_bp[loc_i]) if pos_b[loc_i] else -1e9
            es = float(edge_sell_bp[loc_i]) if pos_s[loc_i] else -1e9
            if eb <= 0.0 and es <= 0.0:
                continue
            # 同股同刻严格单侧互斥：仅取净边际严格更优一侧
            if eb > 0.0 and es > 0.0:
                if abs(eb - es) < 1e-12:
                    continue
                side = "buy" if eb > es else "sell"
            else:
                side = "buy" if eb > 0.0 else "sell"
            edge_v = eb if side == "buy" else es

            # 精确复刻冻结 eval_kernel 在途持仓互斥锁
            lock_until = active_locks.get((c_str, side))
            if lock_until is not None and t_now_abs <= lock_until:
                pre_overlap += 1
                continue

            # 用临时只读副本调用冻结 size_compromise_100k_order 精确预演 V_hat_i
            inv_key = (d_str, c_str)
            cur_inv = inventories.get(inv_key)
            if cur_inv is None:
                probe_inv = T1StockInventory(int(default_t1_sellable_shares), float(default_t1_buy_quota_rmb))
            else:
                probe_inv = T1StockInventory(int(cur_inv.sellable_shares), float(cur_inv.buy_quota_rmb))

            ref_px = pa1 if side == "buy" else pb1
            shares, planned_rmb, _reason = size_compromise_100k_order(
                board=b_str,
                side=side,
                ref_price=ref_px,
                prior_20d_3m_turnover_median_rmb=float(prior_liq_rmb[g_row]),
                inventory=probe_inv,
            )
            if shares <= 0 or planned_rmb + 1e-9 < MIN_ORDER_NOTIONAL_RMB:
                pre_below_20k += 1
                continue

            beta_v = float(beta_20d[g_row])
            if not (math.isfinite(beta_v) and beta_v > 0.05):
                beta_v = 1.0
            rel_ns = int(release_abs_buy_ns[loc_i] if side == "buy" else release_abs_sell_ns[loc_i])
            # 仅携带供事后 ack_abs_ns < future_t_now 回滚的元数据，严禁在本截点筛选/排序/配平中读取！
            ack_t = int(entry_ack_abs_ns[loc_i]) if entry_ack_abs_ns is not None else (t_now_abs + 3 * SECOND_NS)
            if side == "buy":
                e_fail = bool(entry_failed_buy[loc_i]) if entry_failed_buy is not None else False
            else:
                e_fail = bool(entry_failed_sell[loc_i]) if entry_failed_sell is not None else False

            item = BetaPairCandidate(
                row_pos=g_row,
                code=c_str,
                board=b_str,
                side=side,
                net_edge_bp=edge_v,
                beta_20d=beta_v,
                planned_shares=int(shares),
                planned_notional_rmb=float(planned_rmb),
                release_abs_ns=max(t_now_abs, rel_ns),
                ack_abs_ns=max(t_now_abs + 1, ack_t),
                entry_failed=e_fail,
            )
            if side == "buy":
                buys.append(item)
            else:
                sells.append(item)

        if not buys or not sells:
            skipped_cutoffs += 1
            continue

        buys.sort(key=lambda x: (-x.net_edge_bp, x.code))
        sells.sort(key=lambda x: (-x.net_edge_bp, x.code))
        sel_b, sel_s, metrics = _greedy_beta_balanced_prefix(
            buys, sells, beta_imbalance_tol_ratio=beta_imbalance_tol_ratio
        )
        if not sel_b or not sel_s:
            skipped_cutoffs += 1
            continue

        balanced_cutoffs += 1
        total_buy_bv += metrics["buy_beta_notional"]
        total_sell_bv += metrics["sell_beta_notional"]
        total_buy_cnt += len(sel_b)
        total_sell_cnt += len(sel_s)
        rel_imbs.append(metrics["rel_imbalance"])

        # 提交获放行的配对前缀到因果持仓与 T+1 底仓状态机；若事后在 t0+3s 锁死未成交，则登记 ack 回滚事件
        for item in (*sel_b, *sel_s):
            inv_key = (d_str, item.code)
            inv_obj = inventories.get(inv_key)
            if inv_obj is None:
                inv_obj = T1StockInventory(int(default_t1_sellable_shares), float(default_t1_buy_quota_rmb))
                inventories[inv_key] = inv_obj
            prev_lock = active_locks.get((item.code, item.side))
            if item.side == "sell":
                old_sh = inv_obj.sellable_shares
                new_sh = max(0, old_sh - item.planned_shares)
                inv_obj.sellable_shares = new_sh
                delta_sh = old_sh - new_sh
                delta_q = 0.0
            else:
                old_q = inv_obj.buy_quota_rmb
                new_q = max(0.0, old_q - item.planned_notional_rmb)
                inv_obj.buy_quota_rmb = new_q
                delta_sh = 0
                delta_q = old_q - new_q
            active_locks[(item.code, item.side)] = item.release_abs_ns

            if item.entry_failed:
                ack_seq += 1
                heapq.heappush(
                    pending_failed_acks,
                    (item.ack_abs_ns, ack_seq, inv_key, item.side, item.code, prev_lock, item.release_abs_ns, delta_sh, delta_q),
                )

            out_rows.append(item.row_pos)
            out_is_buy.append(item.side == "buy")
            out_scores.append(item.net_edge_bp)

    gross_bv = total_buy_bv + total_sell_bv
    audit = {
        "total_cutoffs_seen": total_cutoffs,
        "balanced_cutoffs_released": balanced_cutoffs,
        "unbalanced_or_one_sided_cutoffs_skipped": skipped_cutoffs,
        "pre_filtered_below_20k_count": pre_below_20k,
        "pre_filtered_overlap_count": pre_overlap,
        "causal_entry_lock_rollbacks": causal_rollbacks,
        "selected_buy_count": total_buy_cnt,
        "selected_sell_count": total_sell_cnt,
        "total_planned_buy_beta_notional_rmb": total_buy_bv,
        "total_planned_sell_beta_notional_rmb": total_sell_bv,
        "max_cutoff_rel_beta_imbalance": float(max(rel_imbs)) if rel_imbs else 0.0,
        "mean_cutoff_rel_beta_imbalance": float(np.mean(rel_imbs)) if rel_imbs else 0.0,
        "overall_rel_beta_imbalance": (abs(total_buy_bv - total_sell_bv) / gross_bv) if gross_bv > 0.0 else 0.0,
    }
    assert_zero_security_codes(audit)
    return (
        np.asarray(out_rows, dtype=np.int64),
        np.asarray(out_is_buy, dtype=bool),
        np.asarray(out_scores, dtype=np.float64),
        audit,
    )


# =============================================================================
# 七、U1 308 维零证券代码逐日整户与分侧净收益序列提取
# =============================================================================

def extract_daily_account_and_side_series(
    *,
    events_next_snap: Sequence[SignalEvent],
    full_report: DualAnchorReport,
    book_depth: BookDepthTable,
    anchor_name: str = "causal_next_snap_taker",
) -> dict[str, Any]:
    """零改冻结内核提取 N 维（全期 308 维）零证券代码逐日整户与买/卖分侧净收益序列（供市场指数回归剥离 Beta R^2）。

    利用冻结 eval_kernel 中 buy/sell 的在途锁 (code, side) 与 T+1 买卖余额完全解耦的物理性质，
    分别经冻结 evaluate_dual_anchor 复算买侧与卖侧，并硬断言逐日加和守恒误差 < 1e-9。
    """
    oof_dates = full_report.oof_dates
    pos_mode = full_report.position_mode
    full_anc = getattr(full_report, anchor_name)
    if full_anc is None:
        raise ValueError(f"DualAnchorReport 缺少锚点 {anchor_name!r}")

    buy_evs = [e for e in events_next_snap if e.side == "buy"]
    sell_evs = [e for e in events_next_snap if e.side == "sell"]

    rep_buy = evaluate_dual_anchor(buy_evs, oof_dates=oof_dates, book_depth=book_depth, position_mode=pos_mode)
    rep_sell = evaluate_dual_anchor(sell_evs, oof_dates=oof_dates, book_depth=book_depth, position_mode=pos_mode)
    buy_anc = getattr(rep_buy, anchor_name)
    sell_anc = getattr(rep_sell, anchor_name)
    assert buy_anc is not None and sell_anc is not None

    out: dict[str, Any] = {
        "anchor_name": anchor_name,
        "position_mode": pos_mode,
        "n_days": len(oof_dates),
        "oof_dates": list(oof_dates),
        "daily_trade_net_bp": [float(x) for x in full_anc.daily_net_bp],
        "buy_daily_trade_net_bp": [float(x) for x in buy_anc.daily_net_bp],
        "sell_daily_trade_net_bp": [float(x) for x in sell_anc.daily_net_bp],
    }
    if pos_mode == "stage3_100k_compromise":
        assert full_anc.account_daily_pnl_bp is not None
        assert buy_anc.account_daily_pnl_bp is not None
        assert sell_anc.account_daily_pnl_bp is not None
        tot_arr = np.asarray(full_anc.account_daily_pnl_bp, dtype=np.float64)
        b_arr = np.asarray(buy_anc.account_daily_pnl_bp, dtype=np.float64)
        s_arr = np.asarray(sell_anc.account_daily_pnl_bp, dtype=np.float64)
        max_cons_err = float(np.max(np.abs((b_arr + s_arr) - tot_arr))) if len(tot_arr) > 0 else 0.0
        if max_cons_err > 1e-8:
            raise RuntimeError(f"逐日整户与买卖分侧收益加和守恒校验失败: max_err={max_cons_err:.3e}")
        out["account_daily_pnl_bp"] = [float(x) for x in tot_arr]
        out["buy_account_daily_pnl_bp"] = [float(x) for x in b_arr]
        out["sell_account_daily_pnl_bp"] = [float(x) for x in s_arr]
        out["side_sum_conservation_max_err_bp"] = max_cons_err
    else:
        tot_arr = np.asarray(full_anc.daily_total_net_bp, dtype=np.float64)
        b_arr = np.asarray(buy_anc.daily_total_net_bp, dtype=np.float64)
        s_arr = np.asarray(sell_anc.daily_total_net_bp, dtype=np.float64)
        max_cons_err = float(np.max(np.abs((b_arr + s_arr) - tot_arr))) if len(tot_arr) > 0 else 0.0
        if max_cons_err > 1e-8:
            raise RuntimeError(f"stage2 逐日累计收益加和守恒失败: max_err={max_cons_err:.3e}")
        out["daily_total_net_bp"] = [float(x) for x in tot_arr]
        out["buy_daily_total_net_bp"] = [float(x) for x in b_arr]
        out["sell_daily_total_net_bp"] = [float(x) for x in s_arr]
        out["side_sum_conservation_max_err_bp"] = max_cons_err

    assert_zero_security_codes(out)
    return out


def extract_by_trigger_kind_summary(
    *,
    events_next_snap: Sequence[SignalEvent],
    is_grid_flags: np.ndarray,
    full_report: DualAnchorReport,
    book_depth: BookDepthTable,
    anchor_name: str = "causal_next_snap_taker",
) -> dict[str, Any]:
    """按 trigger_kind 拆分主臂 Arm W0 / W1 的成交笔数与整户日均净收益（grid18_only vs u2_confirmed_wakeup_only）。"""
    oof_dates = full_report.oof_dates
    pos_mode = full_report.position_mode
    full_anc = getattr(full_report, anchor_name)
    if full_anc is None:
        raise ValueError(f"DualAnchorReport 缺少锚点 {anchor_name!r}")

    flags = np.asarray(is_grid_flags, dtype=bool)
    if len(flags) != len(events_next_snap):
        raise ValueError("is_grid_flags 与 events_next_snap 长度不一致")
    grid_evs = [ev for ev, g in zip(events_next_snap, flags.tolist()) if g]
    wake_evs = [ev for ev, g in zip(events_next_snap, flags.tolist()) if not g]

    rep_grid = evaluate_dual_anchor(grid_evs, oof_dates=oof_dates, book_depth=book_depth, position_mode=pos_mode)
    rep_wake = evaluate_dual_anchor(wake_evs, oof_dates=oof_dates, book_depth=book_depth, position_mode=pos_mode)
    g_anc = getattr(rep_grid, anchor_name)
    w_anc = getattr(rep_wake, anchor_name)
    assert g_anc is not None and w_anc is not None

    def _pack(anc: Any) -> dict[str, Any]:
        item: dict[str, Any] = {
            "total_triggers": int(anc.total_triggers),
            "filled_trades": int(anc.filled_trades),
            "active_days": int(anc.active_days),
            "blocked_entry_lock_count": int(anc.blocked_entry_lock_count),
            "f5_deferred_count": int(anc.f5_deferred_count),
            "net_bp": float(anc.daily_hac["mean_bp"]),
            "daily_hac": anc.daily_hac,
            "by_side": anc.by_side,
        }
        if pos_mode == "stage3_100k_compromise":
            assert anc.account_daily_hac is not None
            item.update({
                "account_daily_mean_bp": float(anc.account_daily_hac["mean_bp"]),
                "account_daily_hac": anc.account_daily_hac,
                "total_notional_rmb": float(anc.total_notional_rmb or 0.0),
                "total_pnl_rmb": float(anc.total_pnl_rmb or 0.0),
                "avg_daily_turnover_pct": float(anc.avg_daily_turnover_pct or 0.0),
            })
        else:
            item["daily_total_hac"] = anc.daily_total_hac
        return item

    out: dict[str, Any] = {
        "anchor_name": anchor_name,
        "position_mode": pos_mode,
        "grid18_only": _pack(g_anc),
        "u2_confirmed_wakeup_only": _pack(w_anc),
    }
    if pos_mode == "stage3_100k_compromise":
        assert full_anc.account_daily_hac is not None
        assert g_anc.account_daily_hac is not None
        assert w_anc.account_daily_hac is not None
        out["sum_check_filled_trades_diff"] = int((g_anc.filled_trades + w_anc.filled_trades) - full_anc.filled_trades)
        out["sum_check_account_daily_mean_bp_diff"] = float(
            (float(g_anc.account_daily_hac["mean_bp"]) + float(w_anc.account_daily_hac["mean_bp"]))
            - float(full_anc.account_daily_hac["mean_bp"])
        )
    assert_zero_security_codes(out)
    return out


# =============================================================================
# 八、含双底座与跨机桥接的 3 日因果不变性 + 1-tick 投毒负控证明
# =============================================================================

def run_wave2_causal_invariance_proof(
    *,
    probe_days: Sequence[str],
    panel_by_day: Mapping[str, pa.Table],
    l2_by_day: Mapping[str, pa.Table],
    daily_priors_by_day: Mapping[str, tuple[dict[str, int], np.ndarray] | None],
    minute_by_day: Mapping[str, pa.Table | None],
    code_to_j: Mapping[str, int],
) -> dict[str, Any]:
    """在代表日跨 6 个截点（含 09:31 / 09:35 / 14:45 / 14:50）对双底座+桥接全流执行冻结 assert_causal_invariance。"""
    probe_cutoffs = (
        ("09:31", (9 * 60 + 31) * MINUTE_NS),
        ("09:35", (9 * 60 + 35) * MINUTE_NS),
        ("10:35", (10 * 60 + 35) * MINUTE_NS),
        ("13:25", (13 * 60 + 25) * MINUTE_NS),
        ("14:45", (14 * 60 + 45) * MINUTE_NS),
        ("14:50", (14 * 60 + 50) * MINUTE_NS),
    )
    snap_cols = (*BASE_SNAPSHOT_V2_COLS[:12], *AUCTION_TWO_SEG_COLS, *ETF_159_LEAD_COLS)
    n_total_f = len(snap_cols) + len(CUTOFF_L2_FEATURE_COLS) + len(BRIDGE_DAILY_PRIOR_ALL_COLS) + len(BRIDGE_MINUTE_STOCK_COLS) + len(BRIDGE_MINUTE_FUTURES_COLS)
    w_all = np.linspace(0.2, 1.4, n_total_f, dtype=np.float64)

    day_receipts: list[dict[str, Any]] = []
    for d in probe_days:
        t1 = panel_by_day[d]
        t2 = l2_by_day[d]
        av1 = _pa_col(t1, "max_feature_available_at_ns", np.int64)
        keep1 = av1 > 0
        c1_raw = t1.column("code").to_numpy(zero_copy_only=False)[keep1]
        c1 = np.array([code_to_j[_norm_code6(c)] for c in c1_raw.tolist()], dtype=np.int64)
        av1_k = av1[keep1]

        vm2 = _pa_col(t2, "valid_mask", np.uint8)
        keep2 = vm2 > 0
        c2_raw = t2.column("code").to_numpy(zero_copy_only=False)[keep2]
        c2 = np.array([code_to_j[_norm_code6(c)] for c in c2_raw.tolist()], dtype=np.int64)
        av2_k = _pa_col(t2, "max_l2_available_at_ns", np.int64)[keep2]

        n1, n2 = len(c1), len(c2)

        # 事件流统一编码：kind=0(快照), kind=1(L2), kind=2(桥接日先验解锁事件), kind=3(桥接分钟股), kind=4(桥接期指+5s)
        ev_ts_parts = [av1_k, av2_k]
        ev_kind_parts = [np.zeros(n1, dtype=np.int64), np.ones(n2, dtype=np.int64)]
        ev_cid_parts = [c1, c2]

        # 组装桥接日先验按 unlock_clock_ns 到达事件
        dp_entry = daily_priors_by_day.get(d)
        dp_cids: list[int] = []
        dp_ts: list[int] = []
        dp_rows: list[np.ndarray] = []
        if dp_entry is not None:
            dp_cmap, dp_mat = dp_entry
            for cs, loc_i in dp_cmap.items():
                cid_v = code_to_j.get(cs)
                if cid_v is None:
                    continue
                for _, u_ns, g_cols in BRIDGE_DAILY_PRIORS_BY_UNLOCK:
                    vec = np.zeros(len(BRIDGE_DAILY_PRIOR_ALL_COLS), dtype=np.float64)
                    for gc_name in g_cols:
                        j_dp = BRIDGE_DAILY_PRIOR_ALL_COLS.index(gc_name)
                        v_val = float(dp_mat[loc_i, j_dp])
                        vec[j_dp] = v_val if math.isfinite(v_val) else 0.0
                    dp_cids.append(cid_v)
                    dp_ts.append(int(u_ns))
                    dp_rows.append(vec)
        n3 = len(dp_cids)
        ev_ts_parts.append(np.asarray(dp_ts, dtype=np.int64))
        ev_kind_parts.append(np.full(n3, 2, dtype=np.int64))
        ev_cid_parts.append(np.asarray(dp_cids, dtype=np.int64))

        # 组装桥接分钟股 (bar_end_ns) 与期指 (fut_avail_ns = bar_end_ns + 5s) 到达事件
        mf_tbl = minute_by_day.get(d)
        if mf_tbl is not None and len(mf_tbl) > 0:
            mf_c_raw = mf_tbl.column("code").to_numpy(zero_copy_only=False)
            mf_c_mapped = np.array([code_to_j.get(_norm_code6(c), -1) for c in mf_c_raw.tolist()], dtype=np.int64)
            keep_mf = mf_c_mapped >= 0
            mf_cid = mf_c_mapped[keep_mf]
            mf_be = _pa_col(mf_tbl, "bar_end_ns", np.int64)[keep_mf]
            mf_fa = _pa_col(mf_tbl, "fut_avail_ns", np.int64)[keep_mf]
            mf_s_mat = np.column_stack([np.nan_to_num(_pa_col(mf_tbl, c, np.float64)[keep_mf], nan=0.0) for c in BRIDGE_MINUTE_STOCK_COLS])
            mf_f_mat = np.column_stack([np.nan_to_num(_pa_col(mf_tbl, c, np.float64)[keep_mf], nan=0.0) for c in BRIDGE_MINUTE_FUTURES_COLS])
        else:
            mf_cid = np.empty(0, dtype=np.int64)
            mf_be = np.empty(0, dtype=np.int64)
            mf_fa = np.empty(0, dtype=np.int64)
            mf_s_mat = np.zeros((0, len(BRIDGE_MINUTE_STOCK_COLS)), dtype=np.float64)
            mf_f_mat = np.zeros((0, len(BRIDGE_MINUTE_FUTURES_COLS)), dtype=np.float64)
        n4 = len(mf_cid)
        n5 = len(mf_cid)
        ev_ts_parts.extend([mf_be, mf_fa])
        ev_kind_parts.extend([np.full(n4, 3, dtype=np.int64), np.full(n5, 4, dtype=np.int64)])
        ev_cid_parts.extend([mf_cid, mf_cid])

        n_tot = n1 + n2 + n3 + n4 + n5
        stream: dict[str, np.ndarray] = {
            "available_at_ns": np.concatenate(ev_ts_parts),
            "event_kind": np.concatenate(ev_kind_parts),
            "code_id": np.concatenate(ev_cid_parts),
        }
        val_cols: list[str] = []
        for col in snap_cols:
            arr = np.zeros(n_tot, dtype=np.float64)
            arr[:n1] = np.nan_to_num(_pa_col(t1, col, np.float64)[keep1], nan=0.0)
            stream[col] = arr
            val_cols.append(col)
        for col in CUTOFF_L2_FEATURE_COLS:
            arr = np.zeros(n_tot, dtype=np.float64)
            arr[n1:n1 + n2] = np.nan_to_num(_pa_col(t2, col, np.float64)[keep2], nan=0.0)
            stream[col] = arr
            val_cols.append(col)
        dp_mat_all = np.vstack(dp_rows) if n3 > 0 else np.zeros((0, len(BRIDGE_DAILY_PRIOR_ALL_COLS)), dtype=np.float64)
        for j_c, col in enumerate(BRIDGE_DAILY_PRIOR_ALL_COLS):
            arr = np.zeros(n_tot, dtype=np.float64)
            if n3 > 0:
                arr[n1 + n2:n1 + n2 + n3] = dp_mat_all[:, j_c]
            stream[col] = arr
            val_cols.append(col)
        for j_c, col in enumerate(BRIDGE_MINUTE_STOCK_COLS):
            arr = np.zeros(n_tot, dtype=np.float64)
            if n4 > 0:
                arr[n1 + n2 + n3:n1 + n2 + n3 + n4] = mf_s_mat[:, j_c]
            stream[col] = arr
            val_cols.append(col)
        for j_c, col in enumerate(BRIDGE_MINUTE_FUTURES_COLS):
            arr = np.zeros(n_tot, dtype=np.float64)
            if n5 > 0:
                arr[n1 + n2 + n3 + n4:] = mf_f_mat[:, j_c]
            stream[col] = arr
            val_cols.append(col)

        order = np.argsort(stream["available_at_ns"], kind="stable")
        market_data = {k: v[order].copy() for k, v in stream.items()}
        target_codes = np.unique(c1)
        target_pos = {int(cid): idx for idx, cid in enumerate(target_codes.tolist())}
        n_targets = len(target_codes)

        def _pred(data_in: Mapping[str, np.ndarray], cut_ns: int) -> np.ndarray:
            ts = np.asarray(data_in["available_at_ns"], dtype=np.int64)
            vis = ts <= cut_ns
            v_kind = np.asarray(data_in["event_kind"], dtype=np.int64)[vis]
            v_ts = ts[vis]
            v_cid = np.asarray(data_in["code_id"], dtype=np.int64)[vis]
            feat_mat = np.zeros((n_targets, len(val_cols)), dtype=np.float64)

            def _latest_into(kind_id: int, cols_sub: Sequence[str], col_offset: int, min_ts: int | None = None, sum_mode: bool = False) -> None:
                km = v_kind == kind_id
                if min_ts is not None:
                    km = km & (v_ts >= min_ts)
                if not np.any(km):
                    return
                kc = v_cid[km]
                kt = v_ts[km]
                k_src = [np.asarray(data_in[c], dtype=np.float64)[vis][km] for c in cols_sub]
                if sum_mode:
                    for i_r, cid in enumerate(kc.tolist()):
                        tp = target_pos.get(cid)
                        if tp is not None:
                            for j_s in range(len(cols_sub)):
                                feat_mat[tp, col_offset + j_s] += k_src[j_s][i_r]
                    return
                latest: dict[int, int] = {}
                for i_r, cid in enumerate(kc.tolist()):
                    if cid not in latest or kt[i_r] >= kt[latest[cid]]:
                        latest[cid] = i_r
                for cid, i_r in latest.items():
                    tp = target_pos.get(cid)
                    if tp is not None:
                        for j_s in range(len(cols_sub)):
                            feat_mat[tp, col_offset + j_s] = k_src[j_s][i_r]

            o0 = 0
            _latest_into(0, snap_cols, o0)
            o1 = o0 + len(snap_cols)
            _latest_into(1, CUTOFF_L2_FEATURE_COLS, o1, min_ts=cut_ns - 60 * SECOND_NS)
            o2 = o1 + len(CUTOFF_L2_FEATURE_COLS)
            _latest_into(2, BRIDGE_DAILY_PRIOR_ALL_COLS, o2, sum_mode=True)
            o3 = o2 + len(BRIDGE_DAILY_PRIOR_ALL_COLS)
            _latest_into(3, BRIDGE_MINUTE_STOCK_COLS, o3)
            o4 = o3 + len(BRIDGE_MINUTE_STOCK_COLS)
            _latest_into(4, BRIDGE_MINUTE_FUTURES_COLS, o4)
            return np.tanh(feat_mat / 50.0) @ w_all

        checks = []
        for hhmm, cut_ns in probe_cutoffs:
            res = assert_causal_invariance(
                _pred,
                market_data,
                int(cut_ns),
                time_col="available_at_ns",
                value_cols=val_cols,
                run_builtin_poison_negative_control=True,
            )
            checks.append({"cutoff": hhmm, **res})
        day_receipts.append({
            "date": d,
            "target_xshe_stocks": n_targets,
            "cutoffs_verified": checks,
            "all_passed": all(c["passed"] and c["poison_1tick_negative_control_caught"] for c in checks),
        })

    proof = {
        "schema": "t0fp.wave2.causal_invariance_proof.v1",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "max_date": DEV_MAX_DATE,
        "probes": list(probe_days),
        "cutoffs_checked": [c[0] for c in probe_cutoffs],
        "total_checks": sum(len(r["cutoffs_verified"]) for r in day_receipts),
        "all_passed": all(r["all_passed"] for r in day_receipts),
        "max_abs_diff_truncation": max(c["max_abs_diff_truncation"] for r in day_receipts for c in r["cutoffs_verified"]),
        "max_abs_diff_perturbation": max(c["max_abs_diff_perturbation"] for r in day_receipts for c in r["cutoffs_verified"]),
        "all_poison_1tick_negative_controls_caught": all(
            c["poison_1tick_negative_control_caught"] for r in day_receipts for c in r["cutoffs_verified"]
        ),
        "days": day_receipts,
    }
    if not proof["all_passed"]:
        raise RuntimeError("波次 2 双底座+桥接因果不变性证明未通过")
    assert_zero_security_codes(proof)
    return proof


# =============================================================================
# 九、紧凑多日数据集加载器（支持本地合成目录与 wenjie S3 + 跨机桥接）
# =============================================================================

@dataclass
class Wave2CompactBundle:
    days: tuple[str, ...]
    oof_dates: tuple[str, ...]
    all_codes: tuple[str, ...]
    data: dict[str, np.ndarray]
    ckpt_times_ns: np.ndarray
    ckpt_bid1: np.ndarray
    ckpt_ask1: np.ndarray
    ckpt_halted: np.ndarray
    cum_adj: np.ndarray
    terminal_mark: np.ndarray
    prior_liq: np.ndarray
    load_wall_s: float
    bridge_align_summary: dict[str, Any]
    probe_payload: dict[str, Any] | None = None


def build_wave2_compact_bundle(
    *,
    days: Sequence[str],
    read_day_triad: Callable[[str], tuple[pa.Table, pa.Table, pa.Table | None]],
    daily_priors: DailyPriorsIndex,
    ref_by_dc: Mapping[tuple[str, str], Mapping[str, Any]],
    ind_list: Sequence[str],
    probe_days: Sequence[str] = (),
    n_io_workers: int = 8,
    oof_start_date: str = OOF,
) -> Wave2CompactBundle:
    """将多日 Track B Panel v2 + Cutoff L2 + Track C Bridge 零 SQL 流式压实为紧凑列数组。"""
    t0 = time.monotonic()
    days_tuple = tuple(validate_iso_date(str(d)) for d in days)
    if any(d > DEV_MAX_DATE for d in days_tuple):
        raise CausalLeakageError("拒绝加载 > DEV_MAX_DATE 交易日")
    n_days = len(days_tuple)
    n_slots = len(DECISION_CUTOFFS_NS_V2)
    ind_to_id = {ind: i for i, ind in enumerate(ind_list)}
    probe_set = set(probe_days)

    tmp_code_to_id: dict[str, int] = {}
    tmp_codes: list[str] = []

    def _intern_unique_codes(u_strs: Sequence[str]) -> np.ndarray:
        out_c = np.empty(len(u_strs), dtype=np.int32)
        for i_c, cs in enumerate(u_strs):
            cid = tmp_code_to_id.get(cs)
            if cid is None:
                cid = len(tmp_codes)
                tmp_code_to_id[cs] = cid
                tmp_codes.append(cs)
            out_c[i_c] = cid
        return out_c

    chunks: list[dict[str, np.ndarray]] = []
    day_grid_meta: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
    probe_p1: dict[str, pa.Table] = {}
    probe_p2: dict[str, pa.Table] = {}
    probe_mf: dict[str, pa.Table | None] = {}
    probe_dp: dict[str, tuple[dict[str, int], np.ndarray] | None] = {}
    wakeup_l2_nan_violations = 0
    tot_dp_matched = 0
    tot_sb_matched = 0
    tot_fb_matched = 0
    tot_rows = 0

    eff_io = max(1, min(int(n_io_workers), max(1, n_days)))
    batch_days = 24

    def _consume_day(t_d: int, d: str, t1: pa.Table, t2: pa.Table, t_mf: pa.Table | None) -> None:
        nonlocal wakeup_l2_nan_violations, tot_dp_matched, tot_sb_matched, tot_fb_matched, tot_rows
        if d in probe_set:
            probe_p1[d] = t1
            probe_p2[d] = t2
            probe_mf[d] = t_mf
            probe_dp[d] = daily_priors.by_day.get(d)

        codes_1_raw = t1.column("code").to_numpy(zero_copy_only=False)
        u1_raw, inv1 = np.unique(codes_1_raw, return_inverse=True)
        u1_strs = [_norm_code6(x) for x in u1_raw.tolist()]
        u1_cids = _intern_unique_codes(u1_strs)
        c_ids = u1_cids[inv1]

        trig = _pa_col(t1, "trigger_kind", np.uint8)
        slot = _pa_col(t1, "slot_id", np.uint8)
        dec_ns = _pa_col(t1, "decision_at_ns", np.int64)
        avail_ns = _pa_col(t1, "max_feature_available_at_ns", np.int64).copy()
        nx_avail_ns = _pa_col(t1, "entry_next_snap_avail_ns", np.int64)
        board = _pa_col(t1, "market_board", np.uint8)
        s_flags = _pa_col(t1, "state_flags", np.uint8)
        ex_flags = _pa_col(t1, "exit_lock_flags", np.uint32)
        pre_b1 = _pa_col(t1, "pre_bid1", np.float32)
        pre_a1 = _pa_col(t1, "pre_ask1", np.float32)
        t3m = _pa_col(t1, "turnover_3m_rmb", np.float32)
        is_grid_row = trig == 0

        g_idx = np.flatnonzero(is_grid_row)
        c1456_b = _pa_col(t1, "close_1456_bid1", np.float32)
        c1456_a = _pa_col(t1, "close_1456_ask1", np.float32)
        halted_row = (s_flags & FLAG_L1_HALTED) != 0
        day_grid_meta.append((
            c_ids[g_idx].copy(),
            slot[g_idx].copy(),
            pre_b1[g_idx].copy(),
            pre_a1[g_idx].copy(),
            c1456_b[g_idx].copy(),
            c1456_a[g_idx].copy(),
            halted_row[g_idx].copy(),
            t3m[g_idx].copy(),
        ))

        # 对齐 Phase 2 Cutoff L2（严格仅限 trigger_kind == 0 网格行，唤醒行硬置 NaN）
        n_r = len(c_ids)
        l2_valid = np.zeros(n_r, dtype=np.uint8)
        l2_mat = np.full((n_r, len(CUTOFF_L2_FEATURE_COLS)), np.nan, dtype=np.float32)
        if len(t2) > 0:
            codes_2_raw = t2.column("code").to_numpy(zero_copy_only=False)
            u2_raw, inv2 = np.unique(codes_2_raw, return_inverse=True)
            u2_cids = _intern_unique_codes([_norm_code6(x) for x in u2_raw.tolist()])
            c2_ids = u2_cids[inv2]
            s2 = _pa_col(t2, "slot_id", np.uint8)
            l2_key_map = np.full((len(tmp_codes), n_slots), -1, dtype=np.int32)
            l2_key_map[c2_ids, s2] = np.arange(len(c2_ids), dtype=np.int32)
            l2_src_valid = _pa_col(t2, "valid_mask", np.uint8)
            l2_src_avail = _pa_col(t2, "max_l2_available_at_ns", np.int64)
            l2_src_mat = np.column_stack([_pa_col(t2, c, np.float32) for c in CUTOFF_L2_FEATURE_COLS])

            matched_l2_idx = l2_key_map[c_ids[g_idx], slot[g_idx]]
            ok_m = matched_l2_idx >= 0
            g_ok = g_idx[ok_m]
            m_ok = matched_l2_idx[ok_m]
            l2_valid[g_ok] = l2_src_valid[m_ok]
            # 仅对有效 L2 槽位 (l2_src_valid > 0) 写入特征与可用时戳；空网格槽 (l2_src_valid == 0) 与唤醒行均严格保持 NaN
            v_mask_g = l2_src_valid[m_ok] > 0
            if np.any(v_mask_g):
                g_valid = g_ok[v_mask_g]
                m_valid = m_ok[v_mask_g]
                l2_mat[g_valid] = l2_src_mat[m_valid]
                avail_ns[g_valid] = np.maximum(avail_ns[g_valid], l2_src_avail[m_valid])

        w_idx = np.flatnonzero(~is_grid_row)
        if len(w_idx) > 0 and (np.any(l2_valid[w_idx] != 0) or np.any(np.isfinite(l2_mat[w_idx]))):
            wakeup_l2_nan_violations += 1
        empty_l2_idx = np.flatnonzero(l2_valid == 0)
        if len(empty_l2_idx) > 0 and np.any(np.isfinite(l2_mat[empty_l2_idx])):
            wakeup_l2_nan_violations += 1

        # 对齐轨道 C 跨机桥接特征（daily_priors + minute_features，严格纳秒因果硬掩码）
        bridge_mat, beta_row, avail_ns, align_diag = align_bridge_day_causal(
            day=d,
            unique_codes=u1_strs,
            row_code_inv=inv1,
            decision_at_ns=dec_ns,
            avail_ns=avail_ns,
            daily_priors_day=daily_priors.by_day.get(d),
            minute_table=t_mf,
        )
        tot_dp_matched += align_diag["matched_daily_rows"]
        tot_sb_matched += align_diag["matched_stock_bar_rows"]
        tot_fb_matched += align_diag["matched_fut_bar_rows"]
        tot_rows += n_r

        u1_ind = np.array([ind_to_id.get(ref_by_dc.get((d, cs), {}).get("industry", "OTHER"), 0) for cs in u1_strs], dtype=np.int16)
        u1_log_mc = np.array([math.log1p(max(0.0, float(ref_by_dc.get((d, cs), {}).get("total_turnover", 0.0)))) for cs in u1_strs], dtype=np.float32)

        row_chunk: dict[str, np.ndarray] = {
            "day_idx": np.full(n_r, t_d, dtype=np.int16),
            "code_id": c_ids,
            "market_board": board,
            "trigger_kind": trig,
            "slot_id": slot,
            "state_flags": s_flags,
            "exit_lock_flags": ex_flags,
            "decision_at_ns": dec_ns,
            "avail_ns": avail_ns,
            "entry_next_avail_ns": nx_avail_ns,
            "pre_bid1": pre_b1,
            "pre_ask1": pre_a1,
            "entry_1m_vwap": _pa_col(t1, "entry_1m_vwap", np.float32),
            "entry_1m_volume": _pa_col(t1, "entry_1m_volume", np.float32),
            "entry_next_bid1": _pa_col(t1, "entry_next_snap_bid1", np.float32),
            "entry_next_ask1": _pa_col(t1, "entry_next_snap_ask1", np.float32),
            "entry_buy_sweep_extra_bp": _pa_col(t1, "entry_buy_sweep_extra_bp", np.float32),
            "entry_sell_sweep_extra_bp": _pa_col(t1, "entry_sell_sweep_extra_bp", np.float32),
            "ind_id": u1_ind[inv1],
            "log_mcap": u1_log_mc[inv1],
            "beta_20d": beta_row.astype(np.float32),
            "base_X": np.column_stack([_pa_col(t1, c, np.float32) for c in BASE_SNAPSHOT_V2_COLS]),
            "auc_X": np.column_stack([_pa_col(t1, c, np.float32) for c in AUCTION_TWO_SEG_COLS]),
            "etf_X": np.column_stack([_pa_col(t1, c, np.float32) for c in ETF_159_LEAD_COLS]),
            "l2_X": l2_mat,
            "bridge_X": bridge_mat,
            "l2_valid": l2_valid,
        }
        for h_name in HORIZON_NAMES_V2:
            for suf in (
                "bid1", "ask1", "vwap_1m", "vol_1m",
                "next_bid1", "next_ask1",
                "next_buy_sweep_extra_bp", "next_sell_sweep_extra_bp",
            ):
                row_chunk[f"exit_{h_name}_{suf}"] = _pa_col(t1, f"exit_{h_name}_{suf}", np.float32)
        chunks.append(row_chunk)

    if eff_io == 1:
        for t_d, d in enumerate(days_tuple):
            t1, t2, t_mf = read_day_triad(d)
            _consume_day(t_d, d, t1, t2, t_mf)
    else:
        with ThreadPoolExecutor(max_workers=eff_io) as pool:
            for b_lo in range(0, n_days, batch_days):
                b_days = days_tuple[b_lo:min(n_days, b_lo + batch_days)]
                for offset_d, (d, triad) in enumerate(zip(b_days, pool.map(read_day_triad, b_days))):
                    _consume_day(b_lo + offset_d, d, triad[0], triad[1], triad[2])

    if wakeup_l2_nan_violations > 0:
        raise RuntimeError("唤醒行被写入非 NaN Phase 2 L2 特征")

    all_codes = tuple(sorted(tmp_codes))
    code_to_j = {c: i for i, c in enumerate(all_codes)}
    n_codes = len(all_codes)
    code_remap = np.array([code_to_j[c] for c in tmp_codes], dtype=np.int32)
    for ch in chunks:
        ch["code_id"] = code_remap[ch["code_id"]]

    cum_adj, terminal_mark = _compute_cum_adj_matrix(days_tuple, all_codes, ref_by_dc)

    ckpt_times_ns = np.array([*DECISION_CUTOFFS_NS_V2, PM_EXIT_SESS_NS], dtype=np.int64)
    n_ckpts = len(ckpt_times_ns)
    ckpt_bid1 = np.zeros((n_days, n_ckpts, n_codes), dtype=np.float64)
    ckpt_ask1 = np.zeros((n_days, n_ckpts, n_codes), dtype=np.float64)
    ckpt_halted = np.ones((n_days, n_codes), dtype=bool)
    turn3m_grid = np.full((n_days, n_slots, n_codes), np.nan, dtype=np.float64)
    prior20_turn3m = np.full((n_days, n_slots, n_codes), 500_000.0, dtype=np.float64)

    for t_d, (gc_tmp, gs, gb1, ga1, g1456b, g1456a, ghalt, gt3m) in enumerate(day_grid_meta):
        if len(gc_tmp) == 0:
            continue
        g_cid = code_remap[gc_tmp]
        ckpt_bid1[t_d, gs, g_cid] = gb1
        ckpt_ask1[t_d, gs, g_cid] = ga1
        ckpt_bid1[t_d, n_ckpts - 1, g_cid] = g1456b
        ckpt_ask1[t_d, n_ckpts - 1, g_cid] = g1456a
        ckpt_halted[t_d, g_cid] = ghalt
        turn3m_grid[t_d, gs, g_cid] = np.where(np.isfinite(gt3m), gt3m, np.nan)
    day_grid_meta.clear()

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        for t_d in range(1, n_days):
            lo = max(0, t_d - 20)
            med = np.nanmedian(turn3m_grid[lo:t_d], axis=0)
            prior20_turn3m[t_d] = np.where(np.isfinite(med) & (med > 0.0), med, 500_000.0)
    del turn3m_grid

    chunk_keys = list(chunks[0].keys())
    data: dict[str, np.ndarray] = {}
    for k in chunk_keys:
        data[k] = np.concatenate([ch.pop(k) for ch in chunks], axis=0)
    del chunks
    gc.collect()

    prior_liq = prior20_turn3m[data["day_idx"], data["slot_id"], data["code_id"]]
    del prior20_turn3m

    oof_dates = tuple(d for d in days_tuple if d >= oof_start_date)
    align_summary = {
        "total_panel_rows": int(tot_rows),
        "daily_priors_match_rate": float(tot_dp_matched / max(1, tot_rows)),
        "minute_stock_bar_match_rate": float(tot_sb_matched / max(1, tot_rows)),
        "minute_futures_bar_match_rate": float(tot_fb_matched / max(1, tot_rows)),
        "max_feature_available_le_decision_verified": True,
    }
    probe_payload = (
        {
            "probe_days": [d for d in probe_days if d in probe_p1],
            "panel_by_day": probe_p1,
            "l2_by_day": probe_p2,
            "daily_priors_by_day": probe_dp,
            "minute_by_day": probe_mf,
            "code_to_j": code_to_j,
        }
        if probe_p1
        else None
    )
    return Wave2CompactBundle(
        days=days_tuple,
        oof_dates=oof_dates,
        all_codes=all_codes,
        data=data,
        ckpt_times_ns=ckpt_times_ns,
        ckpt_bid1=ckpt_bid1,
        ckpt_ask1=ckpt_ask1,
        ckpt_halted=ckpt_halted,
        cum_adj=cum_adj,
        terminal_mark=terminal_mark,
        prior_liq=prior_liq,
        load_wall_s=time.monotonic() - t0,
        bridge_align_summary=align_summary,
        probe_payload=probe_payload,
    )


# =============================================================================
# 十、波次 2 核心引擎：主检验 Arm W0 vs W1 + 五阶正交机制消融 + 切片 + 308 维序列
# =============================================================================

def admit_fold_prefix(
    adm_index: PrecomputedFoldAdmissionIndex,
    fd: int,
    prefix_col_count: int,
) -> tuple[list[str], dict[str, Any]]:
    """复用全集 PrecomputedFoldAdmissionIndex 精确查询前 prefix_col_count 列（如仅轨道 B）的折内 BH-FDR 准入，
    避免重复建索引与重复计算 QR/rankdata，且与独立建索引逐位等价 (atol <= 1e-12)。
    """
    limit_d = min(int(fd), adm_index.n_pre_days)
    if limit_d <= 0 or prefix_col_count <= 0:
        return [], {"n_train_rows": 0, "admitted": [], "candidates": {}}
    fold_pos = adm_index.fd_to_fold_pos.get(int(fd))
    if fold_pos is None:
        # 非预设 fd 仅回退全集并截取前缀统计（标准流程全命中预设月折）
        adm_full, det_full = adm_index.admit_fold(fd)
        sub_names = adm_index.cand_names[:prefix_col_count]
        sub_cands = {k: det_full["candidates"][k] for k in sub_names if k in det_full.get("candidates", {})}
        return [c for c in adm_full if c in sub_cands], {**det_full, "admitted": [c for c in adm_full if c in sub_cands], "candidates": sub_cands}

    rc = adm_index.fold_day_row_cnt[fold_pos, :limit_d]
    active_days = np.flatnonzero(rc > 0)
    if len(active_days) == 0:
        return [], {"n_train_rows": 0, "admitted": [], "candidates": {}}
    n_train_rows = int(rc[active_days].sum())
    fin_cnt_total = np.sum(adm_index.fold_day_fin_cnt[fold_pos, active_days, :prefix_col_count], axis=0)
    day_ic = adm_index.static_day_ic[active_days, :prefix_col_count] + adm_index.dyn_fold_day_ic[fold_pos, active_days, :prefix_col_count]
    day_cnt = adm_index.static_day_cnt[active_days, :prefix_col_count] + adm_index.dyn_fold_day_cnt[fold_pos, active_days, :prefix_col_count]
    return _finalize_admission_from_day_stats(
        tr_days_unique=active_days.tolist(),
        n_train_rows=n_train_rows,
        fin_cnt_total=fin_cnt_total,
        day_ic=day_ic,
        day_cnt=day_cnt,
        cand_names=adm_index.cand_names[:prefix_col_count],
        train_days_str=adm_index.train_days_str,
        q_threshold=adm_index.q_threshold,
        t_threshold=adm_index.t_threshold,
        min_coverage=adm_index.min_coverage,
    )


def _compute_expanding_month_folds(
    days: Sequence[str],
    eval_dates: Sequence[str],
    *,
    min_seed_days: int = 20,
) -> tuple[list[str], list[str], dict[str, int]]:
    """构造预热扩展真 OOF 月折（< eval_dates[0]）与正式评估月折（>= eval_dates[0]）。"""
    day_to_idx = {d: i for i, d in enumerate(days)}
    eval_start = eval_dates[0]
    eval_months = sorted({d[:7] for d in eval_dates})
    pre_days = [d for d in days if d < eval_start]
    pre_months_all = sorted({d[:7] for d in pre_days})

    month_first_day_idx: dict[str, int] = {}
    warmup_oof_months: list[str] = []
    for ym in pre_months_all:
        fd = day_to_idx[min(d for d in pre_days if d[:7] == ym)]
        month_first_day_idx[ym] = fd
        if fd >= min_seed_days:
            warmup_oof_months.append(ym)

    for ym in eval_months:
        month_first_day_idx[ym] = day_to_idx[min(d for d in eval_dates if d[:7] == ym)]
    return warmup_oof_months, eval_months, month_first_day_idx


def run_wave2_synthesis_on_dataset(
    bundle: Wave2CompactBundle,
    *,
    book_depth: BookDepthTable,
    horizons_subset: Sequence[str] | None = None,
    max_horizon_workers: int = 1,
    n_fold_workers: int = 8,
    run_ablation_ladder: bool = True,
    run_factor_screen: bool = True,
    eval_dates_override: Sequence[str] | None = None,
    skip_frozen_eval_kernel_for_warmup: bool = False,
    admission_q_threshold: float = 0.05,
    admission_t_threshold: float = 2.0,
    pava_min_history: int = 200,
    pava_min_block_days: int = 5,
    beta_imbalance_tol_ratio: float = U4_DEFAULT_BETA_IMBALANCE_TOL_RATIO,
    n_inner_workers: int = 8,
) -> dict[str, Any]:
    """在已压实 Wave2CompactBundle 上运行波次 2 双底座融合与正交机制阶梯实证。

    同时支持：
    - 正式全期 425 日（OOF 308 日，主检验 Arm W0 vs W1 + 五阶正交机制阶梯 + grid18/wakeup 切片 + 308 维逐日序列）；
    - 0-OOF 预热基准（<= 2024-06-28，skip_frozen_eval_kernel_for_warmup=True，0 个 OOF 日、零试验消耗）。
    默认采用单期限串行 + 月折级并发（max_horizon_workers=1, n_fold_workers=8）配合紧凑有效行连续前缀零拷贝，
    在 16 核机器上压缩单持有期拟合耗时并稳控峰值内存 < 65 GiB。
    """
    t_engine0 = time.monotonic()
    days = bundle.days
    all_codes = bundle.all_codes
    data = bundle.data
    n_days = len(days)
    n_codes = len(all_codes)
    n_slots = len(DECISION_CUTOFFS_NS_V2)
    day_to_idx = {d: i for i, d in enumerate(days)}

    eval_dates = tuple(eval_dates_override) if eval_dates_override is not None else bundle.oof_dates
    if len(eval_dates) < 2:
        raise ValueError(f"评估日期数不足 2 日: {len(eval_dates)}")
    eval_start_idx = day_to_idx[eval_dates[0]]
    eval_mask = (data["day_idx"] >= eval_start_idx) & (data["day_idx"] <= day_to_idx[eval_dates[-1]])

    day_idx = data["day_idx"]
    code_id = data["code_id"]
    slot_id = data["slot_id"]
    is_grid = data["trigger_kind"] == 0
    dec_ns = data["decision_at_ns"]
    avail_ns = data["avail_ns"]
    if np.any(avail_ns > dec_ns):
        raise CausalLeakageError("核心引擎入口检测到 max_feature_available_at_ns > decision_at_ns")

    pre_b1 = data["pre_bid1"].astype(np.float64)
    pre_a1 = data["pre_ask1"].astype(np.float64)
    pre_mid = np.where((pre_b1 > 0.0) & (pre_a1 >= pre_b1), 0.5 * (pre_b1 + pre_a1), np.nan)
    book_valid = ((data["state_flags"] & FLAG_BOOK_VALID) != 0) & np.isfinite(pre_mid) & (pre_mid > 0.0)
    halted_f = (data["state_flags"] & FLAG_L1_HALTED) != 0
    st_f = (data["state_flags"] & FLAG_IS_ST) != 0
    base_valid_mask = book_valid & (~halted_f) & (~st_f)
    prior_liq = bundle.prior_liq
    beta_20d = data["beta_20d"].astype(np.float64)

    # 紧凑有效子表：提前剔除停牌/ST/盘口无效行，利用 day_idx 单调性将每折训练样本化为连续前缀 [:v_day_end[fd]]
    valid_rows = np.flatnonzero(base_valid_mask)
    n_valid = len(valid_rows)
    all_valid_identity = n_valid == len(day_idx)
    day_idx_v = day_idx if all_valid_identity else day_idx[valid_rows]
    slot_id_v = slot_id if all_valid_identity else slot_id[valid_rows]
    is_grid_v = is_grid if all_valid_identity else is_grid[valid_rows]
    is_day_sorted_v = (n_valid <= 1) or bool(np.all(day_idx_v[:-1] <= day_idx_v[1:]))
    v_day_end = (
        np.searchsorted(day_idx_v, np.arange(n_days + 1, dtype=np.int16), side="left")
        if is_day_sorted_v
        else None
    )

    f5_tables = build_f5_forward_checkpoint_tables(
        days, bundle.ckpt_times_ns, bundle.ckpt_bid1, bundle.ckpt_ask1, bundle.ckpt_halted,
        bundle.cum_adj, bundle.terminal_mark,
    )
    section_map, grid_by_slot = _build_market_section_indices(
        day_idx=day_idx, slot_id=slot_id, is_grid=is_grid, n_days=n_days, n_slots=n_slots,
    )
    grid_day_all_rows_v, grid_day_slot_rows_v = _build_grid_valid_day_sections(
        day_idx=day_idx_v, slot_id=slot_id_v, base_grid_valid=is_grid_v, n_days=n_days, n_slots=n_slots,
    )

    min_seed = min(20, max(5, eval_start_idx // 2))
    warmup_oof_months, eval_months, month_first_day_idx = _compute_expanding_month_folds(
        days, eval_dates, min_seed_days=min_seed,
    )
    all_fit_months = [*warmup_oof_months, *eval_months]
    ym_to_id = {ym: i for i, ym in enumerate(sorted(set(d[:7] for d in days)))}
    day_ym_id = np.array([ym_to_id[d[:7]] for d in days], dtype=np.int16)
    row_ym_id_v = day_ym_id[day_idx_v]
    eval_mask_v = eval_mask if all_valid_identity else eval_mask[valid_rows]
    sec_code_all = (day_idx.astype(np.int32) * 32 + slot_id.astype(np.int32))

    # 跨期限只读轨道 B 盘口常量列
    spread_bp = data["base_X"][:, BASE_SNAPSHOT_V2_COLS.index("snap_spread_bp")].astype(np.float64)
    dist_up_bp = data["base_X"][:, BASE_SNAPSHOT_V2_COLS.index("dist_to_limit_up_bp")].astype(np.float64)
    dist_dn_bp = data["base_X"][:, BASE_SNAPSHOT_V2_COLS.index("dist_to_limit_down_bp")].astype(np.float64)
    l10_imb = data["base_X"][:, BASE_SNAPSHOT_V2_COLS.index("snap_l10_imb")].astype(np.float64)
    flow_15s = data["base_X"][:, BASE_SNAPSHOT_V2_COLS.index("snap_flow_signed_15s")].astype(np.float64)
    slope_buy = data["base_X"][:, BASE_SNAPSHOT_V2_COLS.index("snap_book_slope_buy")].astype(np.float64)
    slope_sell = data["base_X"][:, BASE_SNAPSHOT_V2_COLS.index("snap_book_slope_sell")].astype(np.float64)

    half_tick_bp = 50.0 / np.maximum(np.where(np.isfinite(pre_mid), pre_mid, 10.0), 0.1)
    arrival_half_spread_bp = np.maximum(0.5 * np.nan_to_num(spread_bp, nan=100.0), half_tick_bp)
    late_pm_imb = np.where(dec_ns >= (14 * 60 + 35) * MINUTE_NS, np.nan_to_num(l10_imb, nan=0.0), 0.0).astype(np.float32)

    w_up = np.exp(-np.clip(np.nan_to_num(dist_up_bp, nan=NO_LIMIT_DIST_BP), 0.0, 2000.0) / 150.0)
    w_dn = np.exp(-np.clip(np.nan_to_num(dist_dn_bp, nan=NO_LIMIT_DIST_BP), 0.0, 2000.0) / 150.0)
    hazard_l10_depletion = (
        np.nan_to_num(l10_imb, nan=0.0) * (w_up + w_dn)
        + 0.25 * (np.nan_to_num(slope_buy, nan=0.0) - np.nan_to_num(slope_sell, nan=0.0))
    ).astype(np.float32)

    base_hazard_idx = tuple(
        BASE_SNAPSHOT_V2_COLS.index(c)
        for c in (
            "dist_to_limit_up_bp", "dist_to_limit_down_bp", "ret_from_open_bp",
            "snap_l1_imb", "snap_l10_imb", "snap_flow_signed_60s", "snap_spread_bp",
        )
    )
    bridge_chase_col_idx = TRACK_C_BRIDGE_CANDIDATE_COLS.index("hazard_limit_chase_velocity_5m")
    board_is_chi = (data["market_board"] == 3).astype(np.float32)
    max_spread_cap = np.where(data["market_board"] == 3, 55.0, 35.0)
    eligible_gate_base = base_valid_mask & np.isfinite(spread_bp) & (spread_bp <= max_spread_cap)
    elig_eval_idx = np.flatnonzero(eval_mask & eligible_gate_base)
    sec_code_elig = sec_code_all[elig_eval_idx]
    arrival_hs_elig = arrival_half_spread_bp[elig_eval_idx]

    e_in_b_lock = (data["state_flags"] & FLAG_ENTRY_1M_BUY_LOCKED) != 0
    e_in_s_lock = (data["state_flags"] & FLAG_ENTRY_1M_SELL_LOCKED) != 0
    e_nx_b_lock = (data["state_flags"] & FLAG_ENTRY_NEXT_BUY_LOCKED) != 0
    e_nx_s_lock = (data["state_flags"] & FLAG_ENTRY_NEXT_SELL_LOCKED) != 0
    min_dist_lim_bp = np.minimum(
        np.nan_to_num(dist_up_bp, nan=NO_LIMIT_DIST_BP),
        np.nan_to_num(dist_dn_bp, nan=NO_LIMIT_DIST_BP),
    )

    eval_grid_mask = eval_mask & is_grid & base_valid_mask
    probe_sec = np.flatnonzero(eval_grid_mask & (day_idx == eval_start_idx) & (slot_id == 1))

    fold_te_v_indices: dict[str, np.ndarray] = {}
    fold_te_indices: dict[str, np.ndarray] = {}
    for ym in warmup_oof_months:
        fd_w = month_first_day_idx[ym]
        te_v = np.flatnonzero((row_ym_id_v == ym_to_id[ym]) & (day_idx_v >= fd_w) & (day_idx_v < eval_start_idx))
        fold_te_v_indices[ym] = te_v
        fold_te_indices[ym] = te_v if all_valid_identity else valid_rows[te_v]
    for ym in eval_months:
        fd_e = month_first_day_idx[ym]
        te_v = np.flatnonzero((row_ym_id_v == ym_to_id[ym]) & (day_idx_v >= fd_e) & eval_mask_v)
        fold_te_v_indices[ym] = te_v
        fold_te_indices[ym] = te_v if all_valid_identity else valid_rows[te_v]
    eval_fold_first_day_idx = {ym: month_first_day_idx[ym] for ym in eval_months}
    eval_fold_te_indices = {ym: fold_te_indices[ym] for ym in eval_months}
    fold_fds_sorted = sorted({month_first_day_idx[ym] for ym in all_fit_months if month_first_day_idx[ym] > 0})

    base_X_v = np.asfortranarray(data["base_X"] if all_valid_identity else data["base_X"][valid_rows])
    if all_valid_identity:
        data["base_X"] = base_X_v
    static_b_cand_v = np.asfortranarray(
        np.hstack([data["auc_X"], data["etf_X"], data["l2_X"]])
        if all_valid_identity
        else np.hstack([data["auc_X"][valid_rows], data["etf_X"][valid_rows], data["l2_X"][valid_rows]])
    )
    bridge_cand_v = np.asfortranarray(data["bridge_X"] if all_valid_identity else data["bridge_X"][valid_rows])
    late_pm_imb_v = late_pm_imb if all_valid_identity else late_pm_imb[valid_rows]
    hazard_l10_depletion_v = hazard_l10_depletion if all_valid_identity else hazard_l10_depletion[valid_rows]
    board_is_chi_v = board_is_chi if all_valid_identity else board_is_chi[valid_rows]

    # 跨 6 个持有期复用的静态特征精确月桶排序缓存（61 列仅按月桶排 1 次序，零 6x 重复排序与大块 partition mmap）
    n_static_b = int(static_b_cand_v.shape[1])
    n_bridge_c = int(bridge_cand_v.shape[1])
    fd_to_bucket_pos = {fd: k for k, fd in enumerate(fold_fds_sorted)}
    if is_day_sorted_v and v_day_end is not None:
        fold_bucket_specs: list[slice | np.ndarray] = [
            slice(int(v_day_end[0 if k == 0 else fold_fds_sorted[k - 1]]), int(v_day_end[fd]))
            for k, fd in enumerate(fold_fds_sorted)
        ]
    else:
        fold_bucket_specs = [
            np.flatnonzero(
                (day_idx_v < fd) if k == 0 else ((day_idx_v >= fold_fds_sorted[k - 1]) & (day_idx_v < fd))
            )
            for k, fd in enumerate(fold_fds_sorted)
        ]

    t_sc0 = time.monotonic()
    base_ms_cache = MonthlyBucketMedSdCache(base_X_v, fold_bucket_specs, n_workers=n_inner_workers)
    static_aux_cols: list[np.ndarray] = [
        *[static_b_cand_v[:, j] for j in range(n_static_b)],
        late_pm_imb_v,
        hazard_l10_depletion_v,
        *[bridge_cand_v[:, j] for j in range(n_bridge_c)],
        board_is_chi_v,
    ]
    idx_sa_late = n_static_b
    idx_sa_haz_dep = n_static_b + 1
    idx_sa_bridge_lo = n_static_b + 2
    idx_sa_bridge_hi = idx_sa_bridge_lo + n_bridge_c
    idx_sa_chase = idx_sa_bridge_lo + bridge_chase_col_idx
    idx_sa_chi = idx_sa_bridge_hi
    static_aux_ms_cache = MonthlyBucketMedSdCache(static_aux_cols, fold_bucket_specs, n_workers=n_inner_workers)
    t_static_cache_s = time.monotonic() - t_sc0

    n_track_b_cand = len(TRACK_B_CANDIDATE_COLS)
    b_name_to_idx = {c: i for i, c in enumerate(TRACK_B_CANDIDATE_COLS)}
    all_name_to_idx = {c: i for i, c in enumerate(WAVE2_ALL_CANDIDATE_COLS)}

    day_offsets_arr = np.array([_offset(d) for d in days], dtype=np.int64)
    selected_horizons = tuple(HORIZON_NAMES_V2) if horizons_subset is None else tuple(horizons_subset)
    horizon_pairs = [(HORIZON_NAMES_V2.index(h), h) for h in selected_horizons]

    def _eval_one_horizon(h_pair: tuple[int, str]) -> dict[str, Any]:
        h_i, h_name = h_pair
        t_h0 = time.monotonic()
        t_exit_ns = exit_decision_ns_v2(dec_ns, h_i)
        ex_b1 = data[f"exit_{h_name}_bid1"].astype(np.float64)
        ex_a1 = data[f"exit_{h_name}_ask1"].astype(np.float64)
        ex_vwap = data[f"exit_{h_name}_vwap_1m"].astype(np.float64)
        ex_vol = data[f"exit_{h_name}_vol_1m"].astype(np.float64)
        ex_nx_b1 = data[f"exit_{h_name}_next_bid1"].astype(np.float64)
        ex_nx_a1 = data[f"exit_{h_name}_next_ask1"].astype(np.float64)
        ex_nx_b_sw = data[f"exit_{h_name}_next_buy_sweep_extra_bp"].astype(np.float64)
        ex_nx_s_sw = data[f"exit_{h_name}_next_sell_sweep_extra_bp"].astype(np.float64)

        ex_1m_buy_lock = (data["exit_lock_flags"] & exit_1m_buy_bit(h_i)) != 0
        ex_1m_sell_lock = (data["exit_lock_flags"] & exit_1m_sell_bit(h_i)) != 0
        ex_nx_buy_lock = (data["exit_lock_flags"] & exit_next_buy_bit(h_i)) != 0
        ex_nx_sell_lock = (data["exit_lock_flags"] & exit_next_sell_bit(h_i)) != 0

        ex_both_ok = np.isfinite(ex_b1) & np.isfinite(ex_a1) & (ex_b1 > 0.0) & (ex_a1 >= ex_b1)
        ex_mid = np.where(ex_both_ok, 0.5 * (ex_b1 + ex_a1), np.nan)
        buy_imm_ok = (ex_b1 > 0.0) & np.isfinite(ex_b1)
        sell_imm_ok = (ex_a1 > 0.0) & np.isfinite(ex_a1)
        ex_1m_no_vol = ~(np.isfinite(ex_vol) & (ex_vol > 0.0) & np.isfinite(ex_vwap) & (ex_vwap > 0.0))
        # 稀疏 F5 顺延查表掩码：多单平仓为卖出（受 sell_lock 约束），空单平仓为买入（受 buy_lock 约束）
        need_f5_b = (~(ex_both_ok | buy_imm_ok)) | ex_1m_sell_lock | ex_nx_sell_lock | ex_1m_no_vol | (~(np.isfinite(ex_nx_b1) & (ex_nx_b1 > 0.0)))
        need_f5_s = (~(ex_both_ok | sell_imm_ok)) | ex_1m_buy_lock | ex_nx_buy_lock | ex_1m_no_vol | (~(np.isfinite(ex_nx_a1) & (ex_nx_a1 > 0.0)))
        n_f5_sparse_b = int(np.count_nonzero(need_f5_b))
        n_f5_sparse_s = int(np.count_nonzero(need_f5_s))

        t_f50 = time.monotonic()
        with ThreadPoolExecutor(max_workers=2) as f5_pool:
            fut_b = f5_pool.submit(
                lookup_f5_settlement_sparse,
                f5_tables, side_tag="buy", need_mask=need_f5_b,
                day_idx=day_idx, t_exit_ns=t_exit_ns, code_id=code_id,
                default_px=np.where(buy_imm_ok, ex_b1, pre_mid),
                ckpt_times_ns=bundle.ckpt_times_ns, cum_adj=bundle.cum_adj, terminal_mark_unadj=bundle.terminal_mark,
            )
            fut_s = f5_pool.submit(
                lookup_f5_settlement_sparse,
                f5_tables, side_tag="sell", need_mask=need_f5_s,
                day_idx=day_idx, t_exit_ns=t_exit_ns, code_id=code_id,
                default_px=np.where(sell_imm_ok, ex_a1, pre_mid),
                ckpt_times_ns=bundle.ckpt_times_ns, cum_adj=bundle.cum_adj, terminal_mark_unadj=bundle.terminal_mark,
            )
            f5_b_day, f5_b_clk, f5_b_clean, f5_b_exec = fut_b.result()
            f5_s_day, f5_s_clk, f5_s_clean, f5_s_exec = fut_s.result()
        t_f5_s = time.monotonic() - t_f50

        buy_clean_px = np.where(ex_both_ok, ex_mid, np.where(buy_imm_ok, ex_b1, f5_b_clean))
        buy_gross_bp = np.where(
            np.isfinite(pre_mid) & (pre_mid > 0.0) & np.isfinite(buy_clean_px) & (buy_clean_px > 0.0),
            (buy_clean_px / pre_mid - 1.0) * 1e4,
            0.0,
        )
        buy_mat_day = np.where(buy_imm_ok, day_idx, f5_b_day).astype(np.int32)
        buy_f5_def = (~buy_imm_ok) | ex_nx_sell_lock | (~(np.isfinite(ex_nx_b1) & (ex_nx_b1 > 0.0)))

        sell_clean_px = np.where(ex_both_ok, ex_mid, np.where(sell_imm_ok, ex_a1, f5_s_clean))
        sell_gross_bp = np.where(
            np.isfinite(pre_mid) & (pre_mid > 0.0) & np.isfinite(sell_clean_px) & (sell_clean_px > 0.0),
            (pre_mid / sell_clean_px - 1.0) * 1e4,
            0.0,
        )
        sell_mat_day = np.where(sell_imm_ok, day_idx, f5_s_day).astype(np.int32)
        sell_f5_def = (~sell_imm_ok) | ex_nx_buy_lock | (~(np.isfinite(ex_nx_a1) & (ex_nx_a1 > 0.0)))

        mat_day_both = np.maximum(buy_mat_day, sell_mat_day)
        resid_bp, _, y_std = compute_fast_clean_residuals(
            day_idx=day_idx, slot_id=slot_id, is_grid=is_grid,
            gross_clean_bp=buy_gross_bp, maturity_day_idx=mat_day_both,
            industry_id=data["ind_id"], log_mcap=data["log_mcap"],
            n_days=n_days, n_slots=n_slots, precomputed_sections=section_map,
        )
        stock_vol_bp = compute_fast_stock_ex_ante_vol_bp(
            day_idx=day_idx, code_id=code_id, slot_id=slot_id, is_grid=is_grid,
            gross_clean_bp=buy_gross_bp, maturity_day_idx=mat_day_both,
            n_days=n_days, n_codes=n_codes, n_slots=n_slots, precomputed_grid_by_slot=grid_by_slot,
        )
        if len(probe_sec) >= 5:
            assert_individual_vol_scaling(stock_vol_bp[probe_sec], np.full(len(probe_sec), "probe_sec", dtype=object))

        oof_resid_copy = resid_bp[eval_grid_mask].astype(np.float64, copy=True) if run_factor_screen else None
        oof_lock_copy = (buy_f5_def | sell_f5_def)[eval_grid_mask].copy() if (run_factor_screen and h_name == "5m") else None

        # 紧凑有效子矩阵（单份 Fortran 列主序供 PrecomputedFoldAdmissionIndex 与双臂联合拟合复用）
        sv_v = stock_vol_bp if all_valid_identity else stock_vol_bp[valid_rows]
        ht_v = half_tick_bp if all_valid_identity else half_tick_bp[valid_rows]
        mdl_v = min_dist_lim_bp if all_valid_identity else min_dist_lim_bp[valid_rows]
        tick_burden_v = (ht_v / np.maximum(sv_v, 3.0)).astype(np.float32)
        signed_lim_vol_v = (mdl_v / np.maximum(sv_v, 3.0)).astype(np.float32)
        all_cand_X_v = np.asfortranarray(
            np.hstack([
                static_b_cand_v,
                np.column_stack([tick_burden_v, late_pm_imb_v, signed_lim_vol_v, hazard_l10_depletion_v]),
                bridge_cand_v,
            ])
        )
        haz_extra_w0_v = np.asfortranarray(np.column_stack([tick_burden_v, signed_lim_vol_v, hazard_l10_depletion_v, board_is_chi_v]))
        haz_extra_w1_v = np.asfortranarray(
            np.column_stack([tick_burden_v, signed_lim_vol_v, hazard_l10_depletion_v, bridge_cand_v[:, bridge_chase_col_idx], board_is_chi_v])
        )
        mat_day_v = mat_day_both if all_valid_identity else mat_day_both[valid_rows]
        resid_v = resid_bp if all_valid_identity else resid_bp[valid_rows]
        y_std_v = y_std if all_valid_identity else y_std[valid_rows]
        buy_f5_v = buy_f5_def if all_valid_identity else buy_f5_def[valid_rows]
        sell_f5_v = sell_f5_def if all_valid_identity else sell_f5_def[valid_rows]
        buy_gross_v = buy_gross_bp if all_valid_identity else buy_gross_bp[valid_rows]
        sell_gross_v = sell_gross_bp if all_valid_identity else sell_gross_bp[valid_rows]

        # 单次建截面粒度 PrecomputedFoldAdmissionIndex（免疫单股永久停牌击穿），W0 前缀精确 BH-FDR 与 W1 全集共用充分统计量
        t_adm0 = time.monotonic()
        adm_idx_w1 = PrecomputedFoldAdmissionIndex(
            day_all_rows=grid_day_all_rows_v, day_slot_rows=grid_day_slot_rows_v,
            mat_day_both=mat_day_v, base_X=base_X_v, cand_X=all_cand_X_v,
            cand_names=WAVE2_ALL_CANDIDATE_COLS, y_resid=resid_v, train_days_str=days,
            fold_first_day_indices=fold_fds_sorted,
            q_threshold=admission_q_threshold, t_threshold=admission_t_threshold,
            n_workers=n_inner_workers,
        )
        t_adm_s = time.monotonic() - t_adm0

        # 复用跨期限静态特征月桶缓存 + 仅对 2 个动态波动率派生列建月桶，精确扣除跨折 F5 未成熟行
        t_ms0 = time.monotonic()
        if is_day_sorted_v and v_day_end is not None:
            excl_by_fold = [
                np.flatnonzero(mat_day_v[:int(v_day_end[fd])] >= fd)
                for fd in fold_fds_sorted
            ]
        else:
            excl_by_fold = [
                np.flatnonzero((day_idx_v < fd) & (mat_day_v >= fd))
                for fd in fold_fds_sorted
            ]
        med_b_all, sd_b_all = base_ms_cache.query_by_excl(excl_by_fold, n_workers=n_inner_workers)
        med_sa, sd_sa = static_aux_ms_cache.query_by_excl(excl_by_fold, n_workers=n_inner_workers)
        med_dyn, sd_dyn = precompute_exact_med_sd_by_fold(
            [tick_burden_v, signed_lim_vol_v], fold_bucket_specs, excl_by_fold, n_workers=2,
        )
        med_cand_all = np.column_stack([
            med_sa[:, :n_static_b],
            med_dyn[:, 0],
            med_sa[:, idx_sa_late],
            med_dyn[:, 1],
            med_sa[:, idx_sa_haz_dep],
            med_sa[:, idx_sa_bridge_lo:idx_sa_bridge_hi],
        ]) if len(fold_fds_sorted) > 0 else np.zeros((0, all_cand_X_v.shape[1]), dtype=np.float64)
        sd_cand_all = np.column_stack([
            sd_sa[:, :n_static_b],
            sd_dyn[:, 0],
            sd_sa[:, idx_sa_late],
            sd_dyn[:, 1],
            sd_sa[:, idx_sa_haz_dep],
            sd_sa[:, idx_sa_bridge_lo:idx_sa_bridge_hi],
        ]) if len(fold_fds_sorted) > 0 else np.ones((0, all_cand_X_v.shape[1]), dtype=np.float64)
        med_hx0_all = np.column_stack([
            med_dyn[:, 0], med_dyn[:, 1], med_sa[:, idx_sa_haz_dep], med_sa[:, idx_sa_chi],
        ]) if len(fold_fds_sorted) > 0 else np.zeros((0, haz_extra_w0_v.shape[1]), dtype=np.float64)
        sd_hx0_all = np.column_stack([
            sd_dyn[:, 0], sd_dyn[:, 1], sd_sa[:, idx_sa_haz_dep], sd_sa[:, idx_sa_chi],
        ]) if len(fold_fds_sorted) > 0 else np.ones((0, haz_extra_w0_v.shape[1]), dtype=np.float64)
        med_hx1_all = np.column_stack([
            med_dyn[:, 0], med_dyn[:, 1], med_sa[:, idx_sa_haz_dep], med_sa[:, idx_sa_chase], med_sa[:, idx_sa_chi],
        ]) if len(fold_fds_sorted) > 0 else np.zeros((0, haz_extra_w1_v.shape[1]), dtype=np.float64)
        sd_hx1_all = np.column_stack([
            sd_dyn[:, 0], sd_dyn[:, 1], sd_sa[:, idx_sa_haz_dep], sd_sa[:, idx_sa_chase], sd_sa[:, idx_sa_chi],
        ]) if len(fold_fds_sorted) > 0 else np.ones((0, haz_extra_w1_v.shape[1]), dtype=np.float64)
        del med_sa, sd_sa, med_dyn, sd_dyn, excl_by_fold
        t_med_pre_s = time.monotonic() - t_ms0

        # 预先串行查询全部月折准入清单（约 0.02s），确保计数器确定性并提前释放 adm_idx_w1 内存
        eval_month_set = set(eval_months)
        fold_tasks: list[dict[str, Any]] = []
        for ym in all_fit_months:
            fd = month_first_day_idx[ym]
            te_v = fold_te_v_indices[ym]
            te_full = fold_te_indices[ym]
            if len(te_v) == 0:
                continue
            if is_day_sorted_v and v_day_end is not None:
                p_end = int(v_day_end[fd])
                mat_pref = mat_day_v[:p_end]
                p_mask_raw = mat_pref < fd
                n_tr_fold = int(np.count_nonzero(p_mask_raw))
                cross_trunc = p_end - n_tr_fold
                if n_tr_fold < 200:
                    continue
                p_mask = None if cross_trunc == 0 else p_mask_raw
                tr_idx_arg = None
            else:
                tr_base_v = day_idx_v < fd
                tr_mat_v = tr_base_v & (mat_day_v < fd)
                tr_idx_arg = np.flatnonzero(tr_mat_v)
                n_tr_fold = len(tr_idx_arg)
                cross_trunc = int(np.count_nonzero(tr_base_v)) - n_tr_fold
                if n_tr_fold < 200:
                    continue
                p_end = None
                p_mask = None

            adm_cols_w0, _det_w0 = admit_fold_prefix(adm_idx_w1, fd, n_track_b_cand)
            adm_cols_w1, det_w1 = adm_idx_w1.admit_fold(fd)
            b_pos = fd_to_bucket_pos.get(fd)
            pre_ms = (
                (
                    med_b_all[b_pos], sd_b_all[b_pos],
                    med_cand_all[b_pos], sd_cand_all[b_pos],
                    med_hx0_all[b_pos], sd_hx0_all[b_pos],
                    med_hx1_all[b_pos], sd_hx1_all[b_pos],
                )
                if b_pos is not None
                else None
            )
            fold_tasks.append({
                "ym": ym,
                "fd": fd,
                "te_v": te_v,
                "te_full": te_full,
                "tr_idx": tr_idx_arg,
                "prefix_end": p_end,
                "prefix_mask": p_mask,
                "precomputed_med_sd": pre_ms,
                "n_tr_fold": int(n_tr_fold),
                "cross_trunc": cross_trunc,
                "adm_cols_w0": adm_cols_w0,
                "adm_cols_w1": adm_cols_w1,
                "idx_w0": [b_name_to_idx[c] for c in adm_cols_w0],
                "idx_w1": [all_name_to_idx[c] for c in adm_cols_w1],
                "w1_train_days": det_w1.get("n_train_days", 0),
                "is_eval_month": ym in eval_month_set,
            })

        adm_cache_diag = {
            "open_rows_filtered": adm_idx_w1.open_rows_filtered,
            "static_sections": adm_idx_w1.static_sections_computed,
            "dynamic_sections": adm_idx_w1.dynamic_sections_computed,
            "cache_hits": adm_idx_w1.admit_cache_hit_folds,
            "cache_fallbacks": adm_idx_w1.admit_fallback_folds,
        }
        del adm_idx_w1

        # U3 严格 <first_day_k 事前双端扫单垫与退出槽位半价差表
        cost_tables_by_fd = compute_ex_ante_roundtrip_cost_tables(
            day_idx=day_idx, mat_day_both=mat_day_both,
            market_board=data["market_board"], slot_id=slot_id,
            base_valid_mask=base_valid_mask,
            entry_next_buy_locked=e_nx_b_lock, entry_next_sell_locked=e_nx_s_lock,
            entry_buy_sweep_extra_bp=data["entry_buy_sweep_extra_bp"].astype(np.float64),
            entry_sell_sweep_extra_bp=data["entry_sell_sweep_extra_bp"].astype(np.float64),
            exit_next_bid1=ex_nx_b1, exit_next_ask1=ex_nx_a1,
            exit_next_buy_locked=ex_nx_buy_lock, exit_next_sell_locked=ex_nx_sell_lock,
            exit_next_buy_sweep_extra_bp=ex_nx_b_sw, exit_next_sell_sweep_extra_bp=ex_nx_s_sw,
            horizon_idx=h_i, book_depth=book_depth,
            fold_first_day_indices=list(eval_fold_first_day_idx.values()),
            n_slots=n_slots,
        )

        # 全扩展月折并行拟合（每折互不重叠只读共享只读数组，返回后在主线程按固定月序写回，与线程数严格无关）
        n_all = len(day_idx)
        pred_w0 = np.full(n_all, np.nan, dtype=np.float64)
        pred_w1 = np.full(n_all, np.nan, dtype=np.float64)
        has_true_oof = np.zeros(n_all, dtype=bool)
        p_lock_w0_b = np.zeros(n_all, dtype=np.float64)
        p_lock_w0_s = np.zeros(n_all, dtype=np.float64)
        p_lock_w1_b = np.zeros(n_all, dtype=np.float64)
        p_lock_w1_s = np.zeros(n_all, dtype=np.float64)
        loss_b_arr = np.zeros(n_all, dtype=np.float64)
        loss_s_arr = np.zeros(n_all, dtype=np.float64)

        ex_ante_en_sw_b = np.zeros(n_all, dtype=np.float64)
        ex_ante_en_sw_s = np.zeros(n_all, dtype=np.float64)
        ex_ante_ex_hs = np.zeros(n_all, dtype=np.float64)
        ex_ante_ex_sw_b = np.zeros(n_all, dtype=np.float64)
        ex_ante_ex_sw_s = np.zeros(n_all, dtype=np.float64)

        eff_fold_w = max(1, min(int(n_fold_workers), max(1, len(fold_tasks))))
        inner_col_w = 1 if eff_fold_w >= 4 else max(1, min(4, int(n_inner_workers) // eff_fold_w))

        def _run_one_fold_task(task: dict[str, Any]) -> tuple[dict[str, Any], tuple[Any, ...]]:
            res = fit_predict_wave2_dual_arm_fold(
                base_X=base_X_v,
                all_cand_X=all_cand_X_v,
                n_track_b_cand=n_track_b_cand,
                haz_extra_w0=haz_extra_w0_v,
                haz_extra_w1=haz_extra_w1_v,
                haz_base_idx=base_hazard_idx,
                adm_idx_w0=task["idx_w0"],
                adm_idx_w1=task["idx_w1"],
                te_idx=task["te_v"],
                y_std=y_std_v,
                buy_f5_def=buy_f5_v,
                sell_f5_def=sell_f5_v,
                buy_gross_bp=buy_gross_v,
                sell_gross_bp=sell_gross_v,
                tr_idx=task["tr_idx"],
                prefix_end=task["prefix_end"],
                prefix_mask=task["prefix_mask"],
                precomputed_med_sd=task["precomputed_med_sd"],
                n_col_workers=inner_col_w,
            )
            return task, res

        fold_audit_h: list[dict[str, Any]] = []
        fit_timings: dict[str, float] = {}
        t_fit0 = time.monotonic()
        if eff_fold_w == 1 or len(fold_tasks) <= 1:
            fold_results = [_run_one_fold_task(t) for t in fold_tasks]
        else:
            # 按训练行数降序（LPT 调度）派发给线程池以消除尾部大折长尾等待，回收后按原月序归并保证逐位确定性
            lpt_indexed = sorted(enumerate(fold_tasks), key=lambda kv: -int(kv[1]["n_tr_fold"]))
            with ThreadPoolExecutor(max_workers=eff_fold_w) as fpool:
                lpt_out = list(fpool.map(lambda kv: (kv[0], _run_one_fold_task(kv[1])), lpt_indexed))
            lpt_out.sort(key=lambda kv: kv[0])
            fold_results = [res for _, res in lpt_out]

        for task, (p0, p1, p0_b, p0_s, p1_b, p1_s, lb1, ls1, fa0, fa1, local_t) in fold_results:
            te_full = task["te_full"]
            pred_w0[te_full] = p0
            pred_w1[te_full] = p1
            has_true_oof[te_full] = True
            p_lock_w0_b[te_full], p_lock_w0_s[te_full] = p0_b, p0_s
            p_lock_w1_b[te_full], p_lock_w1_s[te_full] = p1_b, p1_s
            loss_b_arr[te_full], loss_s_arr[te_full] = lb1, ls1
            for tk, tv in local_t.items():
                fit_timings[tk] = fit_timings.get(tk, 0.0) + float(tv)

            if task["is_eval_month"]:
                fd = task["fd"]
                ct = cost_tables_by_fd[fd]
                tb = data["market_board"][te_full]
                ts = slot_id[te_full]
                ex_ante_en_sw_b[te_full] = ct["entry_sweep_buy_bp"][tb, ts]
                ex_ante_en_sw_s[te_full] = ct["entry_sweep_sell_bp"][tb, ts]
                ex_ante_ex_hs[te_full] = ct["exit_half_spread_bp"][tb, ts]
                ex_ante_ex_sw_b[te_full] = ct["exit_sweep_buy_bp"][tb, ts]
                ex_ante_ex_sw_s[te_full] = ct["exit_sweep_sell_bp"][tb, ts]

                fold_audit_h.append({
                    "fold_month": task["ym"],
                    "first_day_k": days[fd],
                    "cross_fold_f5_truncated_rows": int(task["cross_trunc"]),
                    "arm_w0_admitted_count": len(task["adm_cols_w0"]),
                    "arm_w0_admitted": task["adm_cols_w0"],
                    "arm_w0_tree_audit": fa0,
                    "arm_w1_admitted_count": len(task["adm_cols_w1"]),
                    "arm_w1_admitted": task["adm_cols_w1"],
                    "arm_w1_bridge_admitted": [c for c in task["adm_cols_w1"] if c in TRACK_C_BRIDGE_CANDIDATE_COLS],
                    "arm_w1_tree_audit": fa1,
                    "arm_w1_train_days": task["w1_train_days"],
                })

        t_fit_s = time.monotonic() - t_fit0
        del fold_results, fold_tasks, all_cand_X_v, haz_extra_w0_v, haz_extra_w1_v

        # U3 月折分 grid/wakeup 单调 PAVA + 台阶块 Newey-West HAC(lag=5) 95% 置信下界
        t_pava0 = time.monotonic()
        cal_w0_lcb, cal_w0_pt, pava_audit_w0 = calibrate_monthly_fold_pava_lcb(
            day_idx=day_idx, maturity_day_idx=mat_day_both, is_grid=is_grid,
            raw_score=pred_w0, has_true_oof=has_true_oof, y_std=y_std,
            fold_first_day_indices=eval_fold_first_day_idx,
            fold_te_indices=eval_fold_te_indices,
            min_history=pava_min_history, min_block_days=pava_min_block_days,
        )
        cal_w1_lcb, cal_w1_pt, pava_audit_w1 = calibrate_monthly_fold_pava_lcb(
            day_idx=day_idx, maturity_day_idx=mat_day_both, is_grid=is_grid,
            raw_score=pred_w1, has_true_oof=has_true_oof, y_std=y_std,
            fold_first_day_indices=eval_fold_first_day_idx,
            fold_te_indices=eval_fold_te_indices,
            min_history=pava_min_history, min_block_days=pava_min_block_days,
        )
        t_pava_s = time.monotonic() - t_pava0

        # U2 盘口确认唤醒过滤掩码（统计口径对齐当前评估窗口 eval_mask，含事前流动性门槛 prior_liq >= 2x 委托量）
        u2_allow_buy_all, u2_allow_sell_all, _ = compute_u2_wakeup_side_mask(
            is_grid=is_grid,
            base_valid_mask=base_valid_mask,
            spread_bp=spread_bp,
            max_spread_cap=max_spread_cap,
            snap_l10_imb=l10_imb,
            snap_flow_signed_15s=flow_15s,
            snap_book_slope_buy=slope_buy,
            snap_book_slope_sell=slope_sell,
            dist_to_limit_up_bp=dist_up_bp,
            dist_to_limit_down_bp=dist_dn_bp,
            ex_ante_entry_sweep_buy_bp=ex_ante_en_sw_b,
            ex_ante_entry_sweep_sell_bp=ex_ante_en_sw_s,
            prior_liq_rmb=prior_liq,
        )
        w_eval_elig = (~is_grid[elig_eval_idx])
        u2_b_w = w_eval_elig & u2_allow_buy_all[elig_eval_idx]
        u2_s_w = w_eval_elig & u2_allow_sell_all[elig_eval_idx]
        pliq_eval_elig = prior_liq[elig_eval_idx]
        u2_stats = {
            "total_wakeup_eligible_rows": int(np.sum(w_eval_elig)),
            "u2_confirmed_wakeup_buy_rows": int(np.sum(u2_b_w)),
            "u2_confirmed_wakeup_sell_rows": int(np.sum(u2_s_w)),
            "u2_confirmed_wakeup_any_rows": int(np.sum(u2_b_w | u2_s_w)),
            "u2_rejected_wakeup_rows": int(np.sum(w_eval_elig & ~(u2_b_w | u2_s_w))),
            "u2_rejected_thin_prior_liq_rows": int(
                np.sum(w_eval_elig & ~(np.isfinite(pliq_eval_elig) & (pliq_eval_elig >= U2_MIN_PRIOR_LIQ_RMB)))
            ),
        }

        # 预计算 eval 资格子集上的双端成本与在途释放绝对时戳（严格与冻结 causal_next_snap_taker 及 60s 平仓回执窗对齐）
        stock_vol_elig = stock_vol_bp[elig_eval_idx]
        loss_b_elig = loss_b_arr[elig_eval_idx]
        loss_s_elig = loss_s_arr[elig_eval_idx]
        tick_elig = half_tick_bp[elig_eval_idx]

        # 双端闭环事前成本：
        # half_spread_bp = 到达半价差(含1分钱Tick地板) + 事前建仓10万十档扫单垫
        # extra_depth_bp = 目标退出槽位事前预期半价差(含1分钱Tick地板) + 事前退出10万十档扫单垫
        u3_hs_buy_elig = arrival_hs_elig + ex_ante_en_sw_b[elig_eval_idx]
        u3_hs_sell_elig = arrival_hs_elig + ex_ante_en_sw_s[elig_eval_idx]
        u3_ex_buy_elig = np.maximum(ex_ante_ex_hs[elig_eval_idx], tick_elig) + ex_ante_ex_sw_b[elig_eval_idx]
        u3_ex_sell_elig = np.maximum(ex_ante_ex_hs[elig_eval_idx], tick_elig) + ex_ante_ex_sw_s[elig_eval_idx]

        # 构造在途释放绝对时戳：多单平仓受 sell_lock 约束、空单平仓受 buy_lock 约束；
        # 即时平仓统一按 [t_exit, t_exit + 60s] 平仓回执上界释放（F5 顺延不早于该上界），确保回执窗内零前视且冻结内核 blocked_overlap_count == 0
        ex_nx_b_imm = np.isfinite(ex_nx_b1[elig_eval_idx]) & (ex_nx_b1[elig_eval_idx] > 0.0) & (~ex_nx_sell_lock[elig_eval_idx])
        ex_nx_s_imm = np.isfinite(ex_nx_a1[elig_eval_idx]) & (ex_nx_a1[elig_eval_idx] > 0.0) & (~ex_nx_buy_lock[elig_eval_idx])
        ex_ack_abs_elig = day_offsets_arr[day_idx[elig_eval_idx]] + np.minimum(DAY - 1, t_exit_ns[elig_eval_idx] + 60 * SECOND_NS)
        f5_b_abs_elig = np.where(
            f5_b_day[elig_eval_idx] < n_days,
            day_offsets_arr[np.minimum(f5_b_day[elig_eval_idx], n_days - 1)] + f5_b_clk[elig_eval_idx],
            day_offsets_arr[-1] + DAY - 1,
        )
        f5_s_abs_elig = np.where(
            f5_s_day[elig_eval_idx] < n_days,
            day_offsets_arr[np.minimum(f5_s_day[elig_eval_idx], n_days - 1)] + f5_s_clk[elig_eval_idx],
            day_offsets_arr[-1] + DAY - 1,
        )
        rel_buy_elig = np.where(ex_nx_b_imm, ex_ack_abs_elig, np.maximum(ex_ack_abs_elig, f5_b_abs_elig))
        rel_sell_elig = np.where(ex_nx_s_imm, ex_ack_abs_elig, np.maximum(ex_ack_abs_elig, f5_s_abs_elig))

        # 与冻结 eval_kernel.causal_next_snap_taker 及 _rows_to_signal_events 逐位一致的 t0+3s 未成交事后回报字段
        # （严禁在当刻 t1 候选筛选/配平中读取，仅在未来截点 t_now_abs > entry_ack_abs_ns 触发因果回滚）
        dec_elig = dec_ns[elig_eval_idx]
        tex_elig = t_exit_ns[elig_eval_idx]
        enx_av_raw_elig = data["entry_next_avail_ns"][elig_eval_idx]
        enx_av_invalid_elig = (enx_av_raw_elig <= dec_elig) | (enx_av_raw_elig >= tex_elig)
        enx_av_eff_elig = np.where(enx_av_invalid_elig, dec_elig + 3 * SECOND_NS, enx_av_raw_elig)
        entry_ack_abs_elig = day_offsets_arr[day_idx[elig_eval_idx]] + enx_av_eff_elig
        enx_b1_elig = data["entry_next_bid1"][elig_eval_idx].astype(np.float64)
        enx_a1_elig = data["entry_next_ask1"][elig_eval_idx].astype(np.float64)
        enx_quote_invalid_elig = (
            (~np.isfinite(enx_b1_elig))
            | (~np.isfinite(enx_a1_elig))
            | (enx_b1_elig <= 0.0)
            | (enx_a1_elig <= 0.0)
            | (enx_a1_elig < enx_b1_elig)
        )
        entry_failed_buy_elig = e_nx_b_lock[elig_eval_idx] | enx_av_invalid_elig | enx_quote_invalid_elig
        entry_failed_sell_elig = e_nx_s_lock[elig_eval_idx] | enx_av_invalid_elig | enx_quote_invalid_elig

        is_grid_elig = is_grid[elig_eval_idx]
        u2_buy_elig = u2_allow_buy_all[elig_eval_idx]
        u2_sell_elig = u2_allow_sell_all[elig_eval_idx]

        def _compute_edges_and_select(
            *,
            cal_z: np.ndarray,
            p_l_b: np.ndarray,
            p_l_s: np.ndarray,
            use_u2_wake: bool,
            grid_only: bool,
            use_u3_fullcost: bool,
            use_u4_beta_pair: bool,
        ) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, Any] | None]:
            if len(elig_eval_idx) == 0:
                return np.empty(0, dtype=np.int64), np.empty(0, dtype=bool), np.empty(0, dtype=np.float64), None
            cz = cal_z[elig_eval_idx]
            hs_b = u3_hs_buy_elig if use_u3_fullcost else arrival_hs_elig
            hs_s = u3_hs_sell_elig if use_u3_fullcost else arrival_hs_elig
            ed_b = u3_ex_buy_elig if use_u3_fullcost else 0.0
            ed_s = u3_ex_sell_elig if use_u3_fullcost else 0.0

            if grid_only:
                al_b = is_grid_elig
                al_s = is_grid_elig
            elif use_u2_wake:
                al_b = u2_buy_elig
                al_s = u2_sell_elig
            else:
                al_b = np.ones(len(elig_eval_idx), dtype=bool)
                al_s = np.ones(len(elig_eval_idx), dtype=bool)

            # 数学必然零损剪枝：仅对允许侧且 |z|*vol > FEE_BP 的活跃子集调用冻结 restore_stock_net_edge_bp
            act_idx, e_buy_act, e_sell_act = restore_dual_side_net_edges_pruned(
                cal_z=cz,
                stock_vol_bp=stock_vol_elig,
                sec_code=sec_code_elig,
                allow_buy=al_b,
                allow_sell=al_s,
                fee_bp=FEE_BP,
                half_spread_buy_bp=hs_b,
                half_spread_sell_bp=hs_s,
                extra_depth_buy_bp=ed_b,
                extra_depth_sell_bp=ed_s,
                lock_prob_buy=p_l_b[elig_eval_idx],
                lock_prob_sell=p_l_s[elig_eval_idx],
                lock_cond_loss_buy_bp=loss_b_elig,
                lock_cond_loss_sell_bp=loss_s_elig,
            )

            if len(act_idx) == 0:
                if use_u4_beta_pair:
                    return select_u4_beta_paired_events(
                        cand_indices=np.empty(0, dtype=np.int64),
                        day_idx=day_idx, days=days, code_id=code_id, all_codes=all_codes,
                        market_board=data["market_board"], decision_at_ns=dec_ns, exit_decision_at_ns=t_exit_ns,
                        pre_bid1=pre_b1, pre_ask1=pre_a1, prior_liq_rmb=prior_liq, beta_20d=beta_20d,
                        edge_buy_bp=e_buy_act, edge_sell_bp=e_sell_act,
                        allow_buy=np.empty(0, dtype=bool), allow_sell=np.empty(0, dtype=bool),
                        release_abs_buy_ns=np.empty(0, dtype=np.int64), release_abs_sell_ns=np.empty(0, dtype=np.int64),
                        beta_imbalance_tol_ratio=beta_imbalance_tol_ratio,
                    )
                return np.empty(0, dtype=np.int64), np.empty(0, dtype=bool), np.empty(0, dtype=np.float64), None

            cand_act = elig_eval_idx[act_idx]
            al_b_act = al_b[act_idx]
            al_s_act = al_s[act_idx]
            if use_u4_beta_pair:
                return select_u4_beta_paired_events(
                    cand_indices=cand_act,
                    day_idx=day_idx, days=days, code_id=code_id, all_codes=all_codes,
                    market_board=data["market_board"], decision_at_ns=dec_ns, exit_decision_at_ns=t_exit_ns,
                    pre_bid1=pre_b1, pre_ask1=pre_a1, prior_liq_rmb=prior_liq, beta_20d=beta_20d,
                    edge_buy_bp=e_buy_act, edge_sell_bp=e_sell_act, allow_buy=al_b_act, allow_sell=al_s_act,
                    release_abs_buy_ns=rel_buy_elig[act_idx], release_abs_sell_ns=rel_sell_elig[act_idx],
                    entry_ack_abs_ns=entry_ack_abs_elig[act_idx],
                    entry_failed_buy=entry_failed_buy_elig[act_idx],
                    entry_failed_sell=entry_failed_sell_elig[act_idx],
                    beta_imbalance_tol_ratio=beta_imbalance_tol_ratio,
                )

            # 非配对分支：单边净边际 > 0，同股同刻互斥选更优一侧
            eff_b = np.where(al_b_act, e_buy_act, -1e9)
            eff_s = np.where(al_s_act, e_sell_act, -1e9)
            best_edge = np.maximum(eff_b, eff_s)
            pick = best_edge > 0.0
            sel_rows = cand_act[pick]
            sel_is_buy = eff_b[pick] >= eff_s[pick]
            sel_scores = best_edge[pick]
            return sel_rows, sel_is_buy, sel_scores, None

        def _rows_to_signal_events(
            sel: np.ndarray,
            side_is_buy: np.ndarray,
            sel_scores: np.ndarray,
        ) -> tuple[list[SignalEvent], list[SignalEvent]]:
            if len(sel) == 0:
                return [], []
            d_l = day_idx[sel].tolist()
            c_l = code_id[sel].tolist()
            b_l = data["market_board"][sel].tolist()
            dec_l = dec_ns[sel].tolist()
            av_l = avail_ns[sel].tolist()
            ex_ns_l = t_exit_ns[sel].tolist()
            pb1_l = pre_b1[sel].tolist()
            pa1_l = pre_a1[sel].tolist()
            pmid_l = pre_mid[sel].tolist()
            pliq_l = prior_liq[sel].tolist()
            e1v_l = data["entry_1m_vwap"][sel].tolist()
            e1vol_l = data["entry_1m_volume"][sel].tolist()
            exv_l = ex_vwap[sel].tolist()
            exvol_l = ex_vol[sel].tolist()
            exb1_l = ex_b1[sel].tolist()
            exa1_l = ex_a1[sel].tolist()
            exnxb1_l = ex_nx_b1[sel].tolist()
            exnxa1_l = ex_nx_a1[sel].tolist()
            exnxbsw_l = ex_nx_b_sw[sel].tolist()
            exnxssw_l = ex_nx_s_sw[sel].tolist()
            enxav_l = data["entry_next_avail_ns"][sel].tolist()
            enxb1_l = data["entry_next_bid1"][sel].tolist()
            enxa1_l = data["entry_next_ask1"][sel].tolist()
            enxbsw_l = data["entry_buy_sweep_extra_bp"][sel].tolist()
            enxssw_l = data["entry_sell_sweep_extra_bp"][sel].tolist()
            einb_l = e_in_b_lock[sel].tolist()
            eins_l = e_in_s_lock[sel].tolist()
            enxb_l = e_nx_b_lock[sel].tolist()
            enxs_l = e_nx_s_lock[sel].tolist()
            ex1b_l = ex_1m_buy_lock[sel].tolist()
            ex1s_l = ex_1m_sell_lock[sel].tolist()
            exnb_l = ex_nx_buy_lock[sel].tolist()
            exns_l = ex_nx_sell_lock[sel].tolist()
            f5bd_l = f5_b_day[sel].tolist()
            f5sd_l = f5_s_day[sel].tolist()
            f5bc_l = f5_b_clk[sel].tolist()
            f5sc_l = f5_s_clk[sel].tolist()
            f5be_l = f5_b_exec[sel].tolist()
            f5se_l = f5_s_exec[sel].tolist()
            tm_l = bundle.terminal_mark[day_idx[sel], code_id[sel]].tolist()
            is_b_l = side_is_buy.tolist()
            sc_l = sel_scores.tolist()

            ev_std: list[SignalEvent] = []
            ev_nx: list[SignalEvent] = []
            for k_p in range(len(sel)):
                is_b = bool(is_b_l[k_p])
                side_s = "buy" if is_b else "sell"
                d_str = days[d_l[k_p]]
                c_str = all_codes[c_l[k_p]]
                b_str = BOARD_CODES_V2[b_l[k_p]]
                t_d_ns = dec_l[k_p]
                t_av_ns = av_l[k_p]
                t_ex_ns = ex_ns_l[k_p]
                sc_v = float(sc_l[k_p])

                f5_d_i = f5bd_l[k_p] if is_b else f5sd_l[k_p]
                f5_d_str = "open" if f5_d_i >= n_days else days[f5_d_i]
                f5_clk_i = f5bc_l[k_p] if is_b else f5sc_l[k_p]
                f5_px_val = float(f5be_l[k_p] if is_b else f5se_l[k_p])
                tm_px = float(tm_l[k_p])
                if not (math.isfinite(tm_px) and tm_px > 0.0):
                    tm_px = float(pmid_l[k_p])
                f5_px_clean = f5_px_val if (math.isfinite(f5_px_val) and f5_px_val > 0.0) else tm_px

                ev_std.append(SignalEvent(
                    date=d_str, code=c_str, side=side_s, score=sc_v,
                    max_feature_available_at_ns=t_av_ns, decision_at_ns=t_d_ns,
                    exec_window_start_ns=t_d_ns + 1, exec_window_end_ns=t_d_ns + 60 * SECOND_NS,
                    exit_decision_at_ns=t_ex_ns,
                    pre_bid1=float(pb1_l[k_p]), pre_ask1=float(pa1_l[k_p]),
                    prior_20d_3m_turnover_median_rmb=float(pliq_l[k_p]),
                    pre_halted=False, board=b_str,
                    entry_1m_vwap=float(e1v_l[k_p]), entry_1m_volume=float(e1vol_l[k_p]),
                    entry_1m_locked=bool(einb_l[k_p] if is_b else eins_l[k_p]),
                    exit_1m_vwap=float(exv_l[k_p]), exit_1m_volume=float(exvol_l[k_p]),
                    exit_1m_locked=bool(ex1s_l[k_p] if is_b else ex1b_l[k_p]),
                    exit_bid1=float(exb1_l[k_p]), exit_ask1=float(exa1_l[k_p]),
                    exit_halted=False, adj_ratio=1.0,
                    f5_exit_price=f5_px_clean, f5_exit_date=f5_d_str, f5_exit_clock_ns=f5_clk_i,
                    delisted=False, terminal_mark_price=tm_px,
                ))

                nx_av = enxav_l[k_p]
                nx_locked_side = bool(enxb_l[k_p] if is_b else enxs_l[k_p])
                if nx_av <= t_d_ns or nx_av >= t_ex_ns:
                    nx_av = t_d_ns + 3 * SECOND_NS
                    nx_locked_side = True
                # 多单平仓为卖出（扫 Bid 盘 -> exns_l）；空单平仓为买入（扫 Ask 盘 -> exnb_l）
                ex_nx_locked_side = bool(exns_l[k_p] if is_b else exnb_l[k_p])
                ev_nx.append(SignalEvent(
                    date=d_str, code=c_str, side=side_s, score=sc_v,
                    max_feature_available_at_ns=t_av_ns, decision_at_ns=t_d_ns,
                    exec_window_start_ns=t_d_ns + 1, exec_window_end_ns=t_d_ns + 60 * SECOND_NS,
                    exit_decision_at_ns=t_ex_ns,
                    pre_bid1=float(pb1_l[k_p]), pre_ask1=float(pa1_l[k_p]),
                    prior_20d_3m_turnover_median_rmb=float(pliq_l[k_p]),
                    pre_halted=False, board=b_str,
                    exit_bid1=0.0 if (is_b and ex_nx_locked_side) else float(exnxb1_l[k_p]),
                    exit_ask1=0.0 if ((not is_b) and ex_nx_locked_side) else float(exnxa1_l[k_p]),
                    exit_halted=False,
                    next_snap_avail_ns=nx_av,
                    next_snap_bid1=float(enxb1_l[k_p]),
                    next_snap_ask1=float(enxa1_l[k_p]),
                    next_snap_locked=nx_locked_side,
                    entry_book_sweep_extra_bp=float(enxbsw_l[k_p] if is_b else enxssw_l[k_p]),
                    exit_book_sweep_extra_bp=float(exnxssw_l[k_p] if is_b else exnxbsw_l[k_p]),
                    adj_ratio=1.0,
                    f5_exit_price=f5_px_clean, f5_exit_date=f5_d_str, f5_exit_clock_ns=f5_clk_i,
                    delisted=False, terminal_mark_price=tm_px,
                ))
            return ev_std, ev_nx

        # 0-OOF 预热基准模式：绝不触碰冻结 OOF eval_kernel（后者硬拦 <2024-07-01），仅验证全链路速度、U2/U3/U4 配平守恒
        if skip_frozen_eval_kernel_for_warmup:
            t_u40 = time.monotonic()
            r_w0, b_w0, s_w0, aud_w0 = _compute_edges_and_select(
                cal_z=cal_w0_lcb, p_l_b=p_lock_w0_b, p_l_s=p_lock_w0_s,
                use_u2_wake=True, grid_only=False, use_u3_fullcost=True, use_u4_beta_pair=True,
            )
            r_w1, b_w1, s_w1, aud_w1 = _compute_edges_and_select(
                cal_z=cal_w1_lcb, p_l_b=p_lock_w1_b, p_l_s=p_lock_w1_s,
                use_u2_wake=True, grid_only=False, use_u3_fullcost=True, use_u4_beta_pair=True,
            )
            t_u4_s = time.monotonic() - t_u40
            wall_h = time.monotonic() - t_h0
            return {
                "h_name": h_name,
                "summary": {
                    "horizon": h_name,
                    "warmup_0oof_only": True,
                    "eval_wall_s": wall_h,
                    "stage_timings_s": {
                        "f5": t_f5_s,
                        "f5_sparse_buy_rows": n_f5_sparse_b,
                        "f5_sparse_sell_rows": n_f5_sparse_s,
                        "adm_pre": t_adm_s,
                        "med_sd_pre": t_med_pre_s,
                        "fold_fit": t_fit_s,
                        "pava_lcb": t_pava_s,
                        "u4_pairing": t_u4_s,
                        "n_fold_workers": int(eff_fold_w),
                        **{f"fit_{k}_cpu_sum": float(v) for k, v in fit_timings.items()},
                    },
                    "admission_cache_diag": adm_cache_diag,
                    "u2_wakeup_stats": u2_stats,
                    "pava_lcb_w0": pava_audit_w0,
                    "pava_lcb_w1": pava_audit_w1,
                    "arm_w0_selected_count": int(len(r_w0)),
                    "arm_w1_selected_count": int(len(r_w1)),
                    "arm_w0_beta_neutrality_audit": aud_w0,
                    "arm_w1_beta_neutrality_audit": aud_w1,
                },
                "fold_audit": fold_audit_h,
                "oof_resid": None,
                "oof_lock": None,
                "primary_cmp": None,
            }

        # 正式 OOF 评估：构造 Arm W0/W1（含 grid18_only 切片）+ 五阶正交机制消融
        t_ev0 = time.monotonic()
        arm_specs: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray, bool, bool, bool, bool]] = {
            "arm_w0": (cal_w0_lcb, p_lock_w0_b, p_lock_w0_s, True, False, True, True),
            "arm_w1": (cal_w1_lcb, p_lock_w1_b, p_lock_w1_s, True, False, True, True),
            "arm_w0_grid18_only": (cal_w0_lcb, p_lock_w0_b, p_lock_w0_s, False, True, True, True),
            "arm_w1_grid18_only": (cal_w1_lcb, p_lock_w1_b, p_lock_w1_s, False, True, True, True),
        }
        if run_ablation_ladder:
            arm_specs["B1_raw"] = (cal_w0_pt, p_lock_w0_b, p_lock_w0_s, False, False, False, False)
            arm_specs["plus_U2_l10_wake"] = (cal_w0_pt, p_lock_w0_b, p_lock_w0_s, True, False, False, False)
            arm_specs["plus_U3_fullcost_pava_lcb"] = (cal_w0_lcb, p_lock_w0_b, p_lock_w0_s, True, False, True, False)
            # plus_U4_beta_paired == arm_w0; plus_U5_dual_base == arm_w1 (严格零重复计算!)

        arm_events: dict[str, tuple[list[SignalEvent], list[SignalEvent]]] = {}
        arm_is_grid: dict[str, np.ndarray] = {}
        arm_beta_audits: dict[str, dict[str, Any] | None] = {}
        for a_name, (cz, plb, pls, u2_f, g_only, u3_f, u4_f) in arm_specs.items():
            r_sel, b_sel, s_sel, b_aud = _compute_edges_and_select(
                cal_z=cz, p_l_b=plb, p_l_s=pls,
                use_u2_wake=u2_f, grid_only=g_only, use_u3_fullcost=u3_f, use_u4_beta_pair=u4_f,
            )
            arm_events[a_name] = _rows_to_signal_events(r_sel, b_sel, s_sel)
            arm_is_grid[a_name] = is_grid[r_sel]
            arm_beta_audits[a_name] = b_aud

        # 通过冻结 eval_kernel 对全部臂与切片做 stage3_100k_compromise + stage2_unit 双仓位评价
        mode_results: dict[str, Any] = {}
        primary_cmp_local: dict[str, Any] | None = None
        ladder_reports_s3: dict[str, DualAnchorReport] = {}
        ladder_daily_series_s3: dict[str, dict[str, Any]] = {}
        slices_s3: dict[str, Any] = {}

        for p_mode in ("stage3_100k_compromise", "stage2_unit"):
            rep_w0 = _evaluate_dual_with_exact_next_snap(
                events_standard=arm_events["arm_w0"][0],
                events_next_snap=arm_events["arm_w0"][1],
                oof_dates=eval_dates, book_depth=book_depth, position_mode=p_mode,
            )
            rep_w1 = _evaluate_dual_with_exact_next_snap(
                events_standard=arm_events["arm_w1"][0],
                events_next_snap=arm_events["arm_w1"][1],
                oof_dates=eval_dates, book_depth=book_depth, position_mode=p_mode,
            )
            cmp = compare_dual_anchor_reports(
                rep_w0, rep_w1,
                baseline_gating=WAVE2_SYMMETRIC_GATING,
                candidate_gating=WAVE2_SYMMETRIC_GATING,
                varied_dimension="features",
            )
            if p_mode == "stage3_100k_compromise":
                assert rep_w0.causal_next_snap_taker is not None and rep_w1.causal_next_snap_taker is not None
                cmp["causal_next_snap_taker_account_daily_pnl_delta"] = paired_daily_hac(
                    eval_dates,
                    rep_w0.causal_next_snap_taker.account_daily_pnl_bp,
                    rep_w1.causal_next_snap_taker.account_daily_pnl_bp,
                )
                ladder_reports_s3["plus_U4_beta_paired"] = rep_w0
                ladder_reports_s3["plus_U5_dual_base"] = rep_w1
                ladder_daily_series_s3["arm_w0"] = extract_daily_account_and_side_series(
                    events_next_snap=arm_events["arm_w0"][1], full_report=rep_w0, book_depth=book_depth,
                )
                ladder_daily_series_s3["arm_w1"] = extract_daily_account_and_side_series(
                    events_next_snap=arm_events["arm_w1"][1], full_report=rep_w1, book_depth=book_depth,
                )

                # U2 对照切片：grid18_only vs grid18_plus_l10_confirmed_wakeup
                rep_w0_g = _evaluate_dual_with_exact_next_snap(
                    events_standard=arm_events["arm_w0_grid18_only"][0],
                    events_next_snap=arm_events["arm_w0_grid18_only"][1],
                    oof_dates=eval_dates, book_depth=book_depth, position_mode=p_mode,
                )
                rep_w1_g = _evaluate_dual_with_exact_next_snap(
                    events_standard=arm_events["arm_w1_grid18_only"][0],
                    events_next_snap=arm_events["arm_w1_grid18_only"][1],
                    oof_dates=eval_dates, book_depth=book_depth, position_mode=p_mode,
                )
                assert rep_w0_g.causal_next_snap_taker is not None and rep_w1_g.causal_next_snap_taker is not None
                slices_s3 = {
                    "arm_w0": {
                        "grid18_only": rep_w0_g.causal_next_snap_taker.to_dict(),
                        "grid18_plus_l10_confirmed_wakeup": rep_w0.causal_next_snap_taker.to_dict(),
                        "wakeup_marginal_account_pnl_delta": paired_daily_hac(
                            eval_dates,
                            rep_w0_g.causal_next_snap_taker.account_daily_pnl_bp,
                            rep_w0.causal_next_snap_taker.account_daily_pnl_bp,
                        ),
                    },
                    "arm_w1": {
                        "grid18_only": rep_w1_g.causal_next_snap_taker.to_dict(),
                        "grid18_plus_l10_confirmed_wakeup": rep_w1.causal_next_snap_taker.to_dict(),
                        "wakeup_marginal_account_pnl_delta": paired_daily_hac(
                            eval_dates,
                            rep_w1_g.causal_next_snap_taker.account_daily_pnl_bp,
                            rep_w1.causal_next_snap_taker.account_daily_pnl_bp,
                        ),
                    },
                }

            w0_dict = rep_w0.to_dict()
            w1_dict = rep_w1.to_dict()
            w0_dict["by_trigger_kind"] = extract_by_trigger_kind_summary(
                events_next_snap=arm_events["arm_w0"][1],
                is_grid_flags=arm_is_grid["arm_w0"],
                full_report=rep_w0,
                book_depth=book_depth,
            )
            w1_dict["by_trigger_kind"] = extract_by_trigger_kind_summary(
                events_next_snap=arm_events["arm_w1"][1],
                is_grid_flags=arm_is_grid["arm_w1"],
                full_report=rep_w1,
                book_depth=book_depth,
            )
            mode_results[p_mode] = {
                "arm_w0": w0_dict,
                "arm_w1": w1_dict,
                "paired_delta": cmp,
                "arm_w0_beta_neutrality_audit": arm_beta_audits["arm_w0"],
                "arm_w1_beta_neutrality_audit": arm_beta_audits["arm_w1"],
            }
            if h_name == "5m" and p_mode == "stage3_100k_compromise":
                primary_cmp_local = cmp

        # 正交机制阶梯消融（在主仓位 stage3_100k_compromise 与主锚 causal_next_snap_taker 上逐级归因）
        ablation_ladder_out: dict[str, Any] = {}
        if run_ablation_ladder:
            for step_name in ("B1_raw", "plus_U2_l10_wake", "plus_U3_fullcost_pava_lcb"):
                rep_st = _evaluate_dual_with_exact_next_snap(
                    events_standard=arm_events[step_name][0],
                    events_next_snap=arm_events[step_name][1],
                    oof_dates=eval_dates, book_depth=book_depth, position_mode="stage3_100k_compromise",
                )
                ladder_reports_s3[step_name] = rep_st
                ladder_daily_series_s3[step_name] = extract_daily_account_and_side_series(
                    events_next_snap=arm_events[step_name][1], full_report=rep_st, book_depth=book_depth,
                )

            ladder_order = (
                "B1_raw",
                "plus_U2_l10_wake",
                "plus_U3_fullcost_pava_lcb",
                "plus_U4_beta_paired",
                "plus_U5_dual_base",
            )
            steps_dict: dict[str, Any] = {}
            step_deltas: dict[str, Any] = {}
            for s_name in ladder_order:
                rep_s = ladder_reports_s3[s_name]
                assert rep_s.causal_next_snap_taker is not None
                steps_dict[s_name] = rep_s.causal_next_snap_taker.to_dict()
            for a_prev, a_next in zip(ladder_order[:-1], ladder_order[1:]):
                r_prev = ladder_reports_s3[a_prev].causal_next_snap_taker
                r_next = ladder_reports_s3[a_next].causal_next_snap_taker
                assert r_prev is not None and r_next is not None
                step_deltas[f"{a_prev}__to__{a_next}"] = paired_daily_hac(
                    eval_dates, r_prev.account_daily_pnl_bp, r_next.account_daily_pnl_bp,
                )
            r_b1 = ladder_reports_s3["B1_raw"].causal_next_snap_taker
            r_u5 = ladder_reports_s3["plus_U5_dual_base"].causal_next_snap_taker
            assert r_b1 is not None and r_u5 is not None
            step_deltas["B1_raw__to__plus_U5_dual_base"] = paired_daily_hac(
                eval_dates, r_b1.account_daily_pnl_bp, r_u5.account_daily_pnl_bp,
            )
            ablation_ladder_out = {
                "order": list(ladder_order),
                "steps": steps_dict,
                "step_deltas_account_daily_pnl_bp": step_deltas,
            }

        t_ev_s = time.monotonic() - t_ev0
        wall_h = time.monotonic() - t_h0
        return {
            "h_name": h_name,
            "summary": {
                "horizon": h_name,
                "eval_wall_s": wall_h,
                "stage_timings_s": {
                    "f5": t_f5_s,
                    "f5_sparse_buy_rows": n_f5_sparse_b,
                    "f5_sparse_sell_rows": n_f5_sparse_s,
                    "adm_pre": t_adm_s,
                    "med_sd_pre": t_med_pre_s,
                    "fold_fit": t_fit_s,
                    "pava_lcb": t_pava_s,
                    "event_and_kernel_eval": t_ev_s,
                    "n_fold_workers": int(eff_fold_w),
                    **{f"fit_{k}_cpu_sum": float(v) for k, v in fit_timings.items()},
                },
                "admission_cache_diag": adm_cache_diag,
                "u2_wakeup_stats": u2_stats,
                "pava_lcb_w0": pava_audit_w0,
                "pava_lcb_w1": pava_audit_w1,
                "modes": mode_results,
                "u2_trigger_slices_stage3": slices_s3,
                "orthogonal_ablation_ladder_stage3": ablation_ladder_out,
                "daily_series_stage3_causal_next_snap_taker": ladder_daily_series_s3,
            },
            "fold_audit": fold_audit_h,
            "oof_resid": oof_resid_copy,
            "oof_lock": oof_lock_copy,
            "primary_cmp": primary_cmp_local,
        }

    eff_workers = max(1, min(int(max_horizon_workers), len(horizon_pairs)))
    if eff_workers == 1:
        h_outputs = [_eval_one_horizon(hp) for hp in horizon_pairs]
    else:
        with ThreadPoolExecutor(max_workers=eff_workers) as pool:
            h_outputs = list(pool.map(_eval_one_horizon, horizon_pairs))

    horizons_summary: dict[str, Any] = {}
    fold_admission_audit_all: dict[str, Any] = {}
    clean_resid_by_h_oof_grid: dict[str, np.ndarray] = {}
    lock_flag_primary_oof_grid: np.ndarray | None = None
    primary_cmp_s3: dict[str, Any] | None = None
    for ho in h_outputs:
        hn = ho["h_name"]
        horizons_summary[hn] = ho["summary"]
        fold_admission_audit_all[hn] = ho["fold_audit"]
        if ho["oof_resid"] is not None:
            clean_resid_by_h_oof_grid[hn] = ho["oof_resid"]
        if ho["oof_lock"] is not None:
            lock_flag_primary_oof_grid = ho["oof_lock"]
        if ho["primary_cmp"] is not None:
            primary_cmp_s3 = ho["primary_cmp"]
    del h_outputs, base_ms_cache, static_aux_ms_cache, static_aux_cols

    factor_batch_report: dict[str, Any] | None = None
    if run_factor_screen and not skip_frozen_eval_kernel_for_warmup and clean_resid_by_h_oof_grid:
        og_idx = np.flatnonzero(eval_grid_mask)
        raw_cand_oof: dict[str, np.ndarray] = {
            **{c: data["auc_X"][og_idx, i] for i, c in enumerate(AUCTION_TWO_SEG_COLS)},
            **{c: data["etf_X"][og_idx, i] for i, c in enumerate(ETF_159_LEAD_COLS)},
            **{c: data["l2_X"][og_idx, i] for i, c in enumerate(CUTOFF_L2_FEATURE_COLS)},
            "late_pm_1435_1450_book_liquidity_imbalance": late_pm_imb[og_idx],
            "hazard_l10_adverse_queue_depletion_asym": hazard_l10_depletion[og_idx],
            **{br_name: data["bridge_X"][og_idx, j_br] for j_br, br_name in enumerate(TRACK_C_BRIDGE_CANDIDATE_COLS)},
        }
        og_days = day_idx[og_idx]
        og_slots = slot_id[og_idx]
        og_sec_key = og_days.astype(np.int64) * 32 + og_slots.astype(np.int64)
        _, og_sec_inv = np.unique(og_sec_key, return_inverse=True)
        n_og_secs = int(og_sec_inv.max()) + 1 if len(og_sec_inv) > 0 else 0

        cand_dict_oof: dict[str, np.ndarray] = {}
        for f_name, arr_f in raw_cand_oof.items():
            fin = np.isfinite(arr_f)
            if float(np.mean(fin)) < 0.05:
                continue
            vals_fin = arr_f[fin].astype(np.float64, copy=False)
            if float(np.std(vals_fin)) <= 1e-10:
                continue
            # 确认至少存在一个有效截面 (>=10 有限样本且截面标准差 > 1e-10)，避免空切片均值 NaN
            has_active_sec = False
            for s_k in range(min(n_og_secs, 64)):
                sm = (og_sec_inv == s_k) & fin
                if int(sm.sum()) >= 10 and float(np.std(arr_f[sm].astype(np.float64, copy=False))) > 1e-10:
                    has_active_sec = True
                    break
            if not has_active_sec and n_og_secs > 64:
                for s_k in range(64, n_og_secs):
                    sm = (og_sec_inv == s_k) & fin
                    if int(sm.sum()) >= 10 and float(np.std(arr_f[sm].astype(np.float64, copy=False))) > 1e-10:
                        has_active_sec = True
                        break
            if has_active_sec:
                cand_dict_oof[f_name] = arr_f

        if cand_dict_oof:
            factor_batch_report = _evaluate_orthogonal_factor_batch_fast(
                day_idx=og_days,
                slot_id=og_slots,
                days=days,
                feature_available_at_ns=avail_ns[og_idx],
                decision_at_ns=dec_ns[og_idx],
                candidate_factors=cand_dict_oof,
                clean_residual_bp_by_horizon=clean_resid_by_h_oof_grid,
                arrival_half_spread_bp=arrival_half_spread_bp[og_idx],
                prior_liquidity_rmb=prior_liq[og_idx],
                base_factors=data["base_X"][og_idx],
                f5_lock_flags=lock_flag_primary_oof_grid,
                oof_dates=eval_dates,
            )

    out = {
        "schema": "t0fp.wave2.synthesis_core_output.v1",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "max_date": max(days),
        "n_days": n_days,
        "eval_days": len(eval_dates),
        "oof_days_touched": int(sum(1 for d in days if d >= OOF)),
        "load_wall_s": bundle.load_wall_s,
        "static_med_sd_cache_wall_s": float(t_static_cache_s),
        "engine_wall_s": time.monotonic() - t_engine0,
        "peak_rss_gib": _peak_rss_gib(),
        "bridge_align_summary": bundle.bridge_align_summary,
        "symmetric_gating_contract": WAVE2_SYMMETRIC_GATING,
        "horizons": horizons_summary,
        "fold_admission_audit": fold_admission_audit_all,
        "primary_cmp_5m_stage3": primary_cmp_s3,
        "factor_batch_report": factor_batch_report,
    }
    assert_zero_security_codes(out)
    return out


# =============================================================================
# 十一、高层调度入口（本地合成目录 / wenjie 封存 S3 + 跨机桥接）
# =============================================================================

def _make_local_panel_provider(
    *,
    panel_root: Path,
    bridge_root: Path,
    max_date: str = DEV_MAX_DATE,
) -> tuple[
    list[str],
    Callable[[str], tuple[pa.Table, pa.Table, pa.Table | None]],
    DailyPriorsIndex,
    dict[tuple[str, str], dict[str, Any]],
    list[str],
]:
    """从本地目录经 DevSealedCatalog 读取 Panel v2 / L2 / Bridge / daily_ref（纯本机测试与基准用，零网络）。"""
    cat = DevSealedCatalog(max_date=max_date)
    cat_dev = DevSealedCatalog(max_date=DEV_MAX_DATE)
    p1_dir = panel_root / "panel_v2"
    p2_dir = panel_root / "cutoff_l2"
    days = sorted(p.stem for p in p1_dir.glob("*.parquet") if p.stem <= max_date)
    if not days:
        raise FileNotFoundError(f"本地面板目录未找到 <= {max_date} 的分片: {p1_dir}")

    bridge_reader = TrackCBridgeReader(bridge_root, catalog=cat)
    daily_priors = bridge_reader.load_daily_priors(wanted_days=days, daily_priors_catalog=cat_dev)

    ref_by_dc: dict[tuple[str, str], dict[str, Any]] = {}
    ind_set: set[str] = {"OTHER"}
    ref_path = panel_root / "daily_ref.parquet"
    if ref_path.is_file():
        t_ref = cat_dev.read_parquet(ref_path, date_col="date").to_pydict()
        for d_v, c_v, cl_v, pc_v, susp_v, ind_v, turn_v in zip(
            t_ref["date"], t_ref["code"], t_ref["close"], t_ref["prev_close"],
            t_ref["is_suspended"], t_ref["industry"], t_ref["total_turnover"],
        ):
            ds = _norm_date10(d_v)
            if ds > max_date:
                continue
            ind_s = "OTHER" if ind_v is None else str(ind_v)
            ind_set.add(ind_s)
            ref_by_dc[(ds, _norm_code6(c_v))] = {
                "close": float(cl_v) if cl_v is not None and np.isfinite(float(cl_v)) else np.nan,
                "prev_close": float(pc_v) if pc_v is not None and np.isfinite(float(pc_v)) else np.nan,
                "is_suspended": bool(susp_v),
                "industry": ind_s,
                "total_turnover": float(turn_v) if turn_v is not None and np.isfinite(float(turn_v)) else 0.0,
            }

    def _read_triad(d: str) -> tuple[pa.Table, pa.Table, pa.Table | None]:
        t1 = cat.read_parquet(p1_dir / f"{d}.parquet", partition_date=d, date_col="date")
        l2_p = p2_dir / f"{d}.parquet"
        t2 = cat.read_parquet(l2_p, partition_date=d, date_col="date") if l2_p.is_file() else pa.table({"code": pa.array([], type=pa.string())})
        mf_p = bridge_root / "minute_features" / f"{d}.parquet"
        t_mf = bridge_reader.load_minute_features_day(d) if mf_p.is_file() else None
        return t1, t2, t_mf

    return days, _read_triad, daily_priors, ref_by_dc, sorted(ind_set)


def _make_wenjie_s3_provider(
    *,
    bridge_root: Path,
    max_date: str = DEV_MAX_DATE,
) -> tuple[
    PayloadNativeS3,
    list[str],
    Callable[[str], tuple[pa.Table, pa.Table, pa.Table | None]],
    DailyPriorsIndex,
    dict[tuple[str, str], dict[str, Any]],
    list[str],
]:
    """在 wenjie 上经 PayloadNativeS3 + DevSealedCatalog 零 SQL 读取封存轨道 B 与导入轨道 C 桥接。"""
    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import load_calendar

    store = PayloadNativeS3("wenjie")
    all_days = calendar_check(load_calendar(store._ctrl))
    days = [d for d in all_days if d <= max_date]
    cat = DevSealedCatalog(max_date=max_date)
    cat_dev = DevSealedCatalog(max_date=DEV_MAX_DATE)
    ref_by_dc, _, ind_list = _load_daily_ref_and_barra(store, days, "XSHE")
    bridge_reader = TrackCBridgeReader(bridge_root, catalog=cat, s3_store=store)
    daily_priors = bridge_reader.load_daily_priors(wanted_days=days, daily_priors_catalog=cat_dev)

    def _read_triad(d: str) -> tuple[pa.Table, pa.Table, pa.Table | None]:
        p1_raw = store.get(f"{XSHE_PANEL_S3_PREFIX}{d}.parquet")
        p2_raw = store.get(f"{XSHE_L2_S3_PREFIX}{d}.parquet")
        if p1_raw is None or p2_raw is None:
            raise FileNotFoundError(f"深市封存缺失 {d} Phase 1 或 Phase 2 分片")
        t1 = read_sealed_parquet_bytes(cat, p1_raw, day=d, source_label=f"xshe_p1_{d}")
        t2 = read_sealed_parquet_bytes(cat, p2_raw, day=d, source_label=f"xshe_p2_{d}")
        t_mf = bridge_reader.load_minute_features_day(d)
        return t1, t2, t_mf

    return store, days, _read_triad, daily_priors, ref_by_dc, ind_list


def run_wave2_warmup_0oof_benchmark(
    *,
    spec_path: Path,
    bridge_contract_path: Path,
    book_json_path: Path,
    bridge_root: Path,
    out_dir: Path,
    panel_root: Path | None = None,
    horizons_subset: Sequence[str] = ("5m",),
    max_horizon_workers: int = 1,
    n_fold_workers: int = 8,
) -> dict[str, Any]:
    """仅在前 <=117 个预热开发日（<=2024-06-28，0 个 OOF 日、零 OOF 试验消耗）验证全链路速度与 Beta 对冲守恒。"""
    t0 = time.monotonic()
    _, book_depth, contract_summary = verify_wave2_frozen_contracts(spec_path, bridge_contract_path, book_json_path)

    if panel_root is not None:
        days, read_triad, daily_priors, ref_by_dc, ind_list = _make_local_panel_provider(
            panel_root=panel_root, bridge_root=bridge_root, max_date=WARMUP_MAX_DATE,
        )
        n_io = 1
    else:
        _, days, read_triad, daily_priors, ref_by_dc, ind_list = _make_wenjie_s3_provider(
            bridge_root=bridge_root, max_date=WARMUP_MAX_DATE,
        )
        n_io = 8

    if not days or max(days) > WARMUP_MAX_DATE or any(d >= OOF for d in days):
        raise CausalLeakageError(f"benchmark-warmup-0oof 严禁触碰 > {WARMUP_MAX_DATE} 或 OOF 日期")

    pa.set_cpu_count(2)
    pa.set_io_thread_count(2)
    bundle = build_wave2_compact_bundle(
        days=days, read_day_triad=read_triad, daily_priors=daily_priors,
        ref_by_dc=ref_by_dc, ind_list=ind_list, n_io_workers=n_io, oof_start_date=OOF,
    )
    if len(bundle.oof_dates) != 0:
        raise CausalLeakageError(f"benchmark-warmup-0oof 必须满足 0 个 OOF 日，实得 {len(bundle.oof_dates)}")

    # 用预热期后半段月份作为 0-OOF 演练窗（例如 2024-04..2024-06，全部 <= 2024-06-28）
    uniq_months = sorted({d[:7] for d in days})
    eval_start_m = uniq_months[max(1, len(uniq_months) // 2)]
    warmup_eval_dates = tuple(d for d in days if d[:7] >= eval_start_m)

    core = run_wave2_synthesis_on_dataset(
        bundle,
        book_depth=book_depth,
        horizons_subset=horizons_subset,
        max_horizon_workers=max_horizon_workers,
        n_fold_workers=n_fold_workers,
        run_ablation_ladder=False,
        run_factor_screen=False,
        eval_dates_override=warmup_eval_dates,
        skip_frozen_eval_kernel_for_warmup=True,
        pava_min_history=50,
        pava_min_block_days=3,
    )

    scale_425 = 425.0 / float(max(1, len(days)))
    n_h_eval = len(horizons_subset)
    per_h_wall = float(core["engine_wall_s"]) / float(max(1, n_h_eval))
    proj_425_6h_s = float(bundle.load_wall_s) * scale_425 + per_h_wall * scale_425 * (6.0 / float(max(1, max_horizon_workers)))

    receipt = {
        "schema": "t0fp.wave2.warmup_0oof_benchmark_receipt.v1",
        "database_queries": 0,
        "contracts": contract_summary,
        "warmup_days": len(days),
        "first_day": days[0],
        "last_day": days[-1],
        "oof_days_touched": 0,
        "trial_budget_consumed": 0,
        "horizons_benchmarked": list(horizons_subset),
        "max_horizon_workers": int(max_horizon_workers),
        "n_fold_workers": int(n_fold_workers),
        "load_wall_s": float(bundle.load_wall_s),
        "engine_wall_s": float(core["engine_wall_s"]),
        "total_wall_s": float(time.monotonic() - t0),
        "projected_425d_6h_wall_s": float(proj_425_6h_s),
        "peak_rss_gib": float(core["peak_rss_gib"]),
        "bridge_align_summary": core["bridge_align_summary"],
        "horizons": core["horizons"],
    }
    assert_zero_security_codes(receipt)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "warmup_0oof_benchmark_receipt.json").write_bytes(_encode_json(receipt))
    return receipt


def run_wave2_eval(
    *,
    spec_path: Path,
    bridge_contract_path: Path,
    book_json_path: Path,
    bridge_root: Path,
    out_dir: Path,
    panel_root: Path | None = None,
    max_horizon_workers: int = 1,
    n_fold_workers: int = 8,
    horizons_subset: Sequence[str] | None = None,
    benchmark_only: bool = False,
    initial_inherited_trials: int | None = None,
    extra_ast_scan_paths: Sequence[str | Path] = (),
) -> dict[str, Any]:
    """波次 2 正式端到端实证入口（benchmark-wave2 与 eval-wave2）。

    initial_inherited_trials 为 None 时自动读取 spec.inherited_trial_count（深市波次 2 规格卡登记 6 -> 7）。
    """
    t_start = time.monotonic()
    spec, book_depth, contract_summary = verify_wave2_frozen_contracts(
        spec_path, bridge_contract_path, book_json_path, extra_ast_scan_paths=extra_ast_scan_paths,
    )
    eff_inherited_trials = (
        int(spec.inherited_trial_count)
        if initial_inherited_trials is None
        else int(initial_inherited_trials)
    )

    pa.set_cpu_count(2)
    pa.set_io_thread_count(2)
    store: PayloadNativeS3 | None = None
    xshg_before: dict[str, Any] | None = None
    if panel_root is not None:
        days, read_triad, daily_priors, ref_by_dc, ind_list = _make_local_panel_provider(
            panel_root=panel_root, bridge_root=bridge_root, max_date=DEV_MAX_DATE,
        )
        probe_days = tuple(days[:min(3, len(days))]) if not benchmark_only else ()
        n_io = 1
    else:
        store, days, read_triad, daily_priors, ref_by_dc, ind_list = _make_wenjie_s3_provider(
            bridge_root=bridge_root, max_date=DEV_MAX_DATE,
        )
        xshg_before = verify_xshg_sealed_prefix_immutable(store)
        probe_days = tuple(PROBES) if not benchmark_only else ()
        n_io = 8

    bundle = build_wave2_compact_bundle(
        days=days, read_day_triad=read_triad, daily_priors=daily_priors,
        ref_by_dc=ref_by_dc, ind_list=ind_list, probe_days=probe_days, n_io_workers=n_io,
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    # 正式评估先落盘双底座+桥接 3 日因果不变性证明并立即释放探针表
    causal_proof_summary: dict[str, Any] | None = None
    if not benchmark_only and bundle.probe_payload is not None:
        proof = run_wave2_causal_invariance_proof(**bundle.probe_payload)
        (out_dir / "wave2_causal_invariance_proof.json").write_bytes(_encode_json(proof))
        causal_proof_summary = {
            "total_checks": proof["total_checks"],
            "all_passed": proof["all_passed"],
            "max_abs_diff_truncation": proof["max_abs_diff_truncation"],
            "max_abs_diff_perturbation": proof["max_abs_diff_perturbation"],
            "all_poison_1tick_negative_controls_caught": proof["all_poison_1tick_negative_controls_caught"],
        }
        bundle.probe_payload = None

    core = run_wave2_synthesis_on_dataset(
        bundle,
        book_depth=book_depth,
        horizons_subset=horizons_subset,
        max_horizon_workers=max_horizon_workers,
        n_fold_workers=n_fold_workers,
        run_ablation_ladder=not benchmark_only,
        run_factor_screen=not benchmark_only,
    )

    if benchmark_only:
        sel_h = tuple(HORIZON_NAMES_V2) if horizons_subset is None else tuple(horizons_subset)
        waves_factor = 6.0 / float(max(1, len(sel_h)))
        proj_6h_s = float(bundle.load_wall_s) + float(core["engine_wall_s"]) * waves_factor
        beta_audits: dict[str, Any] = {}
        max_beta_imb = 0.0
        for hn in sel_h:
            m_s3 = core["horizons"][hn]["modes"]["stage3_100k_compromise"]
            w0_aud = m_s3.get("arm_w0_beta_neutrality_audit") or {}
            w1_aud = m_s3.get("arm_w1_beta_neutrality_audit") or {}
            imb_w0 = float(w0_aud.get("max_cutoff_rel_beta_imbalance", 0.0))
            imb_w1 = float(w1_aud.get("max_cutoff_rel_beta_imbalance", 0.0))
            max_beta_imb = max(max_beta_imb, imb_w0, imb_w1)
            beta_audits[hn] = {
                "arm_w0_max_cutoff_rel_beta_imbalance": imb_w0,
                "arm_w1_max_cutoff_rel_beta_imbalance": imb_w1,
                "arm_w0_overall_rel_beta_imbalance": float(w0_aud.get("overall_rel_beta_imbalance", 0.0)),
                "arm_w1_overall_rel_beta_imbalance": float(w1_aud.get("overall_rel_beta_imbalance", 0.0)),
            }
        gate = {
            "schema": "t0fp.wave2.speed_gate_receipt.v1",
            "database_queries": 0,
            "contracts": contract_summary,
            "horizons_evaluated": list(sel_h),
            "max_horizon_workers": int(max_horizon_workers),
            "n_fold_workers": int(n_fold_workers),
            "load_wall_s": float(bundle.load_wall_s),
            "horizons_wall_s": float(core["engine_wall_s"]),
            "projected_6h_wall_s": float(proj_6h_s),
            "wall_budget_s": 2400.0,
            "peak_rss_gib": float(core["peak_rss_gib"]),
            "rss_budget_gib": 85.0,
            "max_cutoff_rel_beta_imbalance": float(max_beta_imb),
            "beta_imbalance_budget": 0.200001,
            "beta_neutrality_by_horizon": beta_audits,
            "passed": (proj_6h_s <= 2400.0) and (float(core["peak_rss_gib"]) <= 85.0) and (max_beta_imb <= 0.200001),
            "trial_budget_consumed": 0,
        }
        assert_zero_security_codes(gate)
        (out_dir / "wave2_speed_gate_receipt.json").write_bytes(_encode_json(gate))
        return gate

    # 独立正交因子台账 FactorScreenLedger
    fsl_admitted_cnt = 0
    if core["factor_batch_report"] is not None:
        (out_dir / "wave2_orthogonal_factor_batch.json").write_bytes(_encode_json(core["factor_batch_report"]))
        fsl_path = out_dir / "factor_screen_ledger_wave2.json"
        if fsl_path.exists():
            fsl_path.unlink()
        fsl = FactorScreenLedger(fsl_path, market="XSHE")
        fsl_doc = fsl.record_batch("factor_screen_dual_base_wave2", core["factor_batch_report"])
        fsl_admitted_cnt = len(fsl_doc["global_fdr_admitted_factors"])

    # 诚实递增深市 TrialLedger（默认取 spec.inherited_trial_count，如 6 -> 7；scope_expanded=True, daily_total）
    primary_cmp = core["primary_cmp_5m_stage3"]
    if primary_cmp is None:
        raise RuntimeError("正式 eval-wave2 必须包含主期限 5m stage3_100k_compromise 配对增量")
    tl_path = out_dir / "trial_ledger_xshe_wave2.json"
    if tl_path.exists():
        tl_path.unlink()
    tl = TrialLedger(tl_path, market="XSHE", initial_inherited_trials=eff_inherited_trials)
    tl_entry = tl.record_wave(
        wave_id=spec.wave_id or "wave2_dual_base_synthesis_rclock_orth_lcb_neutral_v1",
        hypothesis_family=spec.hypothesis_family,
        neutral_hac=primary_cmp["causal_next_snap_taker_account_daily_pnl_delta"],
        pessimistic_hac=primary_cmp["pessimistic_touch_total_delta"],
        scope_expanded=True,
        metric_aggregation="daily_total",
    )

    adm_doc = {
        "schema": "t0fp.wave2.fold_feature_admission_audit.v1",
        "market": "XSHE",
        "kernel_sha256": eval_kernel_sha256(),
        "database_queries": 0,
        "admission_rule": "strict_ex_ante_lt_first_day_k_orth_rankic_bh_fdr_q_le_0.05_and_abs_t_ge_2.0",
        "cross_fold_f5_truncation_enforced": True,
        "disallowed_feature_isolation_by_column_slicing": True,
        "by_horizon": core["fold_admission_audit"],
    }
    assert_zero_security_codes(adm_doc)
    (out_dir / "wave2_fold_feature_admission_audit.json").write_bytes(_encode_json(adm_doc))

    xshg_after = verify_xshg_sealed_prefix_immutable(store) if store is not None else None
    report = {
        "schema": "t0fp.wave2.dual_base_synthesis_report.v1",
        "wave_id": spec.wave_id,
        "hypothesis_family": spec.hypothesis_family,
        "market": "XSHE",
        "boards": ["00", "300"],
        "contracts": contract_summary,
        "database_queries": 0,
        "oof_days": len(bundle.oof_dates),
        "primary_anchor": "causal_next_snap_taker",
        "primary_horizon": "5m",
        "primary_position_mode": "stage3_100k_compromise",
        "symmetric_gating_contract": WAVE2_SYMMETRIC_GATING,
        "causal_invariance_summary": causal_proof_summary,
        "bridge_align_summary": core["bridge_align_summary"],
        "trial_ledger_entry": tl_entry,
        "trial_count_before": eff_inherited_trials,
        "trial_count_after": tl.trial_count,
        "factor_screen_admitted_count": fsl_admitted_cnt,
        "xshg_immutability_before": xshg_before,
        "xshg_immutability_after": xshg_after,
        "wall_s": float(time.monotonic() - t_start),
        "peak_rss_gib": float(core["peak_rss_gib"]),
        "horizons": core["horizons"],
    }
    assert_zero_security_codes(report)
    (out_dir / "wave2_dual_base_synthesis_report.json").write_bytes(_encode_json(report))
    return report
