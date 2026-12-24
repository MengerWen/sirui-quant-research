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
# W4-P13 + W4-P18：跨假设族不重置全局连败熔断与 pure_t0_net_bp 唯一择优锁
# =============================================================================

def build_gate_g2_preregistration_spec() -> dict[str, Any]:
    """O7 / R4 预注册 Gate G2 多重检验、双尺合取与单市非退化判定规则说明。"""
    return {
        "schema": "t0fp.wave4.gate_g2_preregistered_rule.v1",
        "metric_bound": "pure_t0_net_bp",
        "primary_family": "CSI1800__ARCH1..ARCH4 (4 deployable arms)",
        "primary_csi1800_sidak_z_two_sided_95": float(PRIMARY_CSI1800_SIDAK_Z),
        "secondary_family": "remaining 24 deployable arms across 6 slices",
        "secondary_all28_sidak_z_two_sided_95": float(SECONDARY_ALL28_SIDAK_Z),
        "nominal_z_disclosed": float(NOMINAL_95_Z),
        "dual_ruler_conjunction": (
            "At least one deployable arm must achieve sidak_ci95_low_bp > 0 on "
            "w3_w4_matched_entry_exit_ruler AND nominal ci95_low_bp > 0 on original_wave3_ruler"
        ),
        "standalone_market_non_degradation": (
            "At least one standalone market (XSHE or XSHG) pure_t0_net_bp daily mean must strictly "
            "exceed its Wave 3 standalone baseline"
        ),
        "breaker_transition_on_failure": "global_consecutive_nonpositive_waves: 1 -> 2 (unconditional stagnation_circuit_breaker hard stop)",
    }


