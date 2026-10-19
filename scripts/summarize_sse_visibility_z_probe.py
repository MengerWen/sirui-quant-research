"""汇总既有Z核对数值；未完成股票日排除并明确覆盖，不运行因子。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import pandas as pd

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.visibility_reuse import DAY, LEGACY, ROOT
from algobench.audits.comparison import error_summary
from algobench.audits.server_inputs import sha, write
from algobench.formal_preregister_loader import load_count_proxy_registry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    started = time.perf_counter()
    probe = json.loads(args.probe.read_text())
    certified = json.loads(Path(probe["input_receipt"]["path"]).read_text())
    if sha(probe["input_receipt"]["path"]) != probe["input_receipt"]["sha256"] or not certified["passed"]:
        raise ValueError("输入认证收据身份错误")
    old = json.loads((LEGACY / f"orig-{DAY}" / "result.json").read_text())
    panel = old["output_files"][0]
    if sha(panel["path"]) != panel["sha256"]:
        raise ValueError("原始面板哈希不符")
    original = pd.read_parquet(panel["path"]).set_index("code")
    failed = {r["code"] for r in probe["records"] if "error" in r}
    certified_codes = {r["code"] for r in certified["records"]}
    covered = sorted(certified_codes - failed)
    columns = sorted(load_count_proxy_registry(ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml").formal_factor_ids)
    changed = original.loc[covered, columns].copy()
    for record in probe["records"]:
        if "error" not in record:
            if not record["original_verified"]:
                raise ValueError("受影响股票日原值尚未逐位验收")
            changed.loc[record["code"]] = pd.Series(record["values"])
    metrics = []
    for column in columns:
        summary = error_summary(original.loc[covered, column], changed[column], scale_reference=original[column])
        position = summary.pop("maximum_position")
        metrics.append(dict(column=column, covered_stock_days=len(covered),
            maximum_code=covered[position] if position is not None else None, **summary))
    missing_evidence = sorted(set(original.index)-certified_codes)
    output = dict(schema="sse-visibility-Z-covered-results-v1", date=DAY,
        all_stock_days_completed=not failed and not missing_evidence,
        original_panel_rows=len(original), covered_stock_days=len(covered),
        failed_codes=sorted(failed), panel_codes_without_input_evidence=missing_evidence,
        affected_stock_days_completed=sum("error" not in r for r in probe["records"]),
        zero_unchanged_stock_days_reused=len(covered)-sum("error" not in r for r in probe["records"]),
        scale_population="all finite original panel stock-day values including uncovered rows",
        metrics=metrics, original_panel=panel,
        probe=dict(path=str(args.probe), sha256=sha(args.probe)),
        new_factor_runs=0, new_queries=0, wall_seconds=time.perf_counter()-started)
    write(args.output, output)
    print(json.dumps(dict(covered=len(covered), failed=sorted(failed), missing_evidence=missing_evidence,
        worst=max(metrics,key=lambda r:r["maximum"] or 0))),flush=True)


if __name__ == "__main__":
    main()
