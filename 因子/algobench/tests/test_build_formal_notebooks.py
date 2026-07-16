from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import yaml


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "build_formal_notebooks.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("build_formal_notebooks", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _registry(path: Path) -> Path:
    document = {
        "notebook_layout": {
            "root": "因子/algobench/research/新factors",
            "layers": {
                "layer1": "第一层*单订单生命周期",
                "ctrl": "对照_ctrl",
            },
        },
        "records": [
            {
                "record_id": "f01_count",
                "formal_column": "factor_one__score_v1__count",
                "short_alias": "f01_one_c",
                "plan_layer": "layer1",
                "formula_source": "PLAN §4 factor 1",
                "status": "preregistered",
            },
            {
                "record_id": "ctrl_count",
                "formal_column": "ctrl_one__score_v1__count",
                "short_alias": "c01_one_c",
                "plan_layer": "ctrl",
                "formula_source": "PLAN §5 control 1",
                "status": "retained",
            },
            {
                "record_id": "blocked",
                "formal_column": "blocked__score_v1__count",
                "short_alias": "blocked_c",
                "plan_layer": "layer1",
                "formula_source": "PLAN",
                "status": "blocked",
            },
            {
                "record_id": "rejected",
                "formal_column": "rejected__score_v1__count",
                "short_alias": "rejected_c",
                "plan_layer": "layer1",
                "formula_source": "PLAN",
                "status": "rejected",
            },
        ],
    }
    path.write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    return path


def test_generator_layers_active_records_and_keeps_four_code_cells(tmp_path):
    module = _load_module()
    registry = _registry(tmp_path / "registry.yaml")
    output_root = tmp_path / "新factors"

    result = module.generate_notebooks(
        registry_path=registry,
        repo_root=REPO_ROOT,
        output_root=output_root,
        execute=False,
    )

    assert result.generated == 2
    assert result.failed == ()
    layer = output_root / "第一层_单订单生命周期" / "f01_one_c.ipynb"
    control = output_root / "对照_ctrl" / "c01_one_c.ipynb"
    assert layer.exists() and control.exists()
    assert not (output_root / "第一层*单订单生命周期").exists()
    assert not (output_root / "第一层_单订单生命周期" / "blocked_c.ipynb").exists()
    notebook = json.loads(layer.read_text(encoding="utf-8"))
    assert len(notebook["cells"]) == 5
    assert [cell["cell_type"] for cell in notebook["cells"]].count("code") == 4
    evaluation = "".join(notebook["cells"][1]["source"])
    assert "fl.load_formal_panel()" in evaluation
    assert 'labels="formal9"' in evaluation
    assert "factor_one__score_v1__count" in evaluation


def test_only_layer_limits_generation(tmp_path):
    module = _load_module()
    registry = _registry(tmp_path / "registry.yaml")
    output_root = tmp_path / "新factors"

    result = module.generate_notebooks(
        registry_path=registry,
        repo_root=REPO_ROOT,
        output_root=output_root,
        only_layer="ctrl",
        execute=False,
    )

    assert result.generated == 1
    assert (output_root / "对照_ctrl" / "c01_one_c.ipynb").exists()
    assert not (output_root / "第一层_单订单生命周期").exists()


def test_f53_notebook_metadata_exposes_raw_idio_quadrants() -> None:
    module = _load_module()
    record = module.NotebookRecord(
        formal_column="idiosyncratic_active__score_v1__count",
        short_alias="f53_active_raw_c",
        plan_layer="layer6",
        formula_source="PLAN factor 53",
        base_factor_id="f53",
        decomposition="decomp_raw",
        decomposition_pair_id="f53_raw_idio_count_v1",
        paired_formal_column="idiosyncratic_active__idio__score_v1__count",
    )
    notebook = module.build_notebook(record)

    assert notebook.metadata["sirui"]["quadrant_interpretation"] == (
        "raw high/low × idiosyncratic high/low"
    )
    assert notebook.metadata["sirui"]["paired_formal_column"] == (
        "idiosyncratic_active__idio__score_v1__count"
    )
    assert "Raw × idiosyncratic 四象限" in notebook.cells[0].source
