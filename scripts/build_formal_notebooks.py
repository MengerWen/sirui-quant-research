#!/usr/bin/env python3
"""Generate or execute one formal9 notebook per active preregistered column."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import sys
import time
from typing import Mapping, Sequence

import nbformat as nbf
from nbclient import NotebookClient
import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_preregister_loader import (  # noqa: E402
    apply_study_exclusions,
    load_preregister_document,
)


ACTIVE_STATUSES = frozenset({"preregistered", "running", "retained"})
MAX_NOTEBOOK_RELATIVE_PATH_CHARS = 180
MAX_NOTEBOOK_ALIAS_CHARS = 64


@dataclass(frozen=True)
class NotebookRecord:
    formal_column: str
    short_alias: str
    plan_layer: str
    formula_source: str
    base_factor_id: str = ""
    decomposition: str = ""
    decomposition_pair_id: str = ""
    paired_formal_column: str = ""
    record_id: str = ""
    record_version: str = ""
    specification_id: str = ""
    base_logic: str = ""
    params_set_id: str = ""
    aggregation: str = ""
    train_period: str = ""
    validation_period: str = ""
    holdout_period: str = ""
    execution_identity: str = ""


@dataclass(frozen=True)
class NotebookBuildResult:
    generated: int
    executed: int
    paths: tuple[Path, ...]
    failed: tuple[tuple[str, str], ...]


def _normalise_layer_dir(value: object) -> str:
    """Map legacy display separators to a portable single directory name."""

    normalised = str(value).replace("*", "_")
    path = Path(normalised)
    if (
        not normalised
        or path.is_absolute()
        or len(path.parts) != 1
        or normalised in {".", ".."}
    ):
        raise ValueError(f"unsafe notebook layer directory: {value!r}")
    return normalised


def _repo_root() -> Path:
    configured = os.environ.get("SIRUI_REPO_ROOT")
    return (
        Path(configured).expanduser().resolve()
        if configured
        else Path(__file__).resolve().parents[1]
    )


def load_notebook_registry(
    registry_path: str | Path,
) -> tuple[dict[str, str], tuple[NotebookRecord, ...]]:
    document = load_preregister_document(registry_path)
    if document.get("study_exclusions"):
        document = apply_study_exclusions(document)
    if not isinstance(document, Mapping):
        raise ValueError("factor preregister must be a YAML mapping")
    layout = document.get("notebook_layout")
    records = document.get("records")
    if not isinstance(layout, Mapping) or not isinstance(layout.get("layers"), Mapping):
        raise ValueError("factor preregister notebook_layout.layers is required")
    if not isinstance(records, list):
        raise ValueError("factor preregister records must be a list")
    layers = {
        str(key): _normalise_layer_dir(value)
        for key, value in layout["layers"].items()
    }
    stage2_by_specification: dict[str, str] = {}
    processors = document.get("stage2_processor_registry", {})
    if not isinstance(processors, Mapping):
        raise ValueError("factor preregister stage2_processor_registry must be a mapping")
    for processor_id, declaration in processors.items():
        if not isinstance(declaration, Mapping):
            raise ValueError("stage-2 processor declaration must be a mapping")
        for specification_id in declaration.get("specification_ids", ()):
            key = str(specification_id)
            if key in stage2_by_specification:
                raise ValueError(f"duplicate stage-2 producer for {key}")
            stage2_by_specification[key] = str(processor_id)
    selected: list[NotebookRecord] = []
    aliases: set[str] = set()
    columns: set[str] = set()
    for value in records:
        if not isinstance(value, Mapping):
            raise ValueError("factor preregister record must be a mapping")
        status = str(value.get("status", ""))
        if status not in ACTIVE_STATUSES:
            continue
        record = NotebookRecord(
            formal_column=str(value.get("formal_column", "")),
            short_alias=str(value.get("short_alias", "")),
            plan_layer=str(value.get("plan_layer", "")),
            formula_source=str(value.get("formula_source", "")),
            base_factor_id=str(value.get("base_factor_id", "")),
            decomposition=str(value.get("decomposition", "")),
            decomposition_pair_id=str(value.get("decomposition_pair_id") or ""),
            paired_formal_column=str(value.get("paired_formal_column") or ""),
            record_id=str(value.get("record_id", "")),
            record_version=str(value.get("record_version", "")),
            specification_id=str(value.get("specification_id", "")),
            base_logic=str(value.get("base_logic", "")),
            params_set_id=str(value.get("params_set_id", "")),
            aggregation=str(value.get("aggregation", "")),
            train_period=_format_period(value.get("train_period")),
            validation_period=_format_period(value.get("validation_period")),
            holdout_period=_format_period(value.get("holdout_period")),
            execution_identity=(
                f"stage2_processor:{stage2_by_specification[str(value.get('specification_id', ''))]}"
                if str(value.get("specification_id", "")) in stage2_by_specification
                else "stock_day_scorer"
            ),
        )
        if not record.formal_column or not record.short_alias:
            raise ValueError("active notebook record needs formal_column and short_alias")
        if record.plan_layer not in layers:
            raise ValueError(f"unknown notebook plan_layer: {record.plan_layer!r}")
        if record.short_alias in aliases:
            raise ValueError(f"duplicate notebook short_alias: {record.short_alias}")
        if record.formal_column in columns:
            raise ValueError(f"duplicate notebook formal_column: {record.formal_column}")
        if len(record.short_alias) > MAX_NOTEBOOK_ALIAS_CHARS:
            raise ValueError(f"notebook alias is too long: {record.short_alias}")
        relative_path = Path(layers[record.plan_layer]) / f"{record.short_alias}.ipynb"
        if len(relative_path.as_posix()) > MAX_NOTEBOOK_RELATIVE_PATH_CHARS:
            raise ValueError(f"notebook relative path is too long: {relative_path}")
        aliases.add(record.short_alias)
        columns.add(record.formal_column)
        selected.append(record)
    return layers, tuple(selected)


def _format_period(value: object) -> str:
    if not isinstance(value, Mapping):
        return ""
    return f"{value.get('start', '')}..{value.get('end', '')}"


def build_notebook(
    record: NotebookRecord,
    *,
    kernel_name: str = "rq",
) -> nbf.NotebookNode:
    column = repr(record.formal_column)
    nb = nbf.v4.new_notebook()
    nb.metadata["kernelspec"] = {
        "name": kernel_name,
        "display_name": f"Python ({kernel_name})",
        "language": "python",
    }
    nb.metadata["sirui"] = {
        "formal_column": record.formal_column,
        "short_alias": record.short_alias,
        "plan_layer": record.plan_layer,
        "labels": "formal9",
        "base_factor_id": record.base_factor_id,
        "decomposition": record.decomposition,
        "decomposition_pair_id": record.decomposition_pair_id,
        "paired_formal_column": record.paired_formal_column,
        "record_id": record.record_id,
        "record_version": record.record_version,
        "specification_id": record.specification_id,
        "base_logic": record.base_logic,
        "params_set_id": record.params_set_id,
        "aggregation": record.aggregation,
        "train_period": record.train_period,
        "validation_period": record.validation_period,
        "holdout_period": record.holdout_period,
        "execution_identity": record.execution_identity,
    }
    quadrant = ""
    if record.base_factor_id == "f53":
        nb.metadata["sirui"]["quadrant_interpretation"] = (
            "raw high/low × idiosyncratic high/low"
        )
        quadrant = (
            "\n\n## Raw × idiosyncratic 四象限\n\n"
            "- raw 高 / idio 低：主动行为强，但主要随共同市场共振；\n"
            "- raw 高 / idio 高：主动行为强，且显著超出同组同时点共同基准；\n"
            "- raw 低 / idio 低：主动行为弱且无显著特异成分；\n"
            "- raw 低 / idio 高：仅在严格低基准情形解释，并先检查横截面覆盖。"
        )
    nb.cells = [
        nbf.v4.new_markdown_cell(
            f"# `{record.short_alias}`\n\n"
            f"正式列：`{record.formal_column}`  \n"
            f"基础逻辑：`{record.base_logic}`  \n"
            f"层级：`{record.plan_layer}`  \n"
            f"记录：`{record.record_id}` / `{record.record_version}`  \n"
            f"规格：`{record.specification_id}`  \n"
            f"参数集：`{record.params_set_id}`  \n"
            f"聚合：`{record.aggregation}`  \n"
            f"分解：`{record.decomposition}`  \n"
            f"区间：train `{record.train_period}`；validation `{record.validation_period}`；"
            f"holdout `{record.holdout_period}`  \n"
            f"执行身份：`{record.execution_identity}`  \n"
            f"预注册来源：{record.formula_source}\n\n"
            "评价固定使用九个正式标签（含 VWAP）；重跑会读取最新正式日 shard。"
            f"{quadrant}"
        ),
        nbf.v4.new_code_cell(
            "import sys\n"
            "from pathlib import Path\n"
            "for _p in [Path.cwd(), *Path.cwd().parents]:\n"
            "    if (_p / 'factor_lab.py').exists():\n"
            "        sys.path.insert(0, str(_p)); break\n"
            "    if (_p / 'research' / 'factor_lab.py').exists():\n"
            "        sys.path.insert(0, str(_p / 'research')); break\n"
            "import factor_lab as fl\n\n"
            f"panel = fl.load_formal_panel(columns=['code', 'date', {column}])\n"
            f"if {column} not in panel.columns:\n"
            f"    raise RuntimeError('formal column is not produced yet: ' + {column})\n"
            "fac = panel[['code', 'date']].copy()\n"
            f"fac['value'] = panel[{column}]\n"
            "if fac['value'].notna().sum() == 0:\n"
            "    raise RuntimeError('formal column has no valid values; stage-2/parameter prerequisite is not complete')\n"
            f"res = fl.evaluate(fac, name={column}, labels=\"formal9\")\n"
            "res['summary'].round(4)"
        ),
        nbf.v4.new_code_cell(
            "res['weekly'].pivot(index='iso_week', columns='label', "
            "values='mean_ic').round(4)"
        ),
        nbf.v4.new_code_cell(
            "res['groups'].filter(regex="
            "'avg_size|factor_mean|ret_d[234]_(open|close|vwap).*_bps').round(2)"
        ),
        nbf.v4.new_code_cell(
            "from IPython.display import display\n"
            "display(res['diagnostics'].round(4))\n"
            "display(res['availability'].round(4))\n"
            "res['bins'].round(2).head(10)"
        ),
    ]
    return nb


def generate_notebooks(
    *,
    registry_path: str | Path,
    repo_root: str | Path,
    output_root: str | Path | None = None,
    only_layer: str | None = None,
    execute: bool = False,
    kernel_name: str = "rq",
    timeout: int = 1800,
) -> NotebookBuildResult:
    repo = Path(repo_root).resolve()
    registry = Path(registry_path).resolve()
    document = load_preregister_document(registry)
    if document.get("study_exclusions"):
        document = apply_study_exclusions(document)
    if not isinstance(document, Mapping):
        raise ValueError("factor preregister must be a YAML mapping")
    layout = document.get("notebook_layout")
    if not isinstance(layout, Mapping) or not str(layout.get("root", "")):
        raise ValueError("factor preregister notebook_layout.root is required")
    layers, records = load_notebook_registry(registry)
    if only_layer is not None and only_layer not in layers:
        raise ValueError(f"--only-layer must be one of {sorted(layers)}")
    root = (
        Path(output_root).resolve()
        if output_root is not None
        else (repo / str(layout["root"])).resolve()
    )
    selected = [
        record
        for record in records
        if only_layer is None or record.plan_layer == only_layer
    ]
    paths: list[Path] = []
    failures: list[tuple[str, str]] = []
    executed = 0
    research_root = repo / "因子" / "algobench" / "research"
    for record in selected:
        path = root / layers[record.plan_layer] / f"{record.short_alias}.ipynb"
        path.parent.mkdir(parents=True, exist_ok=True)
        notebook = build_notebook(record, kernel_name=kernel_name)
        started = time.perf_counter()
        if execute:
            try:
                NotebookClient(
                    notebook,
                    kernel_name=kernel_name,
                    timeout=int(timeout),
                    resources={"metadata": {"path": str(research_root)}},
                ).execute()
                executed += 1
            except Exception as exc:  # keep independent notebooks isolated
                failures.append((record.short_alias, f"{type(exc).__name__}: {exc}"))
        temporary = path.with_name(f"{path.name}.tmp")
        nbf.write(notebook, temporary)
        os.replace(temporary, path)
        paths.append(path)
        status = "failed" if failures and failures[-1][0] == record.short_alias else "ok"
        print(
            f"[{len(paths)}/{len(selected)}] {record.short_alias}: {status} "
            f"({time.perf_counter() - started:.2f}s)",
            flush=True,
        )
    return NotebookBuildResult(
        generated=len(paths),
        executed=executed,
        paths=tuple(paths),
        failed=tuple(failures),
    )


def build_parser() -> argparse.ArgumentParser:
    repo = _repo_root()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--registry",
        type=Path,
        default=repo / "PLAN" / "factor_preregister.yaml",
    )
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--only-layer")
    parser.add_argument("--kernel", default=os.environ.get("SIRUI_NOTEBOOK_KERNEL", "rq"))
    parser.add_argument("--timeout", type=int, default=1800)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = _repo_root()
    result = generate_notebooks(
        registry_path=args.registry,
        repo_root=repo,
        only_layer=args.only_layer,
        execute=args.execute,
        kernel_name=args.kernel,
        timeout=args.timeout,
    )
    print(
        f"formal-notebooks generated={result.generated} "
        f"executed={result.executed} failed={len(result.failed)}"
    )
    for alias, error in result.failed:
        print(f"FAILED {alias}: {error}", file=sys.stderr)
    return int(bool(result.failed))


if __name__ == "__main__":
    raise SystemExit(main())
