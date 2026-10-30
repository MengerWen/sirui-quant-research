#!/usr/bin/env python3
"""从已校验的候选 YAML 生成字节确定的 OVERVIEW.md。"""
from __future__ import annotations

import argparse
from collections import Counter
from html import escape
from pathlib import Path
import sys

from validate_factor_candidates import Catalog, DEFAULT_ROOT, ValidationError, configure_cli_streams, load_catalog


def _cell(value) -> str:
    if isinstance(value, list):
        value = "、".join(str(item) for item in value)
    return escape(str(value), quote=False).replace("|", r"\|").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")


def _table(headers, rows) -> list[str]:
    return ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |",
            *("| " + " | ".join(_cell(value) for value in row) + " |" for row in rows), ""]


def render_overview(catalog: Catalog) -> str:
    dimensions = sorted(catalog.dimensions, key=lambda item: item["dimension_id"])
    families = sorted(catalog.families, key=lambda item: item["family_id"])
    candidates = [item for item in families if item["route"] != "reference"]
    references = [item for item in families if item["route"] == "reference"]
    grouped = {dimension["dimension_id"]: [] for dimension in dimensions}
    coverage: Counter = Counter()
    checked: Counter = Counter()
    for dimension in dimensions:
        checked.update(source["checked"] for source in dimension.get("literature", []))
    for family in candidates:
        dimension_id = family["dimension_id"]
        grouped[dimension_id].append(family)
        for route in family["a_question"] if family["route"] == "A" else ["B"]:
            coverage[dimension_id, route] += 1
        checked.update(source["checked"] for source in family.get("sources", []))
    lines = ["# 因子候选总览", "", "由 `scripts/render_factor_candidates.py` 生成，不手改。", "",
             "## 维度", ""]
    lines += _table(["ID", "名称", "数据领域", "涉及的问题", "优先级", "状态"],
                    [(item["dimension_id"], item["name"], item["data_domains"], item["routes"],
                      item["priority"], item["status"]) for item in dimensions])
    lines += ["## 覆盖矩阵", "", "按族的 A 问题或 B 路线计数，包含所有状态；参照族另列。`—` 表示 0 个族。", ""]
    lines += _table(["维度", "Q1", "Q2", "Q3", "Q4", "B"],
                    [(item["dimension_id"], *(coverage[item["dimension_id"], route] or "—"
                                             for route in ("Q1", "Q2", "Q3", "Q4", "B"))) for item in dimensions])
    lines += ["## 族列表", ""]
    for dimension in dimensions:
        identifier = dimension["dimension_id"]
        lines += [f"### {identifier} · {_cell(dimension['name'])}", ""]
        members = grouped[identifier]
        if not members:
            lines += ["暂无候选族。", ""]
        else:
            lines += _table(["ID", "名称", "路线", "状态", "作用", "作用层级", "成本档"],
                            [(item["family_id"], item["name"], item["route"], item["status"],
                              item.get("role", "—"), item.get("scope", "—"), item.get("cost", "—")) for item in members])
    lines += ["## 参照族", ""]
    lines += _table(["ID", "名称", "市场", "状态", "列数", "权威清单"],
                    [(item["family_id"], item["name"], item["markets"], item["status"],
                      item["column_count"], item["source_registry"]) for item in references])
    market_counts: Counter = Counter()
    for family in references:
        for market in family["markets"]:
            market_counts[market] += family["column_count"]
    lines += _table(["市场", "参照列数合计"], sorted(market_counts.items()))
    lines += ["## 待审核", "", "状态为 `specified` 且尚无 `pass` 记录的族。", ""]
    pending = [item for item in candidates if item["status"] == "specified"
               and not any(review["verdict"] == "pass" for review in item["review"])]
    if pending:
        lines += _table(["ID", "名称", "维度"], [(item["family_id"], item["name"], item["dimension_id"]) for item in pending])
    else:
        lines += ["无。", ""]
    lines += ["## 出处抽查", "", "按维度 literature 和候选族 sources 的条目计数；同一出处在不同条目中分别计数。", ""]
    lines += _table(["checked", "条数"], [(state, checked[state]) for state in ("yes", "failed", "no")])
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--output", type=Path, help="默认写入候选目录的 OVERVIEW.md")
    parser.add_argument("--check", action="store_true", help="只核对已有总览是否与当前输入一致")
    args = parser.parse_args(argv)
    try:
        payload = render_overview(load_catalog(args.root)).encode("utf-8")
        output = args.output or args.root / "OVERVIEW.md"
        if args.check:
            if output.read_bytes() != payload:
                print(f"{output}: 总览与 YAML 不一致", file=sys.stderr)
                return 1
        else:
            output.write_bytes(payload)
    except (ValidationError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"总览{'核对通过' if args.check else '已生成'}：{output}")
    return 0


if __name__ == "__main__":
    configure_cli_streams()
    raise SystemExit(main())
