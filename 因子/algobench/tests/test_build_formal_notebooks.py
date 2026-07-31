from __future__ import annotations

import importlib.util
import hashlib
import json
from pathlib import Path
import sys

import nbformat
import pytest
import yaml

from algobench.formal_naming import render_formal_column_for_window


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
    source = yaml.safe_load(
        (REPO_ROOT / "PLAN" / "factor_preregister.yaml").read_text(encoding="utf-8")
    )
    formal_columns = [row["formal_column"] for row in source["records"][:4]]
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
                "formal_column": formal_columns[0],
                "short_alias": "f01_one_c",
                "plan_layer": "layer1",
                "formula_source": "PLAN §4 factor 1",
                "record_version": "v1",
                "specification_id": "f01_default_v1",
                "base_logic": "factor_one",
                "params_set_id": "params_set01",
                "aggregation": "count",
                "decomposition": "decomp_raw",
                "train_period": {"start": "2020-01-02", "end": "2022-12-31"},
                "validation_period": {"start": "2023-01-01", "end": "2024-12-31"},
                "holdout_period": {"start": "2025-01-01", "end": "2026-07-01"},
                "status": "preregistered",
            },
            {
                "record_id": "ctrl_count",
                "formal_column": formal_columns[1],
                "short_alias": "c01_one_c",
                "plan_layer": "ctrl",
                "formula_source": "PLAN §5 control 1",
                "record_version": "v1",
                "specification_id": "ctrl01_default_v1",
                "base_logic": "ctrl_one",
                "params_set_id": "params_ctrl01",
                "aggregation": "count",
                "decomposition": "decomp_raw",
                "train_period": {"start": "2020-01-02", "end": "2022-12-31"},
                "validation_period": {"start": "2023-01-01", "end": "2024-12-31"},
                "holdout_period": {"start": "2025-01-01", "end": "2026-07-01"},
                "status": "retained",
            },
            {
                "record_id": "blocked",
                "formal_column": formal_columns[2],
                "short_alias": "blocked_c",
                "plan_layer": "layer1",
                "formula_source": "PLAN",
                "status": "blocked",
            },
            {
                "record_id": "rejected",
                "formal_column": formal_columns[3],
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
    assert len(notebook["cells"]) == 6
    assert [cell["cell_type"] for cell in notebook["cells"]].count("code") == 4
    evaluation = "".join(notebook["cells"][1]["source"])
    base_column = yaml.safe_load(registry.read_text(encoding="utf-8"))["records"][0][
        "formal_column"
    ]
    assert "fl.load_formal_result_bundle(" in evaluation
    assert "fl.load_formal_panel" not in evaluation
    assert "fl.evaluate(" not in evaluation
    assert "SIRUI_FORMAL_OUTPUT_ROOT" in evaluation
    assert "SIRUI_EVALUATION_MANIFEST_HASHES" in evaluation
    assert "SIRUI_EXPECTED_REVISION" in evaluation
    assert "interday_open1h_formal9_v1" in evaluation
    assert "intraday_open3m_vwap0944_0945_v1" in evaluation
    assert render_formal_column_for_window(base_column, "win_0930_1030") in evaluation
    assert render_formal_column_for_window(base_column, "win_0930_0933") in evaluation
    assert [item["label_family_id"] for item in notebook["metadata"]["sirui"]["evaluations"]] == [
        "formal9_d1_1030_v1",
        "intraday_vwap_0944_0945_from_0933_v1",
    ]
    for cell in notebook["cells"]:
        if cell["cell_type"] == "code":
            assert cell["execution_count"] is None
            assert cell["outputs"] == []
    title = "".join(notebook["cells"][0]["source"])
    for expected in (
        "基础逻辑",
        "层级",
        "记录",
        "规格",
        "参数集",
        "聚合",
        "分解",
        "train",
        "validation",
        "holdout",
        "执行身份",
    ):
        assert expected in title
    assert "人工判断" in "".join(notebook["cells"][-1]["source"])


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
    source = yaml.safe_load(
        (REPO_ROOT / "PLAN" / "factor_preregister.yaml").read_text(encoding="utf-8")
    )
    f53 = next(
        row
        for row in source["records"]
        if row["base_factor_id"] == "f53" and row["decomposition"] == "decomp_raw"
    )
    record = module.NotebookRecord(
        formal_column=f53["formal_column"],
        short_alias="f53_active_raw_c",
        plan_layer="layer6",
        formula_source="PLAN factor 53",
        base_factor_id="f53",
        decomposition="decomp_raw",
        decomposition_pair_id="f53_raw_idio_count_v1",
        paired_formal_column=f53["paired_formal_column"],
    )
    notebook = module.build_notebook(record)

    assert notebook.metadata["sirui"]["quadrant_interpretation"] == (
        "raw high/low × idiosyncratic high/low"
    )
    assert notebook.metadata["sirui"]["paired_formal_column"] == f53[
        "paired_formal_column"
    ]
    assert "Raw × idiosyncratic 四象限" in notebook.cells[0].source


def test_full_inventory_dry_run_is_path_safe_and_excludes_blocked(tmp_path) -> None:
    module = _load_module()
    registry = REPO_ROOT / "PLAN" / "factor_preregister.yaml"
    result = module.generate_notebooks(
        registry_path=registry,
        repo_root=REPO_ROOT,
        output_root=tmp_path / "notebooks",
        execute=False,
    )
    document = yaml.safe_load(registry.read_text(encoding="utf-8"))
    active = [
        record
        for record in document["records"]
        if record["status"] in module.ACTIVE_STATUSES
    ]

    assert result.generated == len(active) == 201
    assert result.executed == 0
    assert result.failed == ()
    assert len({path.name for path in result.paths}) == len(result.paths)
    assert max(len(path.relative_to(tmp_path).as_posix()) for path in result.paths) < 180
    sample = json.loads(result.paths[-1].read_text(encoding="utf-8"))
    assert sample["metadata"]["sirui"]["execution_identity"] in {
        "stock_day_scorer",
        "stage2_processor:idiosyncratic_active_v1",
        "stage2_processor:nonrandom_placebo_v1",
    }
    for path in result.paths:
        notebook = nbformat.read(path, as_version=4)
        for cell in notebook.cells:
            if cell.cell_type == "code":
                assert cell.execution_count is None
                assert cell.outputs == []


def test_tracked_template_inventory_is_exactly_201_clean_dual_chain_notebooks() -> None:
    module = _load_module()
    registry = REPO_ROOT / "PLAN" / "factor_preregister.yaml"
    document = yaml.safe_load(registry.read_text(encoding="utf-8"))
    root = REPO_ROOT / document["notebook_layout"]["root"]
    layers, records = module.load_notebook_registry(registry)
    expected = {
        Path(layers[record.plan_layer]) / f"{record.short_alias}.ipynb"
        for record in records
    }
    actual = {path.relative_to(root) for path in root.rglob("*.ipynb")}

    assert len(records) == len(actual) == 201
    assert actual == expected
    for relative in sorted(actual):
        notebook = nbformat.read(root / relative, as_version=4)
        assert len(notebook.metadata["sirui"]["evaluations"]) == 2
        assert notebook.metadata["sirui"]["template_state"] == "unexecuted"
        for cell in notebook.cells:
            if cell.cell_type == "code":
                assert cell.execution_count is None
                assert cell.outputs == []


def test_q2_execution_inventory_applies_current_record_overlay(tmp_path) -> None:
    module = _load_module()
    registry = REPO_ROOT / "PLAN" / "factor_preregister_2026q2_logic.yaml"

    result = module.generate_notebooks(
        registry_path=registry,
        repo_root=REPO_ROOT,
        output_root=tmp_path / "q2-notebooks",
        execute=False,
    )

    assert result.expected == result.generated == 165
    assert len(result.excluded_record_ids) == 12
    assert all(
        record_id.startswith(
            ("f08_", "f09_", "f48_", "f49_", "f50_", "f53_")
        )
        for record_id in result.excluded_record_ids
    )
    published_record_ids = {
        nbformat.read(path, as_version=4).metadata["sirui"]["record_id"]
        for path in result.paths
    }
    assert published_record_ids.isdisjoint(result.excluded_record_ids)


def test_q2_intraday_notebooks_have_only_the_selected_binding(tmp_path) -> None:
    module = _load_module()
    registry = REPO_ROOT / "PLAN" / "factor_preregister_2026q2_intraday.yaml"
    evaluation_config = (
        REPO_ROOT
        / "因子"
        / "algobench"
        / "configs"
        / "formal_evaluation_intraday_2026q2_v1.yaml"
    )

    result = module.generate_notebooks(
        registry_path=registry,
        evaluation_config=evaluation_config,
        repo_root=REPO_ROOT,
        output_root=tmp_path / "intraday-notebooks",
        execute=False,
    )

    assert result.expected == result.generated == 165
    assert len(result.excluded_record_ids) == 12
    sample = nbformat.read(result.paths[0], as_version=4)
    assert [
        item["evaluation_id"]
        for item in sample.metadata["sirui"]["evaluations"]
    ] == ["intraday_open3m_vwap0944_0945_v1"]
    encoded = json.dumps(sample, ensure_ascii=False)
    assert "interday_open1h_formal9_v1" not in encoded
    assert "formal9_d1_1030_v1" not in encoded
    assert "win_0930_1030" not in encoded


def _set_execution_context(module, tmp_path: Path, monkeypatch) -> tuple[Path, str]:
    output_root = (tmp_path / "formal-output").resolve()
    revision = "a" * 40
    hashes: dict[str, str] = {}
    for binding in module.FROZEN_BINDINGS:
        evaluation_id = binding["evaluation_id"]
        path = (
            output_root
            / "evaluations"
            / f"evaluation={evaluation_id}"
            / "manifest.json"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "evaluation_id": evaluation_id,
                    "business_revision": revision,
                    "output_root": str(output_root),
                    "factor_window_id": binding["window_id"],
                    "label_family_id": binding["label_family_id"],
                }
            ),
            encoding="utf-8",
        )
        hashes[evaluation_id] = hashlib.sha256(path.read_bytes()).hexdigest()
    study_result = output_root / "FORMAL_STUDY_RESULT.json"
    study_result.write_text(
        json.dumps(
            {
                "revision": revision,
                "revision_provenance": {
                    "schema_version": "formal-control-provenance-v1",
                    "business_revision": revision,
                    "execution_revision": "b" * 40,
                    "control_revision": "b" * 40,
                    "control_script": {"sha256": "c" * 64},
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("SIRUI_FORMAL_OUTPUT_ROOT", str(output_root))
    monkeypatch.setenv("SIRUI_EXPECTED_REVISION", revision)
    monkeypatch.setenv("SIRUI_EVALUATION_MANIFEST_HASHES", json.dumps(hashes))
    monkeypatch.setenv("SIRUI_FORMAL_STUDY_RESULT_PATH", str(study_result))
    return output_root, revision


class _SuccessfulNotebookClient:
    def __init__(self, notebook, **_kwargs):
        self.notebook = notebook

    def execute(self):
        execution_count = 0
        for cell in self.notebook.cells:
            if cell.cell_type == "code":
                execution_count += 1
                cell.execution_count = execution_count
                cell.outputs = [
                    nbformat.v4.new_output(
                        "stream", name="stdout", text=f"cell {execution_count}\n"
                    )
                ]
        return self.notebook


def test_execute_stages_then_publishes_complete_manifest(
    tmp_path, monkeypatch
) -> None:
    module = _load_module()
    monkeypatch.setattr(module, "_filesystem_type", lambda _path: "ext4")
    registry = _registry(tmp_path / "registry.yaml")
    formal_output, revision = _set_execution_context(module, tmp_path, monkeypatch)
    monkeypatch.setattr(module, "NotebookClient", _SuccessfulNotebookClient)
    target = tmp_path / "published"
    staging = tmp_path / "staging"

    result = module.generate_notebooks(
        registry_path=registry,
        repo_root=REPO_ROOT,
        output_root=target,
        staging_root=staging,
        execute=True,
    )

    assert result.expected == result.generated == result.executed == 2
    assert result.failed == ()
    assert result.manifest_path == target / module.NOTEBOOK_EXECUTION_MANIFEST
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "complete"
    assert manifest["expected"] == manifest["generated"] == manifest["executed"] == 2
    assert manifest["failed"] == manifest["excluded"] == 0
    assert manifest["revision"] == revision
    assert manifest["output_root"] == str(formal_output)
    assert set(manifest["evaluation_manifest_hashes"]) == {
        binding["evaluation_id"] for binding in module.FROZEN_BINDINGS
    }
    assert len(manifest["notebooks"]) == 2
    for entry in manifest["notebooks"]:
        path = target / entry["relative_path"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == entry["sha256"]
        notebook = nbformat.read(path, as_version=4)
        assert notebook.metadata["sirui"]["template_state"] == "executed"


def test_execute_passes_explicit_kernel_startup_timeout(
    tmp_path, monkeypatch
) -> None:
    module = _load_module()
    monkeypatch.setattr(module, "_filesystem_type", lambda _path: "ext4")
    registry = _registry(tmp_path / "registry.yaml")
    _set_execution_context(module, tmp_path, monkeypatch)

    class RecordingNotebookClient(_SuccessfulNotebookClient):
        kwargs: list[dict[str, object]] = []

        def __init__(self, notebook, **kwargs):
            type(self).kwargs.append(kwargs)
            super().__init__(notebook, **kwargs)

    monkeypatch.setattr(module, "NotebookClient", RecordingNotebookClient)
    result = module.generate_notebooks(
        registry_path=registry,
        repo_root=REPO_ROOT,
        output_root=tmp_path / "published",
        staging_root=tmp_path / "staging",
        execute=True,
        startup_timeout=321,
    )

    assert result.failed == ()
    assert len(RecordingNotebookClient.kwargs) == 2
    assert {
        int(kwargs["startup_timeout"])
        for kwargs in RecordingNotebookClient.kwargs
    } == {321}


def test_kernel_failure_leaves_target_directory_unchanged(
    tmp_path, monkeypatch
) -> None:
    module = _load_module()
    monkeypatch.setattr(module, "_filesystem_type", lambda _path: "ext4")
    registry = _registry(tmp_path / "registry.yaml")
    _set_execution_context(module, tmp_path, monkeypatch)
    target = tmp_path / "published"

    class FailingSecondClient(_SuccessfulNotebookClient):
        calls = 0

        def execute(self):
            type(self).calls += 1
            if type(self).calls == 2:
                raise RuntimeError("synthetic kernel failure")
            return super().execute()

    monkeypatch.setattr(module, "NotebookClient", FailingSecondClient)
    result = module.generate_notebooks(
        registry_path=registry,
        repo_root=REPO_ROOT,
        output_root=target,
        staging_root=tmp_path / "staging",
        execute=True,
    )

    assert result.executed == 1
    assert len(result.failed) == 1
    assert list(target.rglob("*.ipynb")) == []
    assert not (target / module.NOTEBOOK_EXECUTION_MANIFEST).exists()


def test_existing_target_fails_closed_without_overwrite(
    tmp_path, monkeypatch
) -> None:
    module = _load_module()
    monkeypatch.setattr(module, "_filesystem_type", lambda _path: "ext4")
    registry = _registry(tmp_path / "registry.yaml")
    _set_execution_context(module, tmp_path, monkeypatch)
    target = tmp_path / "published"
    sentinel = target / "sentinel.txt"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("unchanged", encoding="utf-8")
    monkeypatch.setattr(module, "NotebookClient", _SuccessfulNotebookClient)

    with pytest.raises(ValueError, match="target root must be new or empty"):
        module.generate_notebooks(
            registry_path=registry,
            repo_root=REPO_ROOT,
            output_root=target,
            staging_root=tmp_path / "staging",
            execute=True,
        )

    assert sentinel.read_text(encoding="utf-8") == "unchanged"
    assert not (target / module.NOTEBOOK_EXECUTION_MANIFEST).exists()


def test_exdev_moves_to_cache_then_publishes_manifest_last(
    tmp_path, monkeypatch
) -> None:
    module = _load_module()
    monkeypatch.setattr(module, "_filesystem_type", lambda _path: "ext4")
    registry = _registry(tmp_path / "registry.yaml")
    _set_execution_context(module, tmp_path, monkeypatch)
    monkeypatch.setattr(module, "NotebookClient", _SuccessfulNotebookClient)
    real_replace = module.os.replace
    exdev_seen = {"value": False}

    def simulated_replace(source, target):
        if str(source).endswith(".ipynb") and "cache" in str(target):
            exdev_seen["value"] = True
            raise OSError(module.errno.EXDEV, "cross-device link")
        return real_replace(source, target)

    monkeypatch.setattr(module.os, "replace", simulated_replace)
    target = tmp_path / "published"
    cache = tmp_path / "cache"
    result = module.generate_notebooks(
        registry_path=registry,
        repo_root=REPO_ROOT,
        output_root=target,
        staging_root=tmp_path / "staging",
        cache_root=cache,
        execute=True,
    )

    assert exdev_seen["value"] is True
    assert result.manifest_path is not None
    assert (cache / module.NOTEBOOK_EXECUTION_MANIFEST).is_file()
    assert result.manifest_path.is_file()


def test_partial_publication_never_commits_complete_manifest(
    tmp_path, monkeypatch
) -> None:
    module = _load_module()
    monkeypatch.setattr(module, "_filesystem_type", lambda _path: "ext4")
    registry = _registry(tmp_path / "registry.yaml")
    _set_execution_context(module, tmp_path, monkeypatch)
    monkeypatch.setattr(module, "NotebookClient", _SuccessfulNotebookClient)
    real_copy = module._copy_no_clobber
    calls = {"value": 0}

    def fail_second(source, target):
        calls["value"] += 1
        if calls["value"] == 2:
            raise OSError("synthetic publication failure")
        return real_copy(source, target)

    monkeypatch.setattr(module, "_copy_no_clobber", fail_second)
    target = tmp_path / "published"
    with pytest.raises(OSError, match="synthetic publication failure"):
        module.generate_notebooks(
            registry_path=registry,
            repo_root=REPO_ROOT,
            output_root=target,
            staging_root=tmp_path / "staging",
            cache_root=tmp_path / "cache",
            execute=True,
        )

    assert not (target / module.NOTEBOOK_EXECUTION_MANIFEST).exists()


def test_local_staging_mount_contract_rejects_object_store_fuse(
    tmp_path, monkeypatch
) -> None:
    module = _load_module()
    registry = _registry(tmp_path / "registry.yaml")
    _set_execution_context(module, tmp_path, monkeypatch)
    monkeypatch.setattr(module, "_filesystem_type", lambda _path: "fuse.s3fs")

    with pytest.raises(ValueError, match="local filesystem"):
        module.generate_notebooks(
            registry_path=registry,
            repo_root=REPO_ROOT,
            output_root=tmp_path / "published",
            staging_root=tmp_path / "staging",
            cache_root=tmp_path / "cache",
            execute=True,
        )


def test_execute_fails_closed_without_runtime_identity(tmp_path, monkeypatch) -> None:
    module = _load_module()
    registry = _registry(tmp_path / "registry.yaml")
    for name in (
        "SIRUI_FORMAL_OUTPUT_ROOT",
        "SIRUI_EXPECTED_REVISION",
        "SIRUI_EVALUATION_MANIFEST_HASHES",
        "SIRUI_FORMAL_STUDY_RESULT_PATH",
    ):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(ValueError, match="requires formal output root"):
        module.generate_notebooks(
            registry_path=registry,
            repo_root=REPO_ROOT,
            output_root=tmp_path / "published",
            staging_root=tmp_path / "staging",
            execute=True,
        )


def test_notebook_registry_rejects_unsafe_alias_length(tmp_path) -> None:
    module = _load_module()
    registry = _registry(tmp_path / "registry.yaml")
    document = yaml.safe_load(registry.read_text(encoding="utf-8"))
    document["records"][0]["short_alias"] = "a" * 65
    registry.write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )

    with pytest.raises(ValueError, match="alias is too long"):
        module.load_notebook_registry(registry)
