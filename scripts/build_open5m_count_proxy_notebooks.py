#!/usr/bin/env python3
"""Generate one research Notebook for every formal Open5m proxy-bank column."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Mapping

import nbformat as nbf


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_preregister_loader import (  # noqa: E402
    load_count_proxy_registry,
    load_preregister_document,
)


DEFAULT_OUTPUT = REPO_ROOT / "因子/algobench/research/新factors_open5m_cancel_phase_v1"
LAYER_DIRECTORIES = {
    "L1": "第一层_L1_老scorer计数侧投影",
    "L1_diagnostic": "诊断层_L1_市场行为状态",
    "L2": "第二层_L2_多证据共识",
    "L3": "第三层_L3_订单微观结构情境",
    "L4": "第四层_L4_股票日窗口状态",
    "L5": "第五层_L5_算法目的与流动性机制",
    "cancel_phase_v1": "撤单相位_cancel_phase_v1",
}
KIND_DESCRIPTIONS = {
    "base_scorer_projection": "老 scorer 的 count 定义加买卖侧投影；沿用原因子编号。",
    "market_behavior_diagnostic": "市场行为状态诊断列，不进入正式候选排序。",
    "continuous_consensus": "多个算法证据族连续强度的共识聚合。",
    "order_context_interaction": "算法联合强度与订单级微观结构情境的交互。",
    "window_state_interaction": "算法联合强度与股票日窗口状态的交互。",
    "algorithm_purpose": "算法目的或流动性机制的定向聚合。",
    "cancel_phase_factor": "等权撤单消息的跨事件、跨周期或跨订单圆周相位效应量。",
}
SAFE_ALIAS = re.compile(r"[^0-9A-Za-z_-]+")


def _definition_lookup(document: Mapping[str, object]) -> dict[str, Mapping[str, object]]:
    raw = document.get("count_proxy_registry")
    if not isinstance(raw, Mapping):
        raise ValueError("count_proxy_registry must be a mapping")
    result: dict[str, Mapping[str, object]] = {}
    for key in ("consensus", "contexts", "window_states", "purposes"):
        rows = raw.get(key)
        if not isinstance(rows, list):
            raise ValueError(f"count_proxy_registry.{key} must be a list")
        for row in rows:
            if not isinstance(row, Mapping) or not str(row.get("id", "")):
                raise ValueError(f"invalid {key} declaration")
            result[str(row["id"])] = dict(row)
    phase = document.get("cancel_phase_registry")
    if isinstance(phase, Mapping):
        families = phase.get("families")
        if not isinstance(families, list):
            raise ValueError("cancel_phase_registry.families must be a list")
        for row in families:
            if not isinstance(row, Mapping) or not str(row.get("family_id", "")):
                raise ValueError("invalid cancel phase family declaration")
            result[str(row["family_id"])] = dict(row)
    records = document.get("records")
    if not isinstance(records, list):
        raise ValueError("base factor records are required")
    for row in records:
        if isinstance(row, Mapping) and str(row.get("record_id", "")):
            result[str(row["record_id"])] = dict(row)
    return result


def _short_alias(item: Mapping[str, object]) -> str:
    kind = str(item["kind"])
    logical = str(item["logical_factor_id"])
    projection = str(item.get("projection", ""))
    if kind == "cancel_phase_factor":
        value = (
            f"{logical}__p{item['period_ms']}"
            f"__{item['kernel']}"
        )
    elif kind == "base_scorer_projection":
        value = f"{item['source_scorer']}__{projection}"
    elif kind == "market_behavior_diagnostic":
        value = f"{item['source_scorer']}__diagnostic"
    elif projection not in {"", "total", "purpose_specific"}:
        value = f"{logical}__{projection}"
    else:
        value = logical
    alias = SAFE_ALIAS.sub("_", value).strip("_")
    if not alias or len(alias) > 120:
        raise ValueError(f"unsafe Notebook alias: {value!r}")
    return alias


def _factor_definition(
    item: Mapping[str, object], definitions: Mapping[str, Mapping[str, object]]
) -> dict[str, object]:
    key = str(
        item.get("source_record_id")
        or item.get("component_id")
        or item.get("context")
        or item.get("logical_factor_id")
        or ""
    )
    source = dict(definitions.get(key, {}))
    return {
        "description": KIND_DESCRIPTIONS[str(item["kind"])],
        "source_declaration": source,
        "implementation": {
            "base_scorer_projection": "algobench.formal_proxy_bank",
            "market_behavior_diagnostic": "algobench.formal_proxy_bank",
            "continuous_consensus": "algobench.formal_proxy_bank",
            "order_context_interaction": "algobench.formal_contexts",
            "window_state_interaction": "algobench.formal_contexts",
            "algorithm_purpose": "algobench.algorithm_purpose_factors",
            "cancel_phase_factor": "algobench.cancel_phase_factors",
        }[str(item["kind"])],
    }


def build_notebook(
    item: Mapping[str, object],
    *,
    registry_hash: str,
    definition: Mapping[str, object],
    kernel_name: str = "rq",
) -> nbf.NotebookNode:
    factor_id = str(item["factor_id"])
    alias = _short_alias(item)
    layer = str(item["layer"])
    metadata = {
        "factor_id": factor_id,
        "short_alias": alias,
        "logical_factor_id": str(item["logical_factor_id"]),
        "kind": str(item["kind"]),
        "layer": layer,
        "projection": str(item.get("projection", "")),
        "denominator": str(item["denominator"]),
        "source_scorer": str(item.get("source_scorer", "")),
        "period_ms": item.get("period_ms"),
        "kernel": item.get("kernel"),
        "definition": dict(definition),
        "registry_hash": registry_hash,
        "evaluation_id": "intraday_open5m_vwap0944_0945_v1",
        "label_family_id": "intraday_vwap_0944_0945_from_0935_v1",
        "evaluation_period": "2025-01-02..2026-06-30（排除 2026-03-23..2026-03-27）",
        "template_state": "unexecuted",
    }
    notebook = nbf.v4.new_notebook()
    notebook.metadata["kernelspec"] = {
        "name": kernel_name,
        "display_name": f"Python ({kernel_name})",
        "language": "python",
    }
    notebook.metadata["sirui"] = metadata
    declaration = json.dumps(
        definition.get("source_declaration", {}), ensure_ascii=False, sort_keys=True
    )
    notebook.cells = [
        nbf.v4.new_markdown_cell(
            f"# `{alias}`\n\n"
            f"- 正式因子列：`{factor_id}`\n"
            f"- 逻辑编号：`{item['logical_factor_id']}`\n"
            f"- 分层：`{layer}` / `{LAYER_DIRECTORIES[layer]}`\n"
            f"- 类型：`{item['kind']}`\n"
            f"- 投影：`{item.get('projection', '')}`\n"
            f"- 分母：`{item['denominator']}`\n"
            f"- 逻辑说明：{definition['description']}\n"
            f"- 实现入口：`{definition['implementation']}`\n"
            f"- registry 声明：`{declaration}`\n\n"
            "本 Notebook 只读取冻结 registry 对应的正式历史评价结果；"
            "不会重算因子，也不会自动修改因子状态。"
        ),
        nbf.v4.new_code_cell(
            "import json\n"
            "import os\n"
            "from pathlib import Path\n"
            "import pandas as pd\n"
            "from IPython.display import display\n\n"
            f"FACTOR_ID = {factor_id!r}\n"
            f"EXPECTED_REGISTRY_HASH = {registry_hash!r}\n"
            "_root_value = os.environ.get('SIRUI_OPEN5M_COUNT_PROXY_RUN_ROOT')\n"
            "if not _root_value:\n"
            "    raise RuntimeError('请设置 SIRUI_OPEN5M_COUNT_PROXY_RUN_ROOT')\n"
            "RUN_ROOT = Path(_root_value).expanduser().resolve()\n"
            "result = json.loads((RUN_ROOT / 'FORMAL_STUDY_RESULT.json').read_text(encoding='utf-8'))\n"
            "evaluation = json.loads((RUN_ROOT / 'evaluation/EVALUATION_RESULT.json').read_text(encoding='utf-8'))\n"
            "if result.get('status') != 'complete' or evaluation.get('status') != 'success':\n"
            "    raise RuntimeError('正式全历史任务或评价尚未完成')\n"
            "if evaluation.get('registry_hash') != EXPECTED_REGISTRY_HASH:\n"
            "    raise RuntimeError('评价结果与 Notebook registry hash 不一致')\n"
            "daily = pd.read_parquet(RUN_ROOT / 'evaluation/daily_ic.parquet')\n"
            "summary = pd.read_parquet(RUN_ROOT / 'evaluation/period_summary.parquet')\n"
            "factor_daily = daily.loc[daily['record_id'].eq(FACTOR_ID)].copy()\n"
            "factor_summary = summary.loc[summary['record_id'].eq(FACTOR_ID)].copy()\n"
            "if factor_daily.empty or factor_summary.empty:\n"
            "    raise RuntimeError(f'评价结果缺少因子 {FACTOR_ID}')\n"
            "display(pd.DataFrame([{'run_kind': result['run_kind'], 'start': result['start'], "
            "'end': result['end'], 'factor_id': FACTOR_ID, 'days': factor_daily['date'].nunique()}]))"
        ),
        nbf.v4.new_code_cell(
            "display(factor_summary.round(6))"
        ),
        nbf.v4.new_code_cell(
            "diagnostic_columns = [column for column in [\n"
            "    'date', 'n', 'pearson_ic', 'rank_ic'\n"
            "] if column in factor_daily.columns]\n"
            "display(factor_daily[diagnostic_columns].round(6))\n"
            "display(factor_daily[['pearson_ic', 'rank_ic']].describe().round(6))"
        ),
        nbf.v4.new_code_cell(
            "plot_frame = factor_daily.set_index('date')[['pearson_ic', 'rank_ic']]\n"
            "axes = plot_frame.plot(subplots=True, figsize=(12, 6), grid=True, "
            "title=[f'{FACTOR_ID}: daily IC', f'{FACTOR_ID}: daily RankIC'])\n"
            "cumulative = plot_frame.fillna(0).cumsum().plot(figsize=(12, 4), grid=True, "
            "title=f'{FACTOR_ID}: cumulative IC diagnostics')\n"
            "axes, cumulative"
        ),
        nbf.v4.new_markdown_cell(
            "## 人工判断（留空）\n\n"
            "请在检查覆盖率、日度 IC/RankIC 稳定性、异常日和经济含义后填写；"
            "程序不会依据 IC、ICIR 或显著性自动写入有效/无效结论。"
        ),
    ]
    for position, cell in enumerate(notebook.cells):
        cell["id"] = hashlib.sha256(
            f"{factor_id}:{position}".encode("utf-8")
        ).hexdigest()[:8]
    return notebook


def generate_notebooks(
    *,
    registry_path: str | Path,
    output_root: str | Path = DEFAULT_OUTPUT,
    kernel_name: str = "rq",
    refresh: bool = False,
    factor_kind: str | None = None,
) -> tuple[Path, tuple[Path, ...]]:
    if factor_kind == "cancel_phase":
        from algobench.cancel_phase_registry import load_cancel_phase_only_registry, cancel_phase_registry_hash
        from build_open5m_cancel_phase_report import build_phase_notebooks
        load_cancel_phase_only_registry(registry_path)
        return build_phase_notebooks(output_root, cancel_phase_registry_hash())
    if factor_kind is not None:
        raise ValueError(f"unsupported factor kind: {factor_kind}")
    registry = load_count_proxy_registry(registry_path)
    document = load_preregister_document(registry_path)
    definitions = _definition_lookup(document)
    root = Path(output_root).expanduser().resolve()
    if root.exists() and any(root.iterdir()):
        index_path = root / "NOTEBOOK_INDEX.json"
        if not refresh or not index_path.is_file():
            raise FileExistsError(f"Notebook output root must be new or empty: {root}")
        existing_index = json.loads(index_path.read_text(encoding="utf-8"))
        expected_files = {
            str(row.get("relative_path", ""))
            for row in existing_index.get("notebooks", [])
            if isinstance(row, Mapping)
        }
        observed_files = {
            path.relative_to(root).as_posix() for path in root.rglob("*.ipynb")
        }
        if (
            existing_index.get("schema_version")
            != "open5m-count-proxy-notebook-index-v1"
            or existing_index.get("registry_hash") != registry.registry_hash
            or existing_index.get("factor_count") != len(registry.factor_ids)
            or expected_files != observed_files
        ):
            raise ValueError("refusing to refresh an unowned or incomplete Notebook root")
    root.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    entries: list[dict[str, object]] = []
    aliases: set[str] = set()
    for item in registry.manifest:
        alias = _short_alias(item)
        if alias in aliases:
            raise ValueError(f"duplicate Notebook alias: {alias}")
        aliases.add(alias)
        layer = str(item["layer"])
        if layer not in LAYER_DIRECTORIES:
            raise ValueError(f"unsupported count-proxy layer: {layer}")
        relative = Path(LAYER_DIRECTORIES[layer]) / f"{alias}.ipynb"
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        notebook = build_notebook(
            item,
            registry_hash=registry.registry_hash,
            definition=_factor_definition(item, definitions),
            kernel_name=kernel_name,
        )
        temporary = path.with_name(f".{path.name}.tmp")
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            nbf.write(notebook, handle)
        os.replace(temporary, path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        entries.append(
            {
                "factor_id": str(item["factor_id"]),
                "logical_factor_id": str(item["logical_factor_id"]),
                "kind": str(item["kind"]),
                "layer": layer,
                "projection": str(item.get("projection", "")),
                "relative_path": relative.as_posix(),
                "sha256": digest,
            }
        )
        paths.append(path)
    if tuple(entry["factor_id"] for entry in entries) != registry.factor_ids:
        raise RuntimeError("Notebook inventory differs from expanded registry order")
    registry_source = Path(registry_path).expanduser().resolve()
    try:
        registry_display = registry_source.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        registry_display = str(registry_source)
    index = {
        "schema_version": "open5m-count-proxy-notebook-index-v1",
        "status": "complete",
        "registry": registry_display,
        "registry_hash": registry.registry_hash,
        "factor_count": len(entries),
        "formal_factor_count": len(registry.formal_factor_ids),
        "diagnostic_factor_count": len(registry.diagnostic_factor_ids),
        "layers": LAYER_DIRECTORIES,
        "notebooks": entries,
    }
    index_path = root / "NOTEBOOK_INDEX.json"
    with index_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(
            json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        )
    return index_path, tuple(paths)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--kernel-name", default="rq")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--factor-kind", choices=["cancel_phase"])
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    index, paths = generate_notebooks(
        registry_path=args.registry,
        output_root=args.output_root,
        kernel_name=args.kernel_name,
        refresh=args.refresh,
        factor_kind=args.factor_kind,
    )
    print(
        json.dumps(
            {"status": "complete", "notebook_count": len(paths), "index": str(index)},
            ensure_ascii=True,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
