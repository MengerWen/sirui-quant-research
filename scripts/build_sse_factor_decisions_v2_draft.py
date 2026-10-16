"""合并已审计静态依赖和已覆盖Z指标；不把未完成实验写成最终决定。"""
from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports/2026-10"
EVIDENCE = REPORTS / "2026-10-16-sse-factor-error-evidence"


def main():
    with (REPORTS / "2026-10-16-sse-factor-static-dependencies.csv").open(encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    summary = json.loads((EVIDENCE / "Z-existing-summary.json").read_text(encoding="utf-8"))
    metrics = {r["column"]: r for r in summary["metrics"]}
    assert len(rows) == len({r["column"] for r in rows}) == 356
    assert {r["column"] for r in rows if r["bank"] == "old"} == set(metrics)
    for row in rows:
        m = metrics.get(row["column"], {})
        row.update(decision="待完成C3；停止条件已触发，未作最终分类",
            empirical_status="Z只覆盖2888股日，002407未完成；原面板另5行未认证；R/P/合并未测",
            error_rule_evidence="2026-10-16-sse-factor-error-sources.md",
            Z_coverage="2026-06-30:2888/2894" if m else "不在旧库流水线；本轮未测",
            Z_equal_fraction=m.get("equal_fraction", ""), Z_median=m.get("median", ""),
            Z_p99=m.get("p99", ""), Z_maximum=m.get("maximum", ""),
            Z_maximum_code=m.get("maximum_code", ""), Z_scale=m.get("scale", ""),
            Z_scale_rule=m.get("scale_rule", ""), Z_paired_finite=m.get("paired_finite", ""),
            Z_missing_changes=m.get("missing_changes", ""), R_p99="", P_p99="", combined_p99="",
            combined_maximum="", SSE_representativeness="未完成；不得直接把深市比例作为沪市界限",
            numeric_evidence="2026-10-16-sse-factor-error-evidence/Z-existing-summary.json" if m else "",
            proposed_definition="")
        if row["logical_factor"] in ("dm03", "dm04"):
            row["decision"] = "停用；沿用2026-10-08决定"
            row["empirical_status"] = "不以本轮未完成实测改变既定停用决定"
        elif not m:
            row["empirical_status"] = "不在旧库流水线；72列的独立分析尚未完成"
        elif not m["paired_finite"]:
            row["empirical_status"] = "已覆盖原值全缺失，无有限值误差分位数；R/P/合并未测"
    destination = EVIDENCE / "factor-decisions-v2-draft.csv"
    with destination.open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(json.dumps(dict(rows=len(rows), final_decisions=False, output=str(destination))))


if __name__ == "__main__":
    main()