def evaluate_w4_p13_stagnation_gate(
    *,
    dates: Sequence[str],
    wave4_pure_t0_daily_bp_by_arm: Mapping[str, Sequence[float]],
    wave3_pure_t0_daily_bp_by_arm: Mapping[str, Sequence[float]],
    global_consecutive_nonpositive_entering: int = ENTERING_WAVE4_GLOBAL_NONPOSITIVE_STREAK,
    hypothesis_family_wave4: str = "wave4_continuous_anti_cage",
    hypothesis_family_wave3: str = "wave3_four_track_split_regime_lgbm_conditional_exec_relay_ledger",
    metric_name: str = "pure_t0_net_bp",
    target_daily_bp: float = TARGET_PURE_T0_DAILY_BP,
    lag: int = 5,
    original_ruler_wave3_pure_t0_daily_bp_by_arm: Mapping[str, Sequence[float]] | None = None,
    standalone_w4_daily_mean_bp_by_market: Mapping[str, float] | None = None,
    standalone_w3_daily_mean_bp_by_market: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """W4-P13 + W4-P18 + O7：预注册 Šidák 多重检验 + 双尺合取 + 单市非退化停滞熔断判定器。

    强制唯一绑定 `pure_t0_net_bp`（若传入四分列或整户总收益字段则立即拒错）。
    """
    if str(metric_name) != "pure_t0_net_bp":
        raise ValueError(
            f"W4-P18 违约：停滞熔断与达标停机判据必须唯一绑定 pure_t0_net_bp，拒绝 {metric_name!r}"
        )
    if int(global_consecutive_nonpositive_entering) < 0:
        raise ValueError("global_consecutive_nonpositive_entering 不能为负")
    common_arms = sorted(set(wave4_pure_t0_daily_bp_by_arm) & set(wave3_pure_t0_daily_bp_by_arm))
    deployable_arms = [k for k in common_arms if not _is_non_selecting_diagnostic_arm(k)]
    non_selecting_arms = [k for k in common_arms if _is_non_selecting_diagnostic_arm(k)]
    if not deployable_arms:
        raise ValueError("Wave 4 与 Wave 3 缺少共同可部署臂 (ARCH1..ARCH4) 以执行 paired_daily_hac")

    n_d = len(dates)
    if n_d < 2:
        raise ValueError("paired_daily_hac 至少需要 2 个交易日")

    dual_conj_enforced = original_ruler_wave3_pure_t0_daily_bp_by_arm is not None

    def _eval_one_arm(arm_k: str) -> tuple[dict[str, Any], bool, bool, bool]:
        w4_s = [float(x) for x in wave4_pure_t0_daily_bp_by_arm[arm_k]]
        w3_s = [float(x) for x in wave3_pure_t0_daily_bp_by_arm[arm_k]]
        if len(w4_s) != n_d or len(w3_s) != n_d:
            raise ValueError(f"臂 {arm_k} 日序列长度与 dates ({n_d}) 不一致")
        eff_lag = min(lag, max(1, n_d - 1))
        hac_vs_w3 = paired_daily_hac(dates, w3_s, w4_s, lag=eff_lag)
        hac_vs_zero = paired_daily_hac(dates, [0.0] * n_d, w4_s, lag=eff_lag)
        mean_d = float(hac_vs_w3["mean_delta_bp"])
        se_d = float(hac_vs_w3["se_bp"])
        is_primary = str(arm_k).startswith(PRIMARY_CSI1800_FAMILY_PREFIX)
        sidak_z = float(PRIMARY_CSI1800_SIDAK_Z if is_primary else SECONDARY_ALL28_SIDAK_Z)
        sidak_low = mean_d - sidak_z * se_d
        sidak_high = mean_d + sidak_z * se_d
        sidak_sig_pos = bool(sidak_low > 0.0)
        nom_sig_pos = bool(float(hac_vs_w3["ci95_low_bp"]) > 0.0)

        orig_nom_low: float | None = None
        orig_nom_ok: bool | None = None
        if dual_conj_enforced and original_ruler_wave3_pure_t0_daily_bp_by_arm is not None:
            if arm_k in original_ruler_wave3_pure_t0_daily_bp_by_arm:
                w3_orig_s = [float(x) for x in original_ruler_wave3_pure_t0_daily_bp_by_arm[arm_k]]
                if len(w3_orig_s) != n_d:
                    raise ValueError(f"原尺臂 {arm_k} 日序列长度与 dates ({n_d}) 不一致")
                hac_orig = paired_daily_hac(dates, w3_orig_s, w4_s, lag=eff_lag)
                orig_nom_low = float(hac_orig["ci95_low_bp"])
                orig_nom_ok = bool(orig_nom_low > 0.0)
                arm_conj_ok = bool(sidak_sig_pos and orig_nom_ok)
            else:
                orig_nom_ok = False
                arm_conj_ok = False
        else:
            arm_conj_ok = sidak_sig_pos

        mean_w4 = float(np.mean(w4_s))
        hit_target = bool(mean_w4 >= float(target_daily_bp) and arm_conj_ok and float(hac_vs_zero["ci95_low_bp"]) > 0.0)
        delta_doc: dict[str, Any] = {
            "mean_delta_bp": mean_d,
            "se_bp": se_d,
            "t_stat": (None if hac_vs_w3["t_stat"] is None else float(hac_vs_w3["t_stat"])),
            "ci95_low_bp": float(hac_vs_w3["ci95_low_bp"]),
            "ci95_high_bp": float(hac_vs_w3["ci95_high_bp"]),
            "ci95_low_gt_zero": nom_sig_pos,
            "evaluation_family": ("primary_csi1800_4arm" if is_primary else "secondary_28arm"),
            "sidak_z": sidak_z,
            "sidak_ci95_low_bp": float(sidak_low),
            "sidak_ci95_high_bp": float(sidak_high),
            "sidak_ci95_low_gt_zero": sidak_sig_pos,
            "dual_ruler_conjunction_passed": arm_conj_ok,
        }
        if dual_conj_enforced:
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
                "target_achieved": hit_target,
            },
            sidak_sig_pos,
            arm_conj_ok,
            hit_target,
        )

    per_arm: dict[str, dict[str, Any]] = {}
    non_selecting_per_arm: dict[str, dict[str, Any]] = {}
    any_sidak_sig_pos = False
    any_conj_ok = False
    any_target_achieved = False
    for arm_k in deployable_arms:
        arm_doc, sidak_ok, conj_ok, hit_target = _eval_one_arm(arm_k)
        if sidak_ok:
            any_sidak_sig_pos = True
        if conj_ok:
            any_conj_ok = True
        if hit_target:
            any_target_achieved = True
        per_arm[arm_k] = arm_doc
    # 非择优诊断/legacy/参考臂仅作披露，严禁重置连败计数或触发达标停机
    for arm_k in non_selecting_arms:
        arm_doc, _s_ns, _c_ns, _hit_ns = _eval_one_arm(arm_k)
        non_selecting_per_arm[arm_k] = arm_doc

    standalone_cmp: dict[str, dict[str, Any]] | None = None
    any_standalone_improved = True
    if standalone_w4_daily_mean_bp_by_market is not None and standalone_w3_daily_mean_bp_by_market is not None:
        common_mkts = sorted(set(standalone_w4_daily_mean_bp_by_market) & set(standalone_w3_daily_mean_bp_by_market))
        standalone_cmp = {}
        for mk in common_mkts:
            w4_m = float(standalone_w4_daily_mean_bp_by_market[mk])
            w3_m = float(standalone_w3_daily_mean_bp_by_market[mk])
            standalone_cmp[mk] = {
                "wave4_mean_bp": w4_m,
                "wave3_mean_bp": w3_m,
                "delta_bp": w4_m - w3_m,
                "improved": bool(w4_m > w3_m),
            }
        any_standalone_improved = bool(any(v["improved"] for v in standalone_cmp.values()))

    # 即使 hypothesis_family 改名，也绝对不重置 global_consecutive_nonpositive_waves！
    reset_qualified = bool(any_conj_ok and any_standalone_improved)
    renamed_family = str(hypothesis_family_wave4) != str(hypothesis_family_wave3)
    new_global_streak = 0 if reset_qualified else (int(global_consecutive_nonpositive_entering) + 1)
    breaker_tripped = bool(new_global_streak >= 2)
    out = {
        "schema": "t0fp.wave4.w4_p13_stagnation_gate.v2",
        "metric_bound": "pure_t0_net_bp",
        "hypothesis_family_wave3": str(hypothesis_family_wave3),
        "hypothesis_family_wave4": str(hypothesis_family_wave4),
        "hypothesis_family_renamed": renamed_family,
        "reset_counter_on_rename": False,
        "primary_csi1800_sidak_z": float(PRIMARY_CSI1800_SIDAK_Z),
        "secondary_all28_sidak_z": float(SECONDARY_ALL28_SIDAK_Z),
        "dual_ruler_conjunction_enforced": dual_conj_enforced,
        "standalone_market_non_degradation": standalone_cmp,
        "any_standalone_market_improved": any_standalone_improved,
        "global_consecutive_nonpositive_waves_entering": int(global_consecutive_nonpositive_entering),
        "global_consecutive_nonpositive_waves_after": int(new_global_streak),
        "any_deployable_arm_sidak_sig_pos_vs_wave3": any_sidak_sig_pos,
        "any_deployable_arm_sig_pos_vs_wave3": reset_qualified,
        "any_deployable_arm_passed_gate_g2": reset_qualified,
        "deployable_arm_count": len(per_arm),
        "excluded_non_selecting_arm_suffixes": list(NON_SELECTING_DIAGNOSTIC_ARM_SUFFIXES),
        "stagnation_circuit_breaker": breaker_tripped,
        "hard_stop_before_wave5": breaker_tripped,
        "target_achieved_stop": bool(any_target_achieved and any_standalone_improved),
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
    original_ruler_wave3_pure_t0_daily_bp_by_arm: Mapping[str, Sequence[float]] | None = None,
    standalone_w4_daily_mean_bp_by_market: Mapping[str, float] | None = None,
    standalone_w3_daily_mean_bp_by_market: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """内置冻结波次 3 60m 基线重放器（W4-P13 / W4-P16）。

    阶段 A 默认 `dry_run=True`：仅校验冻结波次 3 汇总 JSON 存在性与纯 T0 水位锚点，不重跑 308 日 OOF，
    不修改任何 TrialLedger。Step 4.B 才允许调用 `dry_run=False` + `authorize_step4b_exam=True`
    配合双尺日序列执行 `evaluate_w4_p13_stagnation_gate(metric_name='pure_t0_net_bp')`。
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
            "requires_step4b_dual_ruler_replay": bool(not has_daily),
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
        metric_name="pure_t0_net_bp",
        original_ruler_wave3_pure_t0_daily_bp_by_arm=original_ruler_wave3_pure_t0_daily_bp_by_arm,
        standalone_w4_daily_mean_bp_by_market=standalone_w4_daily_mean_bp_by_market,
        standalone_w3_daily_mean_bp_by_market=standalone_w3_daily_mean_bp_by_market,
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
