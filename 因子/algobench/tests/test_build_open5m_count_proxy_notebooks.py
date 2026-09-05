from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import nbformat


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts/build_open5m_count_proxy_notebooks.py"
REGISTRY = REPO_ROOT / "PLAN/factor_preregister_intraday_open5m_cancel_phase_v1.yaml"


def _load():
    spec = importlib.util.spec_from_file_location("open5m_count_proxy_notebooks", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_phase_only_notebook_selection(tmp_path):
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    module = _load()
    index_path, paths = module.generate_notebooks(
        registry_path=REPO_ROOT / "PLAN/factor_preregister_intraday_open5m_cancel_phase_only_v1.yaml",
        output_root=tmp_path / "phase", factor_kind="cancel_phase",
    )
    assert len(paths) == 24
    assert json.loads(index_path.read_text())["factor_count"] == 24
    for path in paths:
        nbformat.validate(nbformat.read(path, as_version=4))


def test_generates_exact_expanded_registry_inventory(tmp_path: Path) -> None:
    module = _load()
    index_path, paths = module.generate_notebooks(
        registry_path=REGISTRY,
        output_root=tmp_path / "notebooks",
    )
    index = json.loads(index_path.read_text(encoding="utf-8"))
    registry = module.load_count_proxy_registry(REGISTRY)
    assert len(paths) == index["factor_count"] == 520
    assert index["formal_factor_count"] == 515
    assert index["diagnostic_factor_count"] == 5
    assert index["registry_hash"] == registry.registry_hash
    assert tuple(row["factor_id"] for row in index["notebooks"]) == registry.factor_ids
    assert len({row["relative_path"] for row in index["notebooks"]}) == 520
    phase_rows = [row for row in index["notebooks"] if row["kind"] == "cancel_phase_factor"]
    assert len(phase_rows) == 24
    assert tuple(row["factor_id"] for row in phase_rows) == registry.formal_factor_ids[-24:]
    assert {row["layer"] for row in index["notebooks"]} == {
        "L1", "L1_diagnostic", "L2", "L3", "L4", "L5", "cancel_phase_v1"
    }

    for path in (paths[0], paths[491], paths[-1]):
        notebook = nbformat.read(path, as_version=4)
        assert len(notebook.cells) == 6
        assert sum(cell.cell_type == "code" for cell in notebook.cells) == 4
        assert notebook.metadata["sirui"]["registry_hash"] == registry.registry_hash
        assert notebook.metadata["sirui"]["template_state"] == "unexecuted"
        assert "SIRUI_OPEN5M_COUNT_PROXY_RUN_ROOT" in notebook.cells[1].source


def test_refuses_to_overwrite_existing_notebook_root(tmp_path: Path) -> None:
    module = _load()
    root = tmp_path / "notebooks"
    root.mkdir()
    (root / "owned.txt").write_text("user data", encoding="utf-8")
    try:
        module.generate_notebooks(registry_path=REGISTRY, output_root=root)
    except FileExistsError:
        pass
    else:
        raise AssertionError("existing Notebook root must not be overwritten")
