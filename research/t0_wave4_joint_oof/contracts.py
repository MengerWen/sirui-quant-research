"""波次 4 静态契约、冻结 SHA-256、AST 零裸读、零 SQL、W4-P13 跨族熔断与 W4-P15 断点清单校验。"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from research.t0_eval_fixture import dev_catalog, wave_spec_schema
from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    assert_zero_security_codes,
    file_sha256,
    scan_ast_raw_parquet_violations,
    scan_source_for_raw_parquet_violations,
)
from research.t0_eval_fixture.eval_kernel import eval_kernel_sha256, paired_daily_hac
from research.t0_relay_ledger.portfolio_templates import verify_inherited_trial_ledgers
from research.t0_track_b.dual_market_eval_v2 import (
    EXPECTED_BOOK_SHA256,
    EXPECTED_V2_DEV_CATALOG_SHA256,
    EXPECTED_V2_KERNEL_SHA256,
    EXPECTED_V2_WAVE_SPEC_SHA256,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
TASK_RUNTIME_ROOT = Path("E:/MG/_TaskRuntime/sirui/active/t0-fp-20261222")
WAVE4_CONTRACT_SCHEMA = "t0fp.wave4.continuous_dual_track_contracts.v1.2"
DEFAULT_W4_CONTRACTS_JSON = TASK_RUNTIME_ROOT / "wave4_specs" / "wave4_continuous_contracts.json"
DEFAULT_W4_UNLOCK_MANIFEST = TASK_RUNTIME_ROOT / "wave4-track2-factors" / "wave4_column_unlock_manifest.json"
DEFAULT_W4_IMPORT_RECEIPT = TASK_RUNTIME_ROOT / "wave4-track2-factors" / "wenjie_import_receipt.json"
DEFAULT_W3_COST_TABLE = TASK_RUNTIME_ROOT / "wave3-track-b-exec" / "asymmetric_exec_cost_table_warmup117d.json"
DEFAULT_W3_SUMMARY_JSON = TASK_RUNTIME_ROOT / "wave3-joint-oof-verdict" / "wave3_joint_oof_308d_summary.json"
DEFAULT_BOOK_JSON = TASK_RUNTIME_ROOT / "stage0-wenjie-doris" / "book.json"
DEFAULT_TRIAL_LEDGER_XSHE_W3 = TASK_RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshe_wave3.json"
DEFAULT_TRIAL_LEDGER_XSHG_W3 = TASK_RUNTIME_ROOT / "wave3-joint-oof-verdict" / "trial_ledger_xshg_wave3.json"
TARGET_PURE_T0_DAILY_BP = 4.1
ENTERING_WAVE4_GLOBAL_NONPOSITIVE_STREAK = 1
CLEAN_BASE_CONSECUTIVE_NONPOSITIVE_ENTERING = 0
RIGID_FEE_FLOOR_BP = 6.8
GATE_G2_TRIAGE_SCHEMA = "t0fp.wave4.gate_g2_first_principles_triage.v3"
GATE_G2_RULE_SCHEMA = "t0fp.wave4.gate_g2_preregistered_rule.v3"
DEFAULT_MBB_BLOCK_LENGTH_DAYS = 5
DEFAULT_MBB_MIN_RESAMPLES = 1000
DEFAULT_MBB_SEED = 20261224
CATASTROPHIC_REGIME_MAX_DD_BP = 400.0
PRIMARY_CSI1800_FAMILY_PREFIX = "CSI1800__"
PRIMARY_CSI1800_SIDAK_Z = 2.4977
SECONDARY_ALL28_SIDAK_Z = 3.1268
NOMINAL_95_Z = 1.96
DEPLOYABLE_ARCHETYPE_SUFFIXES: tuple[str, ...] = (
    "ARCH1_PURE_SPOT_BASE",
    "ARCH2_FUTURES_CUSHION_KNEE",
    "ARCH3_MARGIN_INTRADAY_CREDIT",
    "ARCH4_DYNAMIC_FUTURES_ETF_HEDGE",
)
NON_SELECTING_DIAGNOSTIC_ARM_SUFFIXES: tuple[str, ...] = (
    "PURE_SPOT_100_0",
    "WAVE2_LEGACY_100K_TAKER_PARITY",
    "ARCH2_FIXED_20PCT_REF",
    "ARCH3_FIXED_30M_REF",
)


def _is_non_selecting_diagnostic_arm(arm_key: str) -> bool:
    """判定臂键是否属于非择优诊断/legacy/参考臂（严禁驱动 W4-P13 熔断重置与达标停机）。"""
    key_s = str(arm_key)
    suffix = key_s.rsplit("__", 1)[-1]
    if suffix in NON_SELECTING_DIAGNOSTIC_ARM_SUFFIXES:
        return True
    if "__" in key_s and suffix not in DEPLOYABLE_ARCHETYPE_SUFFIXES:
        return True
    return False

_FORBIDDEN_SQL_MODULES = frozenset({
    "pymysql",
    "MySQLdb",
    "sqlalchemy",
    "psycopg2",
    "doris",
    "clickhouse_driver",
    "clickhouse_connect",
})


class CheckpointIntegrityError(RuntimeError):
    """W4-P15 断点清单 SHA-256 或元数据校验失败。"""


def scan_zero_sql_imports(target: str | Path) -> list[dict[str, Any]]:
    """AST 静态确认零数据库 SQL 客户端导入。"""
    root = Path(target).resolve()
    hits: list[dict[str, Any]] = []
    targets = [root] if root.is_file() else sorted(root.rglob("*.py"))
    for py_path in targets:
        if "tests" in py_path.parts:
            continue
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=py_path.name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".", 1)[0] in _FORBIDDEN_SQL_MODULES:
                        hits.append({"file": py_path.name, "line": node.lineno, "module": alias.name})
            elif isinstance(node, ast.ImportFrom):
                top = (node.module or "").split(".", 1)[0]
                if top in _FORBIDDEN_SQL_MODULES:
                    hits.append({"file": py_path.name, "line": node.lineno, "module": node.module})
    return hits


def verify_wave4_joint_contracts(
    *,
    contracts_json_path: str | Path = DEFAULT_W4_CONTRACTS_JSON,
    w4_unlock_manifest_path: str | Path = DEFAULT_W4_UNLOCK_MANIFEST,
    wenjie_import_receipt_path: str | Path = DEFAULT_W4_IMPORT_RECEIPT,
    track_b_cost_table_path: str | Path = DEFAULT_W3_COST_TABLE,
    book_json_path: str | Path = DEFAULT_BOOK_JSON,
    trial_ledger_xshe_path: str | Path = DEFAULT_TRIAL_LEDGER_XSHE_W3,
    trial_ledger_xshg_path: str | Path = DEFAULT_TRIAL_LEDGER_XSHG_W3,
    expected_pre_xshe: int = 8,
    expected_pre_xshg: int = 3,
    extra_ast_scan_paths: Sequence[str | Path] = (),
) -> dict[str, Any]:
    """端到端核验 4 冻结哈希、v1.2 契约、AST 零裸读 Parquet、零 SQL 与继承 TrialLedger (8/3)。"""
    k_sha = eval_kernel_sha256()
    if k_sha != EXPECTED_V2_KERNEL_SHA256:
        raise RuntimeError(f"eval_kernel.py SHA-256 漂移: {k_sha}")
    c_sha = file_sha256(Path(dev_catalog.__file__).resolve())
    if c_sha != EXPECTED_V2_DEV_CATALOG_SHA256:
        raise RuntimeError(f"dev_catalog.py SHA-256 漂移: {c_sha}")
    w_sha = file_sha256(Path(wave_spec_schema.__file__).resolve())
    if w_sha != EXPECTED_V2_WAVE_SPEC_SHA256:
        raise RuntimeError(f"wave_spec_schema.py SHA-256 漂移: {w_sha}")
    b_sha = file_sha256(Path(book_json_path).resolve())
    if b_sha != EXPECTED_BOOK_SHA256:
        raise RuntimeError(f"book.json SHA-256 漂移: {b_sha}")

    contract_p = Path(contracts_json_path).resolve()
    contract_doc = json.loads(contract_p.read_text(encoding="utf-8"))
    if contract_doc.get("schema") != WAVE4_CONTRACT_SCHEMA:
        raise ValueError(f"契约 schema 不符: {contract_doc.get('schema')!r} != {WAVE4_CONTRACT_SCHEMA!r}")
    fi = contract_doc.get("frozen_invariants", {})
    if fi.get("max_date") != DEV_MAX_DATE or fi.get("warmup_cutoff_date") != "2024-06-28":
        raise ValueError("波次 4 契约日期防火墙字段不符")
    streak_in = int(fi.get("inherited_trial_ledger_from_wave3", {}).get("global_consecutive_nonpositive_waves_entering_wave4", -1))
    if streak_in != ENTERING_WAVE4_GLOBAL_NONPOSITIVE_STREAK:
        raise ValueError(f"W4-P13 入场全局连败计数异常: {streak_in} != {ENTERING_WAVE4_GLOBAL_NONPOSITIVE_STREAK}")

    # AST 零裸读 Parquet 扫描
    research_root = Path(__file__).resolve().parents[1]
    scan_targets = [
        research_root / "t0_eval_fixture",
        research_root / "t0_track_b",
        research_root / "t0_exec_model",
        research_root / "t0_wave2",
        research_root / "t0_wave3_synth",
        research_root / "t0_relay_ledger",
        research_root / "t0_wave3_joint_oof",
        research_root / "t0_wave4_joint_oof",
        REPO_ROOT / "scripts" / "run_t0_wave4_joint_oof.py",
        *(Path(p) for p in extra_ast_scan_paths),
    ]
    ast_violations: list[dict[str, Any]] = []
    for target in scan_targets:
        if target.is_dir():
            ast_violations.extend(scan_ast_raw_parquet_violations(target))
        elif target.is_file():
            ast_violations.extend(
                scan_source_for_raw_parquet_violations(
                    target.read_text(encoding="utf-8"),
                    rel_path=target.name,
                )
            )
    if ast_violations:
        raise RuntimeError(f"检测到绕过 DevSealedCatalog 的裸 Parquet 调用: {ast_violations}")

    sql_hits = scan_zero_sql_imports(Path(__file__).resolve().parent)
    cli_p = REPO_ROOT / "scripts" / "run_t0_wave4_joint_oof.py"
    if cli_p.is_file():
        sql_hits.extend(scan_zero_sql_imports(cli_p))
    if sql_hits:
        raise RuntimeError(f"检测到禁止的 SQL 客户端导入: {sql_hits}")

    w4_um_doc = json.loads(Path(w4_unlock_manifest_path).read_text(encoding="utf-8"))
    if int(w4_um_doc.get("oof_label_days_touched", -1)) != 0 or int(w4_um_doc.get("database_queries", -1)) != 0:
        raise ValueError("wave4_column_unlock_manifest.json 防火墙字段违约")

    imp_doc = json.loads(Path(wenjie_import_receipt_path).read_text(encoding="utf-8"))
    if imp_doc.get("status") != "transferred_and_verified" or int(imp_doc.get("database_queries", -1)) != 0:
        raise ValueError("wenjie_import_receipt.json 未核验通过")

    tb_doc = json.loads(Path(track_b_cost_table_path).read_text(encoding="utf-8"))
    if int(tb_doc.get("oof_label_days_touched", -1)) != 0 or str(tb_doc.get("max_calibration_date", "")) > "2024-06-28":
        raise ValueError("轨 B 成本表未通过预热期防火墙")

    tl_pre = verify_inherited_trial_ledgers(
        trial_ledger_xshe_path,
        trial_ledger_xshg_path,
        expected_xshe=expected_pre_xshe,
        expected_xshg=expected_pre_xshg,
    )

    out = {
        "schema": "t0fp.wave4.contract_check_receipt.v1",
        "contracts_schema": WAVE4_CONTRACT_SCHEMA,
        "contracts_json_sha256": file_sha256(contract_p),
        "frozen_eval_kernel_sha256": k_sha,
        "frozen_dev_catalog_sha256": c_sha,
        "frozen_wave_spec_schema_sha256": w_sha,
        "frozen_book_json_sha256": b_sha,
        "w4_unlock_manifest_sha256": file_sha256(Path(w4_unlock_manifest_path)),
        "wenjie_import_receipt_sha256": file_sha256(Path(wenjie_import_receipt_path)),
        "track_b_cost_table_sha256": file_sha256(Path(track_b_cost_table_path)),
        "w4_factor_count": len(w4_um_doc.get("columns", {})),
        "global_consecutive_nonpositive_waves_entering": ENTERING_WAVE4_GLOBAL_NONPOSITIVE_STREAK,
        "ast_raw_parquet_violations": 0,
        "sql_client_imports": 0,
        "database_queries": 0,
        "trial_ledger_pre_check": tl_pre,
        "verified": True,
    }
    assert_zero_security_codes(out)
    return out


# =============================================================================
# W4-P15：密码学断点清单写入与读取前 SHA-256 强制验真
# =============================================================================

def write_checkpoint_manifest(
    manifest_path: str | Path,
    *,
    git_revision: str,
    config_obj: Mapping[str, Any],
    pkl_paths: Sequence[str | Path],
    stage: str = "phase_a",
) -> dict[str, Any]:
    """W4-P15：为每个 .pkl 断点生成含 git_revision、config_sha256 与逐文件 SHA-256 的清单。"""
    cfg_raw = json.dumps(config_obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    cfg_sha = sha256(cfg_raw).hexdigest()
    entries: dict[str, dict[str, Any]] = {}
    for p_raw in sorted(pkl_paths, key=lambda x: Path(x).name):
        p = Path(p_raw)
        if not p.is_file():
            raise CheckpointIntegrityError(f"断点文件不存在: {p}")
        entries[p.name] = {
            "sha256": file_sha256(p),
            "bytes": int(p.stat().st_size),
        }
    manifest = {
        "schema": "t0fp.wave4.checkpoint_manifest.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "stage": str(stage),
        "git_revision": str(git_revision),
        "config_sha256": cfg_sha,
        "pkl_count": len(entries),
        "files": entries,
    }
    assert_zero_security_codes(manifest)
    out_p = Path(manifest_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(out_p)
    return manifest


def verify_checkpoint_manifest(
    manifest_path: str | Path,
    *,
    pkl_dir: str | Path | None = None,
    expected_git_revision: str | None = None,
    expected_config_sha256: str | None = None,
) -> dict[str, Any]:
    """W4-P15：加载任何 .pkl 断点前强制校验清单 SHA-256、git_revision 与 config_sha256。"""
    mp = Path(manifest_path)
    if not mp.is_file():
        raise CheckpointIntegrityError(f"缺少断点清单 checkpoint_manifest.json: {mp}")
    doc = json.loads(mp.read_text(encoding="utf-8"))
    if doc.get("schema") != "t0fp.wave4.checkpoint_manifest.v1":
        raise CheckpointIntegrityError(f"断点清单 schema 非法: {doc.get('schema')!r}")
    if expected_git_revision is not None and str(doc.get("git_revision")) != str(expected_git_revision):
        raise CheckpointIntegrityError(
            f"断点 git_revision 漂移: {doc.get('git_revision')} != {expected_git_revision}"
        )
    if expected_config_sha256 is not None and str(doc.get("config_sha256")) != str(expected_config_sha256):
        raise CheckpointIntegrityError(
            f"断点 config_sha256 漂移: {doc.get('config_sha256')} != {expected_config_sha256}"
        )
    base_dir = Path(pkl_dir) if pkl_dir is not None else mp.parent
    files_map = doc.get("files", {})
    if not isinstance(files_map, Mapping):
        raise CheckpointIntegrityError("断点清单 files 字段非法")
    for fname, meta in files_map.items():
        fp = base_dir / str(fname)
        if not fp.is_file():
            raise CheckpointIntegrityError(f"断点文件缺失: {fp}")
        actual_sha = file_sha256(fp)
        if actual_sha != str(meta["sha256"]):
            raise CheckpointIntegrityError(
                f"W4-P15 断点 SHA-256 校验失败 ({fname}): {actual_sha} != {meta['sha256']}"
            )
    return {
        "verified": True,
        "git_revision": doc.get("git_revision"),
        "config_sha256": doc.get("config_sha256"),
        "verified_file_count": len(files_map),
    }


# =============================================================================
# W4-P13 + W4-P18 + Gate G2 v3：第一性原理三档研发分流与相关性感知 MBB max-t
# =============================================================================

def evaluate_correlated_arm_mbb_max_t(
    *,
    dates: Sequence[str],
    delta_daily_bp_by_arm: Mapping[str, Sequence[float]],
    candidate_arms: Sequence[str] | None = None,
    block_length_days: int = DEFAULT_MBB_BLOCK_LENGTH_DAYS,
    n_resamples: int = DEFAULT_MBB_MIN_RESAMPLES,
    seed: int = DEFAULT_MBB_SEED,
    alpha: float = 0.05,
    lag: int = 5,
) -> dict[str, Any]:
    """相关性感知移动块自助法（MBB max-t），仅用于 target_achieved_stop 留出期解锁审批。

    基于可部署臂真实日增量收益矩阵的块重抽样 max-|t| 分布估计簇级临界值，
    替代失真的 28 臂独立 Šidák 假设。全程固定随机种子且保证 JSON 无 NaN/Inf。
    """
    n_days = len(dates)
    if n_days < 2:
        raise ValueError("MBB max-t 至少需要 2 个交易日")
    if int(block_length_days) < 1:
        raise ValueError("block_length_days 必须 >= 1")
    if int(n_resamples) < DEFAULT_MBB_MIN_RESAMPLES:
        raise ValueError(f"n_resamples 必须 >= {DEFAULT_MBB_MIN_RESAMPLES}，实得 {n_resamples}")
    if not (0.0 < float(alpha) < 1.0):
        raise ValueError("alpha 必须在 (0, 1) 区间")
    arm_keys = sorted(str(k) for k in delta_daily_bp_by_arm.keys())
    if not arm_keys:
        raise ValueError("delta_daily_bp_by_arm 不能为空")

    cols: list[np.ndarray] = []
    for ak in arm_keys:
        arr = np.asarray([float(x) for x in delta_daily_bp_by_arm[ak]], dtype=np.float64)
        if arr.shape != (n_days,):
            raise ValueError(f"臂 {ak} 日序列长度 {arr.shape[0]} != dates ({n_days})")
        if not np.all(np.isfinite(arr)):
            raise ValueError(f"臂 {ak} 日序列包含 NaN/Inf")
        cols.append(arr)
    mat_d = np.column_stack(cols)  # (T, M)
    n_arms = mat_d.shape[1]
    eff_lag = min(int(lag), max(1, n_days - 1))
    zeros_ref = [0.0] * n_days

    obs_se = np.zeros(n_arms, dtype=np.float64)
    per_arm_t: dict[str, float | None] = {}
    per_arm_zero_var_pos: dict[str, bool] = {}
    cand_set = (
        {str(x) for x in candidate_arms if str(x) in arm_keys}
        if candidate_arms is not None
        else set(arm_keys)
    )
    best_arm: str | None = None
    obs_max_t_finite: float | None = None
    any_zero_var_pos = False
    for j, ak in enumerate(arm_keys):
        hac = paired_daily_hac(dates, zeros_ref, mat_d[:, j], lag=eff_lag)
        mean_d = float(hac["mean_delta_bp"])
        se_d = float(hac["se_bp"])
        obs_se[j] = se_d
        raw_t = hac["t_stat"]
        is_cand = ak in cand_set
        if se_d <= 1e-12:
            zv_pos = bool(mean_d > 0.0)
            per_arm_zero_var_pos[ak] = zv_pos
            if is_cand and zv_pos:
                any_zero_var_pos = True
                if best_arm is None:
                    best_arm = ak
            per_arm_t[ak] = None if (raw_t is None or not math.isfinite(float(raw_t))) else float(raw_t)
            continue
        per_arm_zero_var_pos[ak] = False
        t_val = mean_d / se_d if raw_t is None else float(raw_t)
        if not math.isfinite(t_val):
            per_arm_t[ak] = None
            continue
        per_arm_t[ak] = float(t_val)
        if is_cand and (obs_max_t_finite is None or t_val > obs_max_t_finite):
            obs_max_t_finite = float(t_val)
            if not any_zero_var_pos:
                best_arm = ak

    # Centered Moving Block Bootstrap
    mat_c = mat_d - np.mean(mat_d, axis=0, keepdims=True)
    eff_block = max(1, min(int(block_length_days), n_days))
    n_starts = n_days - eff_block + 1
    n_blocks = int(math.ceil(float(n_days) / float(eff_block)))
    offsets = np.arange(eff_block, dtype=np.int64)
    valid_se = obs_se > 1e-12
    safe_se = np.where(valid_se, obs_se, 1.0)

    rng = np.random.default_rng(int(seed))
    n_rep = int(n_resamples)
    batch_sz = 200
    max_abs_t_boot = np.empty(n_rep, dtype=np.float64)
    max_pos_t_boot = np.empty(n_rep, dtype=np.float64)
    pos = 0
    while pos < n_rep:
        cur = min(batch_sz, n_rep - pos)
        starts = rng.integers(0, n_starts, size=(cur, n_blocks))
        idx = (starts[:, :, None] + offsets[None, None, :]).reshape(cur, n_blocks * eff_block)[:, :n_days]
        boot_means = np.mean(mat_c[idx], axis=1)  # (cur, M)
        t_boot = np.where(valid_se[None, :], boot_means / safe_se[None, :], 0.0)
        max_abs_t_boot[pos:pos + cur] = np.max(np.abs(t_boot), axis=1)
        max_pos_t_boot[pos:pos + cur] = np.max(t_boot, axis=1)
        pos += cur

    raw_crit_two = float(np.quantile(max_abs_t_boot, 1.0 - float(alpha)))
    crit_two = float(max(float(NOMINAL_95_Z), raw_crit_two))
    crit_one = float(np.quantile(max_pos_t_boot, 1.0 - float(alpha)))

    passed_candidate_arms = sorted(
        ak
        for ak in cand_set
        if per_arm_zero_var_pos.get(ak, False)
        or (per_arm_t.get(ak) is not None and float(per_arm_t[ak]) > crit_two)
    )
    if any_zero_var_pos:
        passed = True
        p_val_two = 1.0 / float(n_rep + 1)
    elif obs_max_t_finite is not None:
        passed = bool(obs_max_t_finite > crit_two)
        p_val_two = float((1 + int(np.count_nonzero(max_abs_t_boot >= obs_max_t_finite))) / float(n_rep + 1))
    else:
        passed = False
        p_val_two = 1.0

    out = {
        "schema": "t0fp.wave4.correlated_arm_mbb_max_t.v1",
        "applied": True,
        "n_days": int(n_days),
        "n_arms": int(n_arms),
        "candidate_arms": sorted(cand_set),
        "passed_candidate_arms": passed_candidate_arms,
        "block_length_days": int(eff_block),
        "n_resamples": int(n_rep),
        "seed": int(seed),
        "alpha": float(alpha),
        "lag": int(eff_lag),
        "obs_max_t": obs_max_t_finite,
        "best_arm": best_arm,
        "zero_variance_positive_arm": bool(any_zero_var_pos),
        "raw_critical_t_two_sided": raw_crit_two,
        "critical_t_two_sided": crit_two,
        "critical_t_one_sided": crit_one,
        "independent_sidak_all28_z": float(SECONDARY_ALL28_SIDAK_Z),
        "independent_sidak_primary4_z": float(PRIMARY_CSI1800_SIDAK_Z),
        "p_value_two_sided": p_val_two,
        "passed": passed,
        "per_arm_t_stat": per_arm_t,
    }
    assert_zero_security_codes(out)
    return out


def build_gate_g2_preregistration_spec() -> dict[str, Any]:
    """Gate G2 v3：第一性原理三档研发分流与终极留出期 MBB max-t 多重检验规则。"""
    return {
        "schema": GATE_G2_RULE_SCHEMA,
        "triage_schema": GATE_G2_TRIAGE_SCHEMA,
        "metric_bound": "pure_t0_net_bp",
        "clean_base_consecutive_nonpositive_entering": int(CLEAN_BASE_CONSECUTIVE_NONPOSITIVE_ENTERING),
        "abolish_28arm_independent_sidak_as_rd_kill_switch": True,
        "dual_ruler_conjunction_abolished": True,
        "paired_comparison_ruler_only": "w3_w4_matched_entry_exit_ruler",
        "primary_csi1800_sidak_z_readonly": float(PRIMARY_CSI1800_SIDAK_Z),
        "secondary_all28_sidak_z_readonly": float(SECONDARY_ALL28_SIDAK_Z),
        "nominal_z_auto_advance": float(NOMINAL_95_Z),
        "rigid_fee_floor_bp": float(RIGID_FEE_FLOOR_BP),
        "target_pure_t0_daily_bp": float(TARGET_PURE_T0_DAILY_BP),
        "holdout_unlock_test": "evaluate_correlated_arm_mbb_max_t",
        "priority_order": [
            "target_achieved_stop",
            "auto_advance_wave5",
            "human_review_pause",
            "branch_circuit_break",
        ],
        "readonly_disclosures": [
            "original_wave3_ruler",
            "standalone_market_non_degradation",
            "sidak_28arm_readonly_intervals",
        ],
    }


def evaluate_w4_p13_stagnation_gate(
    *,
    dates: Sequence[str],
    wave4_pure_t0_daily_bp_by_arm: Mapping[str, Sequence[float]],
    wave3_pure_t0_daily_bp_by_arm: Mapping[str, Sequence[float]],
    global_consecutive_nonpositive_entering: int = ENTERING_WAVE4_GLOBAL_NONPOSITIVE_STREAK,
    clean_base_consecutive_nonpositive_entering: int = CLEAN_BASE_CONSECUTIVE_NONPOSITIVE_ENTERING,
    same_family_clean_base_streak_entering: int | None = None,
    hypothesis_family_wave4: str = "wave4_continuous_anti_cage",
    hypothesis_family_wave3: str = "wave3_four_track_split_regime_lgbm_conditional_exec_relay_ledger",
    metric_name: str = "pure_t0_net_bp",
    target_daily_bp: float = TARGET_PURE_T0_DAILY_BP,
    lag: int = 5,
    original_ruler_wave3_pure_t0_daily_bp_by_arm: Mapping[str, Sequence[float]] | None = None,
    standalone_w4_daily_mean_bp_by_market: Mapping[str, float] | None = None,
    standalone_w3_daily_mean_bp_by_market: Mapping[str, float] | None = None,
    regime_breakdown_by_arm: Mapping[str, Mapping[str, Any]] | None = None,
    physical_metrics: Mapping[str, Any] | None = None,
    mbb_block_length_days: int = DEFAULT_MBB_BLOCK_LENGTH_DAYS,
    mbb_n_resamples: int = DEFAULT_MBB_MIN_RESAMPLES,
    mbb_seed: int = DEFAULT_MBB_SEED,
    catastrophic_regime_dd_bp: float = CATASTROPHIC_REGIME_MAX_DD_BP,
    single_market_collapse_delta_bp: float = -2.0,
) -> dict[str, Any]:
    """Gate G2 v3（保留函数名兼容既有调用）：第一性原理三档分流 + 干净底座首轮归零 + 同尺唯一绑定。

    - 强制唯一绑定 `pure_t0_net_bp`（W4-P18）；
    - 废除 28 臂独立 Šidák 死刑线与双尺合取（原尺与 Šidák 仅作只读披露）；
    - 优先级：`target_achieved_stop` -> `auto_advance_wave5` -> `human_review_pause` -> `branch_circuit_break`；
    - `stagnation_circuit_breaker` 仅在 `branch_circuit_break` 时为 True；
    - `hard_stop_before_wave5` 在非 `auto_advance_wave5` 时为 True。
    """
    if str(metric_name) != "pure_t0_net_bp":
        raise ValueError(
            f"W4-P18 违约：停滞熔断与达标停机判据必须唯一绑定 pure_t0_net_bp，拒绝 {metric_name!r}"
        )
    if int(global_consecutive_nonpositive_entering) < 0:
        raise ValueError("global_consecutive_nonpositive_entering 不能为负")
    if int(clean_base_consecutive_nonpositive_entering) < 0:
        raise ValueError("clean_base_consecutive_nonpositive_entering 不能为负")
    if same_family_clean_base_streak_entering is not None and int(same_family_clean_base_streak_entering) < 0:
        raise ValueError("same_family_clean_base_streak_entering 不能为负")
    common_arms = sorted(set(wave4_pure_t0_daily_bp_by_arm) & set(wave3_pure_t0_daily_bp_by_arm))
    deployable_arms = [k for k in common_arms if not _is_non_selecting_diagnostic_arm(k)]
    non_selecting_arms = [k for k in common_arms if _is_non_selecting_diagnostic_arm(k)]
    if not deployable_arms:
        raise ValueError("Wave 4 与 Wave 3 缺少共同可部署臂 (ARCH1..ARCH4) 以执行 paired_daily_hac")

    n_d = len(dates)
    if n_d < 2:
        raise ValueError("paired_daily_hac 至少需要 2 个交易日")
    eff_lag = min(int(lag), max(1, n_d - 1))

    def _has_catastrophic_dd(arm_k: str) -> bool:
        if regime_breakdown_by_arm is None or arm_k not in regime_breakdown_by_arm:
            return False
        reg_map = regime_breakdown_by_arm[arm_k]
        for reg_v in reg_map.values():
            if isinstance(reg_v, Mapping):
                dd_v = reg_v.get("max_dd_pure_t0_bp")
                if dd_v is not None and math.isfinite(float(dd_v)) and float(dd_v) >= float(catastrophic_regime_dd_bp):
                    return True
        return False

    def _eval_one_arm(arm_k: str) -> tuple[dict[str, Any], bool, bool, bool]:
        w4_s = [float(x) for x in wave4_pure_t0_daily_bp_by_arm[arm_k]]
        w3_s = [float(x) for x in wave3_pure_t0_daily_bp_by_arm[arm_k]]
        if len(w4_s) != n_d or len(w3_s) != n_d:
            raise ValueError(f"臂 {arm_k} 日序列长度与 dates ({n_d}) 不一致")
        hac_vs_w3 = paired_daily_hac(dates, w3_s, w4_s, lag=eff_lag)
        hac_vs_zero = paired_daily_hac(dates, [0.0] * n_d, w4_s, lag=eff_lag)
        mean_d = float(hac_vs_w3["mean_delta_bp"])
        se_d = float(hac_vs_w3["se_bp"])
        raw_t = hac_vs_w3["t_stat"]
        t_clean = None if (raw_t is None or not math.isfinite(float(raw_t))) else float(raw_t)
        is_primary = str(arm_k).startswith(PRIMARY_CSI1800_FAMILY_PREFIX)
        sidak_z = float(PRIMARY_CSI1800_SIDAK_Z if is_primary else SECONDARY_ALL28_SIDAK_Z)
        sidak_low = mean_d - sidak_z * se_d
        sidak_high = mean_d + sidak_z * se_d
        sidak_sig_pos = bool(sidak_low > 0.0)
        nom_sig_pos = bool(float(hac_vs_w3["ci95_low_bp"]) > 0.0)

        orig_nom_low: float | None = None
        orig_nom_ok: bool | None = None
        if original_ruler_wave3_pure_t0_daily_bp_by_arm is not None and arm_k in original_ruler_wave3_pure_t0_daily_bp_by_arm:
            w3_orig_s = [float(x) for x in original_ruler_wave3_pure_t0_daily_bp_by_arm[arm_k]]
            if len(w3_orig_s) != n_d:
                raise ValueError(f"原尺臂 {arm_k} 日序列长度与 dates ({n_d}) 不一致")
            hac_orig = paired_daily_hac(dates, w3_orig_s, w4_s, lag=eff_lag)
            orig_nom_low = float(hac_orig["ci95_low_bp"])
            orig_nom_ok = bool(orig_nom_low > 0.0)

        mean_w4 = float(np.mean(w4_s))
        cat_dd = _has_catastrophic_dd(arm_k)
        target_cand = bool(
            mean_w4 >= float(target_daily_bp)
            and nom_sig_pos
            and float(hac_vs_zero["ci95_low_bp"]) > 0.0
            and not cat_dd
        )
        delta_doc: dict[str, Any] = {
            "mean_delta_bp": mean_d,
            "se_bp": se_d,
            "t_stat": t_clean,
            "ci95_low_bp": float(hac_vs_w3["ci95_low_bp"]),
            "ci95_high_bp": float(hac_vs_w3["ci95_high_bp"]),
            "ci95_low_gt_zero": nom_sig_pos,
            "evaluation_family": ("primary_csi1800_4arm" if is_primary else "secondary_28arm"),
            "sidak_z_readonly": sidak_z,
            "sidak_z": sidak_z,
            "sidak_ci95_low_bp": float(sidak_low),
            "sidak_ci95_high_bp": float(sidak_high),
            "sidak_ci95_low_gt_zero": sidak_sig_pos,
            "dual_ruler_conjunction_passed": nom_sig_pos,
        }
        if original_ruler_wave3_pure_t0_daily_bp_by_arm is not None:
            delta_doc["original_ruler_nominal_ci95_low_bp"] = orig_nom_low
            delta_doc["original_ruler_nominal_gt_zero"] = orig_nom_ok
        return (
            {
                "wave4_mean_pure_t0_net_bp": mean_w4,
                "wave3_mean_pure_t0_net_bp": float(np.mean(w3_s)),
                "delta_vs_wave3_paired_hac": delta_doc,
                "vs_zero_paired_hac": {
                    "mean_delta_bp": float(hac_vs_zero["mean_delta_bp"]),
                    "ci95_low_bp": float(hac_vs_zero["ci95_low_bp"]),
                    "ci95_high_bp": float(hac_vs_zero["ci95_high_bp"]),
                },
                "catastrophic_regime_drawdown": cat_dd,
                "target_candidate": target_cand,
                "target_achieved": False,
            },
            nom_sig_pos,
            sidak_sig_pos,
            target_cand,
        )

    per_arm: dict[str, dict[str, Any]] = {}
    non_selecting_per_arm: dict[str, dict[str, Any]] = {}
    deployable_matched_deltas: dict[str, list[float]] = {}
    any_nom_sig_pos = False
    any_sidak_sig_pos = False
    target_candidates: list[str] = []
    for arm_k in deployable_arms:
        arm_doc, nom_ok, sidak_ok, t_cand = _eval_one_arm(arm_k)
        if nom_ok:
            any_nom_sig_pos = True
        if sidak_ok:
            any_sidak_sig_pos = True
        if t_cand:
            target_candidates.append(arm_k)
        per_arm[arm_k] = arm_doc
        w4_s = wave4_pure_t0_daily_bp_by_arm[arm_k]
        w3_s = wave3_pure_t0_daily_bp_by_arm[arm_k]
        deployable_matched_deltas[arm_k] = [float(w4_s[i]) - float(w3_s[i]) for i in range(n_d)]

    for arm_k in non_selecting_arms:
        arm_doc, _n_ns, _s_ns, _t_ns = _eval_one_arm(arm_k)
        non_selecting_per_arm[arm_k] = arm_doc

    standalone_cmp: dict[str, dict[str, Any]] | None = None
    any_standalone_improved = True
    single_market_collapse = False
    if standalone_w4_daily_mean_bp_by_market is not None and standalone_w3_daily_mean_bp_by_market is not None:
        common_mkts = sorted(set(standalone_w4_daily_mean_bp_by_market) & set(standalone_w3_daily_mean_bp_by_market))
        standalone_cmp = {}
        for mk in common_mkts:
            w4_m = float(standalone_w4_daily_mean_bp_by_market[mk])
            w3_m = float(standalone_w3_daily_mean_bp_by_market[mk])
            d_m = w4_m - w3_m
            standalone_cmp[mk] = {
                "wave4_mean_bp": w4_m,
                "wave3_mean_bp": w3_m,
                "delta_bp": d_m,
                "improved": bool(w4_m > w3_m),
            }
            if d_m <= float(single_market_collapse_delta_bp) and w4_m < 0.0:
                single_market_collapse = True
        any_standalone_improved = bool(any(v["improved"] for v in standalone_cmp.values()))

    pm = dict(physical_metrics or {})
    if bool(pm.get("single_market_collapse", False)):
        single_market_collapse = True

    def _opt_float(val: Any) -> float | None:
        if val is None or isinstance(val, bool):
            return None
        try:
            fv = float(val)
        except (TypeError, ValueError):
            return None
        return fv if math.isfinite(fv) else None

    def _opt_int(val: Any) -> int | None:
        if val is None or isinstance(val, bool):
            return None
        try:
            return int(val)
        except (TypeError, ValueError):
            return None

    pre_fee_gross_bp = _opt_float(pm.get("pre_fee_gross_bp_per_trade"))
    avg_fee_bp = _opt_float(pm.get("avg_fee_bp_per_trade"))
    avg_slip_bp = _opt_float(pm.get("avg_slippage_bp_per_trade"))
    f5_locked_events = _opt_int(pm.get("f5_locked_events"))
    f5_tail_loss_share = _opt_float(pm.get("f5_tail_loss_share"))
    f5_tail_loss_bp = _opt_float(pm.get("f5_tail_loss_bp"))
    f5_improved = pm.get("f5_improved_vs_baseline")
    inv_insuff_rate = _opt_float(pm.get("sellable_inventory_insufficiency_rate"))
    inv_rejects = _opt_int(pm.get("inventory_insufficient_rejects"))
    cash_rejects = _opt_int(pm.get("cash_insufficient_rejects"))
    high_px_elim = pm.get("high_px_gt100_reject_eliminated")
    turnover_mult = _opt_float(pm.get("daily_turnover_multiple"))
    filled_entries = _opt_int(pm.get("filled_entries"))

    if "core_physical_mechanism_improved" in pm and pm["core_physical_mechanism_improved"] is not None:
        core_mech_improved = bool(pm["core_physical_mechanism_improved"])
    else:
        core_mech_improved = bool(f5_improved is True or high_px_elim is True)
    core_mech_worsened = bool(pm.get("core_physical_mechanism_worsened", False))

    best_w4_mean_bp = max(d["wave4_mean_pure_t0_net_bp"] for d in per_arm.values())
    best_delta_bp = max(d["delta_vs_wave3_paired_hac"]["mean_delta_bp"] for d in per_arm.values())
    matched_sig_degraded = all(d["delta_vs_wave3_paired_hac"]["ci95_high_bp"] < 0.0 for d in per_arm.values())

    entering_clean = int(
        same_family_clean_base_streak_entering
        if same_family_clean_base_streak_entering is not None
        else clean_base_consecutive_nonpositive_entering
    )
    renamed_family = str(hypothesis_family_wave4) != str(hypothesis_family_wave3)
    same_family_streak_after = (entering_clean + 1) if (best_delta_bp <= 0.0) else 0

    # 四档优先判定：target_achieved_stop -> auto_advance_wave5 -> human_review_pause -> branch_circuit_break
    mbb_audit: dict[str, Any]
    if target_candidates:
        mbb_audit = evaluate_correlated_arm_mbb_max_t(
            dates=dates,
            delta_daily_bp_by_arm=deployable_matched_deltas,
            candidate_arms=target_candidates,
            block_length_days=int(mbb_block_length_days),
            n_resamples=int(mbb_n_resamples),
            seed=int(mbb_seed),
            lag=eff_lag,
        )
    else:
        mbb_audit = {
            "schema": "t0fp.wave4.correlated_arm_mbb_max_t.v1",
            "applied": False,
            "reason": "target_daily_bp_threshold_not_reached",
            "threshold_bp": float(target_daily_bp),
            "best_deployable_mean_pure_t0_net_bp": float(best_w4_mean_bp),
            "passed_candidate_arms": [],
            "passed": False,
        }

    pre_fee_gross_below_fee = bool(pre_fee_gross_bp is not None and pre_fee_gross_bp < float(RIGID_FEE_FLOOR_BP))
    physical_falsified_gross_below_fee = bool(pre_fee_gross_below_fee and not core_mech_improved)
    branch_break_reasons: list[str] = []
    if same_family_streak_after >= 2:
        branch_break_reasons.append("same_family_clean_base_streak_ge_2")
    if matched_sig_degraded:
        branch_break_reasons.append("matched_ruler_ci95_high_lt_zero")
    if physical_falsified_gross_below_fee:
        branch_break_reasons.append("pre_fee_gross_below_rigid_fee_without_mechanism_improvement")

    passed_cands = set(mbb_audit.get("passed_candidate_arms") or ())
    if target_candidates and bool(mbb_audit.get("passed", False)) and passed_cands:
        decision = "target_achieved_stop"
        for ak in target_candidates:
            per_arm[ak]["target_achieved"] = bool(ak in passed_cands)
    elif any_nom_sig_pos and not single_market_collapse and not core_mech_worsened:
        decision = "auto_advance_wave5"
    elif branch_break_reasons:
        decision = "branch_circuit_break"
    else:
        decision = "human_review_pause"

    is_target_stop = decision == "target_achieved_stop"
    is_auto_adv = decision == "auto_advance_wave5"
    is_pause = decision == "human_review_pause"
    is_break = decision == "branch_circuit_break"

    if physical_falsified_gross_below_fee:
        bottleneck_hint = "pre_fee_gross_below_6_8bp_rigid_fee_floor"
    elif f5_tail_loss_share is not None and f5_tail_loss_share >= 0.25:
        bottleneck_hint = "f5_limit_lock_tail_loss"
    elif inv_insuff_rate is not None and inv_insuff_rate >= 0.20:
        bottleneck_hint = "inventory_or_cash_rejection"
    elif best_w4_mean_bp < float(target_daily_bp):
        bottleneck_hint = "portfolio_turnover_and_capacity_gap"
    else:
        bottleneck_hint = "none_target_reached"

    physical_bottleneck_triage = {
        "gross_vs_rigid_fee_and_slippage": {
            "rigid_fee_floor_bp": float(RIGID_FEE_FLOOR_BP),
            "pre_fee_gross_bp_per_trade": pre_fee_gross_bp,
            "avg_fee_bp_per_trade": avg_fee_bp,
            "avg_slippage_bp_per_trade": avg_slip_bp,
            "gross_minus_rigid_fee_bp": (
                (pre_fee_gross_bp - float(RIGID_FEE_FLOOR_BP))
                if pre_fee_gross_bp is not None
                else None
            ),
            "below_rigid_fee_floor": pre_fee_gross_below_fee,
        },
        "f5_limit_lock_tail_loss_share": {
            "f5_locked_events": f5_locked_events,
            "f5_tail_loss_share": f5_tail_loss_share,
            "f5_tail_loss_bp": f5_tail_loss_bp,
            "improved_vs_baseline": (None if f5_improved is None else bool(f5_improved)),
        },
        "inventory_and_cash_reject_rate": {
            "sellable_inventory_insufficiency_rate": inv_insuff_rate,
            "inventory_insufficient_rejects": inv_rejects,
            "cash_insufficient_rejects": cash_rejects,
            "high_px_gt100_reject_eliminated": (None if high_px_elim is None else bool(high_px_elim)),
        },
        "portfolio_turnover_and_capacity_gap": {
            "daily_turnover_multiple": turnover_mult,
            "filled_entries": filled_entries,
            "best_deployable_mean_pure_t0_net_bp": float(best_w4_mean_bp),
            "target_pure_t0_daily_bp": float(target_daily_bp),
            "gap_to_target_bp": float(target_daily_bp) - float(best_w4_mean_bp),
        },
        "core_physical_mechanism_improved": bool(core_mech_improved),
        "core_physical_mechanism_worsened": bool(core_mech_worsened),
        "primary_bottleneck_hint": bottleneck_hint,
        "branch_break_reasons": branch_break_reasons,
    }

    out = {
        "schema": GATE_G2_TRIAGE_SCHEMA,
        "metric_bound": "pure_t0_net_bp",
        "gate_g2_decision": decision,
        "target_achieved_stop": bool(is_target_stop),
        "auto_advance_wave5": bool(is_auto_adv),
        "human_review_pause": bool(is_pause),
        "branch_circuit_break": bool(is_break),
        "stagnation_circuit_breaker": bool(is_break),
        "hard_stop_before_wave5": bool(not is_auto_adv),
        "hypothesis_family_wave3": str(hypothesis_family_wave3),
        "hypothesis_family_wave4": str(hypothesis_family_wave4),
        "hypothesis_family_renamed": renamed_family,
        "reset_counter_on_rename": False,
        "sidak_abolished_as_rd_kill_switch": True,
        "primary_csi1800_sidak_z": float(PRIMARY_CSI1800_SIDAK_Z),
        "secondary_all28_sidak_z": float(SECONDARY_ALL28_SIDAK_Z),
        "dual_ruler_conjunction_enforced": False,
        "paired_comparison_ruler_only": "w3_w4_matched_entry_exit_ruler",
        "single_market_collapse": bool(single_market_collapse),
        "standalone_market_non_degradation": standalone_cmp,
        "any_standalone_market_improved": any_standalone_improved,
        "historical_parent_global_streak_entering": int(global_consecutive_nonpositive_entering),
        "clean_base_consecutive_nonpositive_entering": int(clean_base_consecutive_nonpositive_entering),
        "same_family_clean_base_streak_entering": int(entering_clean),
        "same_family_clean_base_streak_after": int(same_family_streak_after),
        "global_consecutive_nonpositive_waves_entering": int(entering_clean),
        "global_consecutive_nonpositive_waves_after": int(same_family_streak_after),
        "any_deployable_arm_nominal_sig_pos_vs_wave3": bool(any_nom_sig_pos),
        "any_deployable_arm_sidak_sig_pos_vs_wave3": bool(any_sidak_sig_pos),
        "any_deployable_arm_sig_pos_vs_wave3": bool(any_nom_sig_pos),
        "any_deployable_arm_passed_gate_g2": bool(is_target_stop or is_auto_adv),
        "deployable_arm_count": len(per_arm),
        "excluded_non_selecting_arm_suffixes": list(NON_SELECTING_DIAGNOSTIC_ARM_SUFFIXES),
        "mbb_max_t_audit": mbb_audit,
        "physical_bottleneck_triage": physical_bottleneck_triage,
        "gate_g2_rule_spec": build_gate_g2_preregistration_spec(),
        "arms": per_arm,
        "non_selecting_diagnostic_arms": non_selecting_per_arm,
    }
    assert_zero_security_codes(out)
    return out


def replay_frozen_wave3_60m_baseline(
    *,
    dry_run: bool = True,
    wave3_summary_path: str | Path = DEFAULT_W3_SUMMARY_JSON,
    expected_oof_days: int = 308,
    authorize_step4b_exam: bool = False,
    dates: Sequence[str] | None = None,
    wave4_pure_t0_daily_bp_by_arm: Mapping[str, Sequence[float]] | None = None,
    wave3_pure_t0_daily_bp_by_arm: Mapping[str, Sequence[float]] | None = None,
    global_consecutive_nonpositive_entering: int = ENTERING_WAVE4_GLOBAL_NONPOSITIVE_STREAK,
    clean_base_consecutive_nonpositive_entering: int = CLEAN_BASE_CONSECUTIVE_NONPOSITIVE_ENTERING,
    same_family_clean_base_streak_entering: int | None = None,
    original_ruler_wave3_pure_t0_daily_bp_by_arm: Mapping[str, Sequence[float]] | None = None,
    standalone_w4_daily_mean_bp_by_market: Mapping[str, float] | None = None,
    standalone_w3_daily_mean_bp_by_market: Mapping[str, float] | None = None,
    regime_breakdown_by_arm: Mapping[str, Mapping[str, Any]] | None = None,
    physical_metrics: Mapping[str, Any] | None = None,
    mbb_block_length_days: int = DEFAULT_MBB_BLOCK_LENGTH_DAYS,
    mbb_n_resamples: int = DEFAULT_MBB_MIN_RESAMPLES,
    mbb_seed: int = DEFAULT_MBB_SEED,
) -> dict[str, Any]:
    """内置冻结波次 3 60m 基线重放器（Gate G2 v3 同尺配对与三档分流）。

    阶段 A 默认 `dry_run=True`：仅校验冻结波次 3 汇总 JSON 存在性与纯 T0 水位锚点，不重跑 308 日 OOF，
    不修改任何 TrialLedger。Step 4.B 才允许调用 `dry_run=False` + `authorize_step4b_exam=True`
    配合同尺日序列执行 `evaluate_w4_p13_stagnation_gate(metric_name='pure_t0_net_bp')`。
    """
    sp = Path(wave3_summary_path)
    if not sp.is_file():
        raise FileNotFoundError(f"冻结波次 3 60m 汇总 JSON 不存在: {sp}")
    w3 = json.loads(sp.read_text(encoding="utf-8"))
    if str(w3.get("primary_selection_horizon")) != "60m":
        raise ValueError(f"波次 3 基线主期限不符: {w3.get('primary_selection_horizon')!r}")
    if int(w3.get("n_oof_days", -1)) != int(expected_oof_days):
        raise ValueError(f"波次 3 基线 OOF 日数不符: {w3.get('n_oof_days')} != {expected_oof_days}")
    has_daily = any("daily_pure_t0_net_bp" in a for a in w3.get("arms", {}).values())
    w3_means = {
        k: float(v.get("daily_mean_pure_t0_net_bp", 0.0))
        for k, v in sorted(w3.get("arms", {}).items())
        if not v.get("is_diagnostic_floor", False)
    }
    if dry_run:
        out = {
            "schema": "t0fp.wave4.frozen_wave3_60m_replayer.v1",
            "dry_run": True,
            "oof_executed": False,
            "wave3_summary_sha256": file_sha256(sp),
            "wave3_n_oof_days": int(w3["n_oof_days"]),
            "wave3_has_embedded_daily_series": bool(has_daily),
            "requires_step4b_matched_ruler_replay": bool(not has_daily),
            "wave3_arm_count": len(w3_means),
            "wave3_mean_pure_t0_bp_range": [
                min(w3_means.values()) if w3_means else 0.0,
                max(w3_means.values()) if w3_means else 0.0,
            ],
        }
        assert_zero_security_codes(out)
        return out
    if not authorize_step4b_exam:
        raise PermissionError(
            "replay_frozen_wave3_60m_baseline(dry_run=False) 缺少 authorize_step4b_exam=True"
        )
    if dates is None or wave4_pure_t0_daily_bp_by_arm is None or wave3_pure_t0_daily_bp_by_arm is None:
        raise ValueError(
            "replay_frozen_wave3_60m_baseline(dry_run=False) 必须提供 dates、wave4 与 wave3 同尺日序列"
        )
    gate_res = evaluate_w4_p13_stagnation_gate(
        dates=dates,
        wave4_pure_t0_daily_bp_by_arm=wave4_pure_t0_daily_bp_by_arm,
        wave3_pure_t0_daily_bp_by_arm=wave3_pure_t0_daily_bp_by_arm,
        global_consecutive_nonpositive_entering=global_consecutive_nonpositive_entering,
        clean_base_consecutive_nonpositive_entering=clean_base_consecutive_nonpositive_entering,
        same_family_clean_base_streak_entering=same_family_clean_base_streak_entering,
        metric_name="pure_t0_net_bp",
        original_ruler_wave3_pure_t0_daily_bp_by_arm=original_ruler_wave3_pure_t0_daily_bp_by_arm,
        standalone_w4_daily_mean_bp_by_market=standalone_w4_daily_mean_bp_by_market,
        standalone_w3_daily_mean_bp_by_market=standalone_w3_daily_mean_bp_by_market,
        regime_breakdown_by_arm=regime_breakdown_by_arm,
        physical_metrics=physical_metrics,
        mbb_block_length_days=mbb_block_length_days,
        mbb_n_resamples=mbb_n_resamples,
        mbb_seed=mbb_seed,
    )
    out_exam = {
        "schema": "t0fp.wave4.frozen_wave3_60m_replayer.v1",
        "dry_run": False,
        "oof_executed": True,
        "wave3_summary_sha256": file_sha256(sp),
        "wave3_n_oof_days": int(w3["n_oof_days"]),
        "stagnation_gate": gate_res,
    }
    assert_zero_security_codes(out_exam)
    return out_exam
