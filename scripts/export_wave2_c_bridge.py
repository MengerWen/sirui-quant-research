#!/usr/bin/env python3
"""波次 2 轨道 C 深市（XSHE）净化特征桥接导出 CLI 入口。

正式运行在 `run_guarded.py` 的 cgroup 护栏下执行，强制：
- 仅允许访问本桶 MinIO 对象存储（`StorageOnly` audit hook，`blocked_connections == 0`）；
- 全程 `database_queries == 0`；
- 校验冻结文件 SHA-256、AST 零裸读 Parquet、`max_date <= 2025-09-30` 与零证券代码 `bridge_summary.json`。
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
for extra in (REPO_ROOT, REPO_ROOT / "scripts", REPO_ROOT / "因子/algobench/src"):
    s_path = str(extra)
    if s_path not in sys.path:
        sys.path.insert(0, s_path)

from research.t0_eval_fixture.__main__ import check_guard, constrain_io
from research.t0_eval_fixture.dev_catalog import assert_zero_security_codes
from research.t0_eval_fixture.inputs import verify
from research.t0_eval_fixture.wave2_c_bridge_exporter import execute_wave2_c_bridge_export


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("pilot_gate", "full"), required=True)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--request-sha", required=True)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, default=None)
    parser.add_argument("--skip-guard-check", action="store_true", help="仅限非正式本地测试使用")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if not args.skip_guard_check:
        check_guard()

    req_raw = verify(args.request.read_bytes(), args.request_sha)
    req = json.loads(req_raw)
    if req.get("exchange") != "XSHE":
        raise ValueError(f"轨道 C 桥接导出仅支持深市 XSHE，收到: {req.get('exchange')!r}")

    import os
    os.environ["SIRUI_BRIDGE_CONSTRAIN_IO"] = "XSHE"
    io_guard = constrain_io("XSHE")
    git_rev = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=str(REPO_ROOT), text=True
    ).strip()

    summary = execute_wave2_c_bridge_export(
        request=req,
        contract_path=args.contract,
        out_dir=args.out,
        mode=args.mode,
        scratch_root=args.scratch,
        git_revision=git_rev,
    )
    if io_guard.blocked:
        raise RuntimeError(f"检测到非存储网络连接 (blocked={io_guard.blocked})，拒绝签收")

    # 补充网络隔离审计字段并原子重写 bridge_summary.json
    summary_path = args.out / "bridge_summary.json"
    doc = json.loads(summary_path.read_text(encoding="utf-8"))
    doc["blocked_connections"] = int(io_guard.blocked)
    doc["network_check"] = "python_socket_connect"
    doc["request_sha256"] = args.request_sha
    doc["contract_sha256"] = sha256(args.contract.read_bytes()).hexdigest()
    assert_zero_security_codes(doc)

    raw = (json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    from algobench.artifact_io import ObjectPublication
    pub = ObjectPublication.for_path(args.out)
    if pub is not None:
        tmp_local = (args.scratch or Path("/tmp")) / f"bridge_summary_{git_rev[:8]}.json"
        tmp_local.parent.mkdir(parents=True, exist_ok=True)
        tmp_local.write_bytes(raw)
        pub.upload(tmp_local, summary_path)
        tmp_local.unlink(missing_ok=True)
    else:
        tmp_p = summary_path.with_name(".bridge_summary.json.tmp")
        tmp_p.write_bytes(raw)
        tmp_p.replace(summary_path)

    print(
        json.dumps(
            {
                "mode": doc["mode"],
                "passed": doc["passed"],
                "days_exported": doc["days_exported"],
                "max_date": doc["max_date"],
                "database_queries": doc["database_queries"],
                "blocked_connections": doc["blocked_connections"],
                "daily_priors_rows": doc["daily_priors"]["rows"],
                "minute_files": doc["minute_features"]["file_count"],
                "total_wall_seconds": doc["runtime_profile"]["total_wall_seconds"],
                "projected_full_425d_seconds": doc["runtime_profile"]["projected_full_425d_seconds"],
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
        flush=True,
    )
    return 0 if doc["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
