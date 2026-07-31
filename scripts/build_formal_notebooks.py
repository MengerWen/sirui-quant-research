#!/usr/bin/env python3
"""Generate or atomically publish one dual-binding Notebook per active record."""

from __future__ import annotations

import argparse
import errno
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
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
    select_study_registry,
)
from algobench.formal_naming import render_formal_column_for_window  # noqa: E402
from algobench.formal_evaluation_specs import (  # noqa: E402
    FormalLabelSpec,
    load_formal_evaluation_specs,
)
from algobench.paths import DEFAULT_FORMAL_EVALUATION_CONFIG  # noqa: E402


ACTIVE_STATUSES = frozenset({"preregistered", "running", "retained"})
MAX_NOTEBOOK_RELATIVE_PATH_CHARS = 180
MAX_NOTEBOOK_ALIAS_CHARS = 64
NOTEBOOK_EXECUTION_MANIFEST = "NOTEBOOK_EXECUTION_MANIFEST.json"
FROZEN_BINDINGS = (
    {
        "evaluation_id": "interday_open1h_formal9_v1",
        "label_family_id": "formal9_d1_1030_v1",
        "window_id": "open1h_v1",
        "window_token": "win_0930_1030",
        "section": "interday",
    },
    {
        "evaluation_id": "intraday_open3m_vwap0944_0945_v1",
        "label_family_id": "intraday_vwap_0944_0945_from_0933_v1",
        "window_id": "open3m_v1",
        "window_token": "win_0930_0933",
        "section": "intraday",
    },
)


