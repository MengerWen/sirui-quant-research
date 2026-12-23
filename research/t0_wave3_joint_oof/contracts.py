"""波次 3 联合 OOF 静态契约、冻结 SHA-256、AST 零裸读、权威解锁时钟与继承 TrialLedger 校验。"""
from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from research.t0_eval_fixture import dev_catalog, wave_spec_schema
from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    assert_zero_security_codes,
    file_sha256,
    scan_ast_raw_parquet_violations,
    scan_source_for_raw_parquet_violations,
)
from research.t0_eval_fixture.eval_kernel import eval_kernel_sha256
from research.t0_relay_ledger.portfolio_templates import verify_inherited_trial_ledgers
from research.t0_track_b.dual_market_eval_v2 import (
    EXPECTED_BOOK_SHA256,
    EXPECTED_V2_DEV_CATALOG_SHA256,
    EXPECTED_V2_KERNEL_SHA256,
    EXPECTED_V2_WAVE_SPEC_SHA256,
)
from research.t0_wave3_synth.split_regime_lgbm import (
    AUTHORITATIVE_TRACK_A_GIT_REVISION,
    SUPPORTED_WAVE3_CONTRACT_SCHEMAS,
    WARMUP_CUTOFF_DATE,
    load_authoritative_unlock_manifest,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
TASK_RUNTIME_ROOT = Path("E:/MG/_TaskRuntime/sirui/active/t0-fp-20261222")
DEFAULT_CONTRACTS_JSON_PATH = TASK_RUNTIME_ROOT / "wave3_specs" / "wave3_four_track_contracts.json"
DEFAULT_UNLOCK_MANIFEST_PATH = TASK_RUNTIME_ROOT / "wave3-track-a-factors" / "column_unlock_manifest.json"
DEFAULT_LEDGER_XSHE_W3A_PATH = TASK_RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshe_warmup_v2.json"
DEFAULT_LEDGER_XSHG_W3A_PATH = TASK_RUNTIME_ROOT / "wave3-track-a-factors" / "factor_screen_ledger_w3_xshg_warmup_v2.json"
DEFAULT_TRACK_B_COST_TABLE_PATH = TASK_RUNTIME_ROOT / "wave3-track-b-exec" / "asymmetric_exec_cost_table_warmup117d.json"
DEFAULT_BOOK_JSON_PATH = TASK_RUNTIME_ROOT / "stage0-wenjie-doris" / "book.json"
DEFAULT_EVENTS_JSON_PATH = TASK_RUNTIME_ROOT / "stage0-wenjie-doris" / "events.json"
DEFAULT_CLOCK_JSON_PATH = TASK_RUNTIME_ROOT / "stage0-wenjie-doris" / "clock.json"
DEFAULT_TRIAL_LEDGER_XSHE_INHERITED = TASK_RUNTIME_ROOT / "wave2-wenjie-synthesis" / "trial_ledger_xshe_wave2.json"
DEFAULT_TRIAL_LEDGER_XSHG_INHERITED = TASK_RUNTIME_ROOT / "track-b-wenjie-dual" / "trial_ledger_xshg.json"
DEFAULT_VERDICT_OUT_DIR = TASK_RUNTIME_ROOT / "wave3-joint-oof-verdict"

_FORBIDDEN_SQL_MODULES = frozenset({
    "pymysql",
    "MySQLdb",
    "sqlalchemy",
    "psycopg2",
    "doris",
    "clickhouse_driver",
    "clickhouse_connect",
})


def scan_zero_sql_imports(package_dir: str | Path) -> list[dict[str, Any]]:
    """AST 静态确认合流包零数据库 SQL 客户端导入。"""
    root = Path(package_dir).resolve()
    hits: list[dict[str, Any]] = []
    targets = [root] if root.is_file() else sorted(root.rglob("*.py"))
    for py_path in targets:
        if "tests" in py_path.parts:
            continue
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=py_path.name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top in _FORBIDDEN_SQL_MODULES:
                        hits.append({"file": py_path.name, "line": node.lineno, "module": alias.name})
            elif isinstance(node, ast.ImportFrom):
                top = (node.module or "").split(".", 1)[0]
                if top in _FORBIDDEN_SQL_MODULES:
                    hits.append({"file": py_path.name, "line": node.lineno, "module": node.module})
    return hits


def load_admitted_factor_lists(
    xshe_screen_ledger_path: str | Path,
    xshg_screen_ledger_path: str | Path,
) -> dict[str, list[str]]:
    """读取轨 A v2 预热期筛选台账中双市各自 48 个入选特征名。"""
    out: dict[str, list[str]] = {}
    for mkt, path in (("XSHE", xshe_screen_ledger_path), ("XSHG", xshg_screen_ledger_path)):
        p = Path(path)
        doc = json.loads(p.read_text(encoding="utf-8"))
        if str(doc.get("market", "")).upper() != mkt:
            raise ValueError(f"轨 A 台账市场不符: {p} market={doc.get('market')!r} != {mkt!r}")
        if int(doc.get("oof_label_days_touched", -1)) != 0:
            raise ValueError(f"轨 A 台账触碰了 OOF 标签: {doc.get('oof_label_days_touched')}")
        if int(doc.get("database_queries", -1)) != 0:
            raise ValueError(f"轨 A 台账 database_queries != 0: {doc.get('database_queries')}")
        if str(doc.get("max_label_eval_date", "")) > WARMUP_CUTOFF_DATE:
            raise ValueError(f"轨 A 台账 max_label_eval_date 越界: {doc.get('max_label_eval_date')}")
        admitted = [str(c) for c in doc.get("admitted_factors", ())]
        if len(admitted) != 48:
            raise ValueError(f"轨 A {mkt} 入选特征数异常: {len(admitted)} != 48")
        out[mkt] = admitted
    return out


def verify_wave3_joint_contracts(
    *,
    contracts_json_path: str | Path = DEFAULT_CONTRACTS_JSON_PATH,
    unlock_manifest_path: str | Path = DEFAULT_UNLOCK_MANIFEST_PATH,
    xshe_screen_ledger_path: str | Path = DEFAULT_LEDGER_XSHE_W3A_PATH,
    xshg_screen_ledger_path: str | Path = DEFAULT_LEDGER_XSHG_W3A_PATH,
    track_b_cost_table_path: str | Path = DEFAULT_TRACK_B_COST_TABLE_PATH,
    book_json_path: str | Path = DEFAULT_BOOK_JSON_PATH,
    events_json_path: str | Path = DEFAULT_EVENTS_JSON_PATH,
    clock_json_path: str | Path = DEFAULT_CLOCK_JSON_PATH,
    trial_ledger_xshe_path: str | Path = DEFAULT_TRIAL_LEDGER_XSHE_INHERITED,
    trial_ledger_xshg_path: str | Path = DEFAULT_TRIAL_LEDGER_XSHG_INHERITED,
    expected_pre_xshe: int = 7,
    expected_pre_xshg: int = 2,
    extra_ast_scan_paths: Sequence[str | Path] = (),
) -> dict[str, Any]:
    """端到端校验 4 冻结哈希、AST 零裸读、零 SQL、解锁清单、双市 48 列、成本表与继承 TrialLedger。"""
    k_sha = eval_kernel_sha256()
    if k_sha != EXPECTED_V2_KERNEL_SHA256:
        raise RuntimeError(f"eval_kernel.py SHA-256 漂移: {k_sha} != {EXPECTED_V2_KERNEL_SHA256}")
    c_sha = file_sha256(Path(dev_catalog.__file__).resolve())
    if c_sha != EXPECTED_V2_DEV_CATALOG_SHA256:
        raise RuntimeError(f"dev_catalog.py SHA-256 漂移: {c_sha} != {EXPECTED_V2_DEV_CATALOG_SHA256}")
    w_sha = file_sha256(Path(wave_spec_schema.__file__).resolve())
    if w_sha != EXPECTED_V2_WAVE_SPEC_SHA256:
        raise RuntimeError(f"wave_spec_schema.py SHA-256 漂移: {w_sha} != {EXPECTED_V2_WAVE_SPEC_SHA256}")
    b_sha = file_sha256(Path(book_json_path).resolve())
    if b_sha != EXPECTED_BOOK_SHA256:
        raise RuntimeError(f"book.json SHA-256 漂移: {b_sha} != {EXPECTED_BOOK_SHA256}")

    contract_p = Path(contracts_json_path).resolve()
    contract_doc = json.loads(contract_p.read_text(encoding="utf-8"))
    if contract_doc.get("schema") not in SUPPORTED_WAVE3_CONTRACT_SCHEMAS:
        raise ValueError(f"不支持的波次 3 契约 schema: {contract_doc.get('schema')!r}")
    fi = contract_doc.get("frozen_invariants", {})
    if fi.get("max_date") != DEV_MAX_DATE or fi.get("warmup_cutoff_date") != WARMUP_CUTOFF_DATE:
        raise ValueError("波次 3 契约日期防火墙字段不符")

    # AST 零裸读 Parquet 扫描
    research_root = Path(__file__).resolve().parents[1]
    scan_dirs = [
        research_root / "t0_eval_fixture",
        research_root / "t0_track_b",
        research_root / "t0_exec_model",
        research_root / "t0_wave2",
        research_root / "t0_wave3_synth",
        research_root / "t0_relay_ledger",
        research_root / "t0_wave3_joint_oof",
        REPO_ROOT / "scripts" / "run_t0_wave3_joint_oof.py",
        *(Path(p) for p in extra_ast_scan_paths),
    ]
    ast_violations: list[dict[str, Any]] = []
    for target in scan_dirs:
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
    cli_p = REPO_ROOT / "scripts" / "run_t0_wave3_joint_oof.py"
    if cli_p.is_file():
        sql_hits.extend(scan_zero_sql_imports(cli_p))
    if sql_hits:
        raise RuntimeError(f"合流包检测到禁止的 SQL 导入: {sql_hits}")

    unlock_map, unlock_meta = load_authoritative_unlock_manifest(
        unlock_manifest_path,
        expected_git_revision=AUTHORITATIVE_TRACK_A_GIT_REVISION,
    )
    admitted = load_admitted_factor_lists(xshe_screen_ledger_path, xshg_screen_ledger_path)

    # 校验轨 B 480 格成本表与预热期防火墙
    tb_p = Path(track_b_cost_table_path).resolve()
    tb_doc = json.loads(tb_p.read_text(encoding="utf-8"))
    if tb_doc.get("schema") != "t0fp.wave3.conditional_exit_calibration.v1":
        raise ValueError(f"轨 B 成本表 schema 不符: {tb_doc.get('schema')!r}")
    if str(tb_doc.get("max_calibration_date", "")) > WARMUP_CUTOFF_DATE:
        raise ValueError(f"轨 B 成本表越界: {tb_doc.get('max_calibration_date')}")
    if int(tb_doc.get("oof_label_days_touched", -1)) != 0:
        raise ValueError("轨 B 成本表 oof_label_days_touched != 0")
    n_bth = len(tb_doc.get("cells_by_board_ticket_horizon", {}))
    if n_bth != 480:
        raise ValueError(f"轨 B 成本表 cells_by_board_ticket_horizon 桶数 {n_bth} != 480")

    for aux_p in (Path(events_json_path), Path(clock_json_path)):
        if not aux_p.is_file():
            raise FileNotFoundError(f"缺少 Stage0 参考文件: {aux_p}")

    tl_pre = verify_inherited_trial_ledgers(
        trial_ledger_xshe_path,
        trial_ledger_xshg_path,
        expected_xshe=expected_pre_xshe,
        expected_xshg=expected_pre_xshg,
    )

    summary = {
        "schema": "t0fp.wave3.joint_oof_contract_check.v1",
        "contracts_schema": str(contract_doc["schema"]),
        "contracts_json_sha256": file_sha256(contract_p),
        "frozen_eval_kernel_sha256": k_sha,
        "frozen_dev_catalog_sha256": c_sha,
        "frozen_wave_spec_schema_sha256": w_sha,
        "frozen_book_json_sha256": b_sha,
        "track_b_cost_table_sha256": file_sha256(tb_p),
        "track_b_n_cells_board_ticket_horizon": n_bth,
        "events_json_sha256": file_sha256(Path(events_json_path)),
        "clock_json_sha256": file_sha256(Path(clock_json_path)),
        "unlock_manifest_meta": unlock_meta,
        "admitted_factor_counts": {k: len(v) for k, v in admitted.items()},
        "ast_raw_parquet_violations": 0,
        "sql_client_imports": 0,
        "database_queries": 0,
        "trial_ledger_pre_check": tl_pre,
        "verified": True,
    }
    assert_zero_security_codes(summary)
    return summary