def evaluation_bindings(
    evaluation_config: str | Path = DEFAULT_FORMAL_EVALUATION_CONFIG,
) -> tuple[dict[str, str], ...]:
    """Build Notebook bindings directly from the selected evaluation config."""

    specs = load_formal_evaluation_specs(evaluation_config)
    bindings: list[dict[str, str]] = []
    sections: set[str] = set()
    for binding in specs.evaluations:
        label = specs.label_families[binding.label_family_id]
        window = specs.factor_windows[binding.factor_window_id]
        section = "interday" if isinstance(label, FormalLabelSpec) else "intraday"
        if section in sections:
            section = binding.evaluation_id
        sections.add(section)
        bindings.append(
            {
                "evaluation_id": binding.evaluation_id,
                "label_family_id": binding.label_family_id,
                "window_id": binding.factor_window_id,
                "window_token": window.output_token,
                "section": section,
            }
        )
    return tuple(bindings)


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
    expected: int
    generated: int
    executed: int
    paths: tuple[Path, ...]
    failed: tuple[tuple[str, str], ...]
    excluded_record_ids: tuple[str, ...] = ()
    manifest_path: Path | None = None
    local_cache_root: Path | None = None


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
    binding_specs: Sequence[Mapping[str, str]] | None = None,
) -> nbf.NotebookNode:
    selected_bindings = tuple(binding_specs or FROZEN_BINDINGS)
    if not selected_bindings:
        raise ValueError("Notebook requires at least one evaluation binding")
    bindings = [
        {
            **binding,
            "formal_column": render_formal_column_for_window(
                record.formal_column,
                str(binding["window_token"]),
            ),
        }
        for binding in selected_bindings
    ]
    sections = tuple(str(binding["section"]) for binding in bindings)
    displayed_formal_column = (
        str(bindings[0]["formal_column"])
        if len(bindings) == 1
        else record.formal_column
    )
    nb = nbf.v4.new_notebook()
    nb.metadata["kernelspec"] = {
        "name": kernel_name,
        "display_name": f"Python ({kernel_name})",
        "language": "python",
    }
    nb.metadata["sirui"] = {
        "formal_column": displayed_formal_column,
        "short_alias": record.short_alias,
        "plan_layer": record.plan_layer,
        "labels": [binding["label_family_id"] for binding in bindings],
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
        "evaluations": bindings,
        "template_state": "unexecuted",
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
    scope_description = (
        "本页固定展示纯日内 open3m/VWAP 正式评价链。"
        if sections == ("intraday",)
        else "本页固定展示同一因子身份的隔日 open1h/formal9 与日内 "
        "open3m/VWAP 两条评价链。"
    )
    nb.cells = [
        nbf.v4.new_markdown_cell(
            f"# `{record.short_alias}`\n\n"
            f"正式列：`{displayed_formal_column}`  \n"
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
            f"{scope_description}统计仅作客观呈现，不自动修改 registry status。"
            f"{quadrant}"
        ),
        nbf.v4.new_code_cell(
            "import json\n"
            "import os\n"
            "import sys\n"
            "from pathlib import Path\n"
            "import pandas as pd\n"
            "from IPython.display import display\n\n"
            "for _p in [Path.cwd(), *Path.cwd().parents]:\n"
            "    if (_p / 'factor_lab.py').exists():\n"
            "        sys.path.insert(0, str(_p)); break\n"
            "    if (_p / 'research' / 'factor_lab.py').exists():\n"
            "        sys.path.insert(0, str(_p / 'research')); break\n"
            "import factor_lab as fl\n\n"
            "_root_value = os.environ.get('SIRUI_FORMAL_OUTPUT_ROOT')\n"
            "_revision = os.environ.get('SIRUI_EXPECTED_REVISION')\n"
            "_hash_value = os.environ.get('SIRUI_EVALUATION_MANIFEST_HASHES')\n"
            "if not _root_value or not _revision or not _hash_value:\n"
            "    raise RuntimeError('formal output root, revision, and evaluation manifest hashes are required')\n"
            "_output_root = Path(_root_value).expanduser()\n"
            "if not _output_root.is_absolute():\n"
            "    raise RuntimeError('SIRUI_FORMAL_OUTPUT_ROOT must be absolute')\n"
            "_manifest_hashes = json.loads(_hash_value)\n"
            f"_bindings = {bindings!r}\n"
            "if set(_manifest_hashes) != {item['evaluation_id'] for item in _bindings}:\n"
            "    raise RuntimeError('evaluation manifest hash inventory mismatch')\n"
            "bundles = {}\n"
            "for _binding in _bindings:\n"
            "    _bundle = fl.load_formal_result_bundle(\n"
            "        output_root=_output_root,\n"
            "        evaluation_id=_binding['evaluation_id'],\n"
            f"        record_id={record.record_id!r},\n"
            "        manifest_sha256=_manifest_hashes[_binding['evaluation_id']],\n"
            "    )\n"
            "    fl.validate_formal_result_bundle(\n"
            "        _bundle, expected_revision=_revision,\n"
            "        expected_window_id=_binding['window_id'],\n"
            "        expected_label_family_id=_binding['label_family_id'],\n"
            "        expected_formal_column=_binding['formal_column'],\n"
            "    )\n"
            "    bundles[_binding['section']] = _bundle\n"
            "run_identity = pd.DataFrame([\n"
            "    fl.formal_result_bundle_identity(bundle)\n"
            "    for bundle in bundles.values()\n"
            "])\n"
            "display(run_identity)"
        ),
        nbf.v4.new_code_cell(
            f"for _section in {sections!r}:\n"
            "    _bundle = bundles[_section]\n"
            "    print(f'## {_section}: summary')\n"
            "    display(_bundle.tables['summary'].round(6))\n"
            "    print(f'## {_section}: stock-day / label availability')\n"
            "    display(_bundle.tables['availability'].round(6))\n"
            "    print(f'## {_section}: zero / unique / tie diagnostics')\n"
            "    display(_bundle.tables['diagnostics'].round(6))"
        ),
        nbf.v4.new_code_cell(
            f"for _section in {sections!r}:\n"
            "    _bundle = bundles[_section]\n"
            "    print(f'## {_section}: weekly RankIC stability')\n"
            "    display(_bundle.tables['weekly'].round(6))\n"
            "    print(f'## {_section}: 40 groups')\n"
            "    display(_bundle.tables['groups'].round(6))\n"
            "    print(f'## {_section}: 100-bin head / tail')\n"
            "    display(pd.concat([\n"
            "        _bundle.tables['bins'].head(10),\n"
            "        _bundle.tables['bins'].tail(10),\n"
            "    ]).round(6))"
        ),
        nbf.v4.new_code_cell(
            "figures = {}\n"
            f"for _section in {sections!r}:\n"
            "    figures[_section] = fl.plot_formal_result_bundle(\n"
            "        bundles[_section], title_prefix=_section\n"
            "    )\n"
            "figures"
        ),
        nbf.v4.new_markdown_cell(
            "## 人工判断（留空）\n\n"
            "本区仅供研究者在查看完整客观证据后填写；程序不会依据 IC、t 值、"
            "coverage 或分组收益自动写入有效/无效结论。"
        ),
    ]
    return nb


def generate_notebooks(
    *,
    registry_path: str | Path,
    repo_root: str | Path,
    output_root: str | Path | None = None,
    staging_root: str | Path | None = None,
    cache_root: str | Path | None = None,
    only_layer: str | None = None,
    execute: bool = False,
    kernel_name: str = "rq",
    timeout: int = 1800,
    startup_timeout: int = 300,
    evaluation_config: str | Path = DEFAULT_FORMAL_EVALUATION_CONFIG,
) -> NotebookBuildResult:
    repo = Path(repo_root).resolve()
    registry = Path(registry_path).resolve()
    source_document = load_preregister_document(registry)
    excluded_record_ids: tuple[str, ...] = ()
    if source_document.get("study_exclusions"):
        selection = select_study_registry(source_document)
        excluded_record_ids = selection.excluded_record_ids
        document = apply_study_exclusions(source_document)
    else:
        document = source_document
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
    binding_specs = evaluation_bindings(evaluation_config)
    if execute and only_layer is not None:
        raise ValueError("formal Notebook execution cannot publish a partial layer")
    execution_context = (
        _load_execution_context(binding_specs) if execute else None
    )
    if execute:
        if staging_root is None:
            raise ValueError("executed Notebooks require a caller-specified staging root")
        staging = Path(staging_root).expanduser().resolve()
        cache = (
            Path(cache_root).expanduser().resolve()
            if cache_root is not None
            else staging.with_name(f"{staging.name}-cache")
        )
        if len({staging, cache, root}) != 3:
            raise ValueError(
                "Notebook staging, cache, and target roots must differ"
            )
        repository_templates = (
            repo / "因子" / "algobench" / "research" / "新factors"
        ).resolve()
        if any(
            candidate == repository_templates
            or repository_templates in candidate.parents
            for candidate in (staging, cache, root)
        ):
            raise ValueError("Notebook publication cannot use repository templates")
        for label, path in (("staging", staging), ("cache", cache)):
            if path.exists() and any(path.iterdir()):
                raise ValueError(f"Notebook {label} root must be new or empty")
            path.mkdir(parents=True, exist_ok=True)
            fstype = _filesystem_type(path)
            if _is_object_store_fuse(fstype):
                raise ValueError(
                    f"Notebook {label} root must be on a local filesystem: "
                    f"{fstype}"
                )
        if root.exists() and any(root.iterdir()):
            raise ValueError("Notebook target root must be new or empty")
        root.mkdir(parents=True, exist_ok=True)
        owner = (
            f"{execution_context['formal_study_result']['sha256']}:"
            f"{execution_context['revision']}"
        )
        for path in (staging, cache):
            marker = path / ".notebook-publication-owned"
            marker.write_text(owner + "\n", encoding="utf-8")
        write_root = staging
    else:
        write_root = root
    paths: list[Path] = []
    failures: list[tuple[str, str]] = []
    executed = 0
    template_seconds = 0.0
    execution_seconds = 0.0
    local_write_seconds = 0.0
    generated_bytes = 0
    build_started_at = datetime.now(timezone.utc)
    research_root = repo / "因子" / "algobench" / "research"
    for record in selected:
        relative = Path(layers[record.plan_layer]) / f"{record.short_alias}.ipynb"
        path = write_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        template_started = time.perf_counter()
        notebook = build_notebook(
            record,
            kernel_name=kernel_name,
            binding_specs=binding_specs,
        )
        template_seconds += time.perf_counter() - template_started
        if execution_context is not None:
            notebook.metadata["sirui"]["template_state"] = "executing"
            notebook.metadata["sirui"]["business_revision"] = execution_context[
                "revision"
            ]
            notebook.metadata["sirui"]["formal_output_root"] = execution_context[
                "output_root"
            ]
            notebook.metadata["sirui"]["evaluation_manifest_hashes"] = (
                execution_context["evaluation_manifest_hashes"]
            )
        started = time.perf_counter()
        if execute:
            execution_started = time.perf_counter()
            try:
                NotebookClient(
                    notebook,
                    kernel_name=kernel_name,
                    timeout=int(timeout),
                    startup_timeout=int(startup_timeout),
                    resources={"metadata": {"path": str(research_root)}},
                ).execute()
                _validate_executed_notebook(notebook)
                notebook.metadata["sirui"]["template_state"] = "executed"
                executed += 1
            except Exception as exc:  # keep independent notebooks isolated
                failures.append((record.short_alias, f"{type(exc).__name__}: {exc}"))
            execution_seconds += time.perf_counter() - execution_started
        local_write_started = time.perf_counter()
        temporary = path.with_name(f"{path.name}.tmp")
        nbf.write(notebook, temporary)
        os.replace(temporary, path)
        generated_bytes += path.stat().st_size
        local_write_seconds += time.perf_counter() - local_write_started
        paths.append(path)
        status = "failed" if failures and failures[-1][0] == record.short_alias else "ok"
        print(
            f"[{len(paths)}/{len(selected)}] {record.short_alias}: {status} "
            f"({time.perf_counter() - started:.2f}s)",
            flush=True,
        )
    manifest_path: Path | None = None
    if execute and failures:
        return NotebookBuildResult(
            expected=len(selected),
            generated=len(paths),
            executed=executed,
            paths=tuple(paths),
            failed=tuple(failures),
            excluded_record_ids=excluded_record_ids,
            local_cache_root=cache,
        )
    if execute:
        assert execution_context is not None
        if not len(selected) == len(paths) == executed:
            raise RuntimeError("Notebook execution counts do not reconcile")
        cache_started_at = datetime.now(timezone.utc)
        cache_started = time.perf_counter()
        cached: list[Path] = []
        notebook_entries: list[dict[str, object]] = []
        for record, staged_path in zip(selected, paths):
            relative = staged_path.relative_to(write_root)
            cached_path = cache / relative
            cached_path.parent.mkdir(parents=True, exist_ok=True)
            _move_no_clobber(staged_path, cached_path)
            notebook = json.loads(cached_path.read_text(encoding="utf-8"))
            metadata = notebook.get("metadata", {}).get("sirui", {})
            if (
                metadata.get("record_id") != record.record_id
                or metadata.get("template_state") != "executed"
                or [
                    value.get("evaluation_id")
                    for value in metadata.get("evaluations", [])
                ]
                != [value["evaluation_id"] for value in binding_specs]
            ):
                raise RuntimeError(
                    f"local Notebook verification failed: {record.record_id}"
                )
            digest = _sha256_file(cached_path)
            cached.append(cached_path)
            notebook_entries.append(
                {
                    "record_id": record.record_id,
                    "formal_column": (
                        render_formal_column_for_window(
                            record.formal_column,
                            str(binding_specs[0]["window_token"]),
                        )
                        if len(binding_specs) == 1
                        else record.formal_column
                    ),
                    "relative_path": relative.as_posix(),
                    "sha256": digest,
                    "bytes": cached_path.stat().st_size,
                }
            )
        local_manifest_seconds = time.perf_counter() - cache_started
        local_manifest_ended_at = datetime.now(timezone.utc)
        publication_started_at = datetime.now(timezone.utc)
        publication_started = time.perf_counter()
        published: list[Path] = []
        for cached_path in cached:
            relative = cached_path.relative_to(cache)
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            _copy_no_clobber(cached_path, target)
            published.append(target)
        publication_seconds = time.perf_counter() - publication_started
        publication_ended_at = datetime.now(timezone.utc)
        paths = published
        source_fstype = _filesystem_type(cache)
        target_fstype = _filesystem_type(root)
        manifest_payload = {
            "schema_version": "formal-notebook-execution-v1",
            "status": "complete",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "revision": execution_context["revision"],
            "revision_provenance": execution_context["revision_provenance"],
            "output_root": execution_context["output_root"],
            "notebook_target_root": str(root),
            "notebook_local_cache_root": str(cache),
            "expected": len(selected),
            "generated": len(paths),
            "executed": executed,
            "failed": 0,
            "excluded": len(excluded_record_ids),
            "excluded_record_ids": list(excluded_record_ids),
            "evaluation_manifest_hashes": execution_context[
                "evaluation_manifest_hashes"
            ],
            "evaluation_ids": [
                binding["evaluation_id"] for binding in binding_specs
            ],
            "formal_study_result": execution_context["formal_study_result"],
            "kernel_identity": {
                "requested_name": kernel_name,
                "python_version": platform.python_version(),
                "generator_executable": sys.executable,
            },
            "publication": {
                "source_fstype": source_fstype,
                "target_fstype": target_fstype,
                "cross_filesystem": os.stat(cache).st_dev != os.stat(root).st_dev,
                "strategy": "no_clobber_sequential_single_write",
                "file_count": len(published),
                "total_bytes": sum(
                    int(value["bytes"]) for value in notebook_entries
                ),
                "wall_seconds": publication_seconds,
                "started_at": publication_started_at.isoformat(),
                "ended_at": publication_ended_at.isoformat(),
                "errors": 0,
                "retries": 0,
                "manifest_committed_last": True,
            },
            "performance": {
                "template_generation": {
                    "started_at": build_started_at.isoformat(),
                    "ended_at": publication_started_at.isoformat(),
                    "wall_seconds": template_seconds,
                    "file_count": len(selected),
                    "total_bytes": generated_bytes,
                    "source_fstype": _filesystem_type(staging),
                    "target_fstype": _filesystem_type(staging),
                    "errors": 0,
                    "retries": 0,
                },
                "kernel_execution": {
                    "started_at": build_started_at.isoformat(),
                    "ended_at": cache_started_at.isoformat(),
                    "wall_seconds": execution_seconds,
                    "file_count": executed,
                    "total_bytes": generated_bytes,
                    "source_fstype": _filesystem_type(staging),
                    "target_fstype": _filesystem_type(staging),
                    "errors": 0,
                    "retries": 0,
                },
                "local_manifest_hash": {
                    "started_at": cache_started_at.isoformat(),
                    "ended_at": local_manifest_ended_at.isoformat(),
                    "wall_seconds": local_manifest_seconds + local_write_seconds,
                    "file_count": len(cached),
                    "total_bytes": sum(
                        int(value["bytes"]) for value in notebook_entries
                    ),
                    "source_fstype": source_fstype,
                    "target_fstype": source_fstype,
                    "errors": 0,
                    "retries": 0,
                },
                "notebook_publication": {
                    "started_at": publication_started_at.isoformat(),
                    "ended_at": publication_ended_at.isoformat(),
                    "wall_seconds": publication_seconds,
                    "file_count": len(published),
                    "total_bytes": sum(
                        int(value["bytes"]) for value in notebook_entries
                    ),
                    "source_fstype": source_fstype,
                    "target_fstype": target_fstype,
                    "errors": 0,
                    "retries": 0,
                },
            },
            "notebooks": notebook_entries,
        }
        local_manifest = cache / NOTEBOOK_EXECUTION_MANIFEST
        _atomic_write_json(manifest_payload, local_manifest)
        manifest_path = root / NOTEBOOK_EXECUTION_MANIFEST
        _copy_no_clobber(local_manifest, manifest_path)
    return NotebookBuildResult(
        expected=len(selected),
        generated=len(paths),
        executed=executed,
        paths=tuple(paths),
        failed=tuple(failures),
        excluded_record_ids=excluded_record_ids,
        manifest_path=manifest_path,
        local_cache_root=(cache if execute else None),
    )


def _load_execution_context(
    binding_specs: Sequence[Mapping[str, str]],
) -> dict[str, object]:
    output_value = os.environ.get("SIRUI_FORMAL_OUTPUT_ROOT")
    revision = os.environ.get("SIRUI_EXPECTED_REVISION")
    hashes_value = os.environ.get("SIRUI_EVALUATION_MANIFEST_HASHES")
    study_result_value = os.environ.get("SIRUI_FORMAL_STUDY_RESULT_PATH")
    if not output_value or not revision or not hashes_value or not study_result_value:
        raise ValueError(
            "Notebook execution requires formal output root, revision, evaluation "
            "manifest hashes, and formal study result path"
        )
    output_root = Path(output_value).expanduser()
    if not output_root.is_absolute():
        raise ValueError("SIRUI_FORMAL_OUTPUT_ROOT must be absolute")
    output_root = output_root.resolve()
    parsed_hashes = json.loads(hashes_value)
    if not isinstance(parsed_hashes, Mapping):
        raise ValueError("SIRUI_EVALUATION_MANIFEST_HASHES must be a JSON mapping")
    expected_ids = {str(binding["evaluation_id"]) for binding in binding_specs}
    if set(parsed_hashes) != expected_ids:
        raise ValueError("evaluation manifest hash inventory mismatch")
    hashes: dict[str, str] = {}
    for evaluation_id in sorted(expected_ids):
        expected_hash = str(parsed_hashes[evaluation_id])
        if len(expected_hash) != 64 or any(
            character not in "0123456789abcdef" for character in expected_hash
        ):
            raise ValueError(f"invalid evaluation manifest hash: {evaluation_id}")
        path = output_root / "evaluations" / f"evaluation={evaluation_id}" / "manifest.json"
        actual_hash = _sha256_file(path)
        if actual_hash != expected_hash:
            raise ValueError(f"evaluation manifest hash mismatch: {evaluation_id}")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("evaluation_id") != evaluation_id:
            raise ValueError(f"evaluation manifest identity mismatch: {evaluation_id}")
        if payload.get("business_revision") != revision:
            raise ValueError(f"evaluation manifest revision mismatch: {evaluation_id}")
        if Path(str(payload.get("output_root", ""))).resolve() != output_root:
            raise ValueError(f"evaluation manifest output root mismatch: {evaluation_id}")
        binding = next(
            item for item in binding_specs if item["evaluation_id"] == evaluation_id
        )
        if payload.get("factor_window_id") != binding["window_id"]:
            raise ValueError(f"evaluation manifest window mismatch: {evaluation_id}")
        if payload.get("label_family_id") != binding["label_family_id"]:
            raise ValueError(f"evaluation manifest label mismatch: {evaluation_id}")
        hashes[evaluation_id] = actual_hash
    study_result = Path(study_result_value).expanduser()
    if not study_result.is_absolute():
        raise ValueError("SIRUI_FORMAL_STUDY_RESULT_PATH must be absolute")
    study_result = study_result.resolve()
    if output_root not in study_result.parents:
        raise ValueError("formal study result must be under formal output root")
    study_payload = json.loads(study_result.read_text(encoding="utf-8"))
    if study_payload.get("revision") != revision:
        raise ValueError("formal study result revision mismatch")
    provenance = study_payload.get("revision_provenance")
    if provenance is None:
        provenance = {
            "schema_version": "legacy-test-context",
            "business_revision": revision,
        }
    elif (
        not isinstance(provenance, Mapping)
        or provenance.get("business_revision") != revision
    ):
        raise ValueError("formal study result revision provenance mismatch")
    return {
        "output_root": str(output_root),
        "revision": revision,
        "evaluation_manifest_hashes": hashes,
        "formal_study_result": {
            "path": str(study_result),
            "sha256": _sha256_file(study_result),
        },
        "revision_provenance": dict(provenance),
    }


def _validate_executed_notebook(notebook: nbf.NotebookNode) -> None:
    code_cells = [cell for cell in notebook.cells if cell.cell_type == "code"]
    if not code_cells or any(cell.execution_count is None for cell in code_cells):
        raise RuntimeError("executed Notebook contains an unexecuted code cell")
    errors = [
        output
        for cell in code_cells
        for output in cell.outputs
        if output.get("output_type") == "error"
    ]
    if errors:
        raise RuntimeError("executed Notebook contains an error output")


def _sha256_file(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _filesystem_type(path: str | Path) -> str:
    resolved = Path(path).expanduser().resolve()
    if os.name == "nt":
        return "windows"
    best_mount = Path("/")
    best_type = "unknown"
    try:
        for line in Path("/proc/self/mountinfo").read_text(
            encoding="utf-8"
        ).splitlines():
            before, after = line.split(" - ", 1)
            fields = before.split()
            mount_point = Path(
                fields[4].replace("\\040", " ").replace("\\011", "\t")
            )
            candidate = mount_point.resolve()
            if (
                (resolved == candidate or candidate in resolved.parents)
                and len(candidate.parts) >= len(best_mount.parts)
            ):
                best_mount = candidate
                best_type = after.split()[0]
    except (OSError, ValueError):
        return "unknown"
    return best_type


def _is_object_store_fuse(fstype: str) -> bool:
    value = fstype.lower()
    return value == "s3fs" or value.startswith("fuse")


def _copy_no_clobber(source: Path, target: Path) -> None:
    if target.exists():
        raise FileExistsError(target)
    expected_size = source.stat().st_size
    created = False
    try:
        with source.open("rb") as input_stream, target.open("xb") as output_stream:
            created = True
            shutil.copyfileobj(input_stream, output_stream, length=1024 * 1024)
            output_stream.flush()
            os.fsync(output_stream.fileno())
    except BaseException:
        if created and target.exists():
            target.unlink()
        raise
    if target.stat().st_size != expected_size:
        target.unlink(missing_ok=True)
        raise OSError(f"published byte count mismatch: {target}")


def _move_no_clobber(source: Path, target: Path) -> None:
    if target.exists():
        raise FileExistsError(target)
    try:
        os.replace(source, target)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        _copy_no_clobber(source, target)
        source.unlink()


def _atomic_write_json(payload: Mapping[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def build_parser() -> argparse.ArgumentParser:
    repo = _repo_root()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--registry",
        type=Path,
        default=repo / "PLAN" / "factor_preregister.yaml",
    )
    parser.add_argument(
        "--evaluation-config",
        type=Path,
        default=DEFAULT_FORMAL_EVALUATION_CONFIG,
    )
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--only-layer")
    parser.add_argument(
        "--output-root",
        type=Path,
        default=(
            Path(os.environ["SIRUI_NOTEBOOK_TARGET_ROOT"])
            if os.environ.get("SIRUI_NOTEBOOK_TARGET_ROOT")
            else None
        ),
    )
    parser.add_argument(
        "--staging-root",
        type=Path,
        default=(
            Path(os.environ["SIRUI_NOTEBOOK_STAGING_ROOT"])
            if os.environ.get("SIRUI_NOTEBOOK_STAGING_ROOT")
            else None
        ),
    )
    parser.add_argument(
        "--cache-root",
        type=Path,
        default=(
            Path(os.environ["SIRUI_NOTEBOOK_LOCAL_CACHE_ROOT"])
            if os.environ.get("SIRUI_NOTEBOOK_LOCAL_CACHE_ROOT")
            else None
        ),
    )
    parser.add_argument("--kernel", default=os.environ.get("SIRUI_NOTEBOOK_KERNEL", "rq"))
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--startup-timeout", type=int, default=300)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = _repo_root()
    result = generate_notebooks(
        registry_path=args.registry,
        repo_root=repo,
        output_root=args.output_root,
        staging_root=args.staging_root,
        cache_root=args.cache_root,
        only_layer=args.only_layer,
        execute=args.execute,
        kernel_name=args.kernel,
        timeout=args.timeout,
        startup_timeout=args.startup_timeout,
        evaluation_config=args.evaluation_config,
    )
    print(
        f"formal-notebooks expected={result.expected} generated={result.generated} "
        f"executed={result.executed} failed={len(result.failed)}"
    )
    if result.manifest_path is not None:
        print(result.manifest_path)
    for alias, error in result.failed:
        print(f"FAILED {alias}: {error}", file=sys.stderr)
    return int(bool(result.failed))


if __name__ == "__main__":
    raise SystemExit(main())
