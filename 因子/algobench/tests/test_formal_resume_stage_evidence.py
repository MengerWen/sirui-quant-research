from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import tarfile
import types

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "formal_study_control.py"
BUSINESS = "a429f9f99b2e5a1475ea39d9529f64003461b423"
PANEL_EXECUTION = "c" * 40
FACTOR_EXECUTION = "d" * 40
CURRENT_EXECUTION = "e" * 40


def _module():
    spec = importlib.util.spec_from_file_location(
        "formal_study_control_resume_test",
        SCRIPT,
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _wrapper_argv(
    root: Path,
    execution: str,
    *,
    factor: bool,
    validation: bool,
) -> list[str]:
    values = [
        "bash",
        "scripts/run_intraday_feasibility_resume_server_task.sh",
        "--task",
        "evaluation_full_resume",
        "--business-revision",
        BUSINESS,
        "--execution-revision",
        execution,
        "--continuation-root",
        str(root.resolve()),
        "--resume",
    ]
    if factor:
        values.append("--resume-from-factor-evaluation")
    if validation:
        values.append("--resume-from-output-validation")
    return values


def _guard(
    path: Path,
    *,
    name: str,
    revision: str,
    argv: list[str],
    exit_code: int = 0,
) -> None:
    _write_json(
        path,
        {
            "name": name,
            "git_revision": revision,
            "argv": argv,
            "exit_code": exit_code,
            "termination_reason": None,
            "guard_error": None,
            "memory_max": "100G",
            "scope_memory_peak_bytes": 1234,
            "scope": {
                "events_delta": {
                    "max": 0,
                    "oom": 0,
                    "oom_kill": 0,
                }
            },
            "parent_slice": {"events_delta": {"oom_kill": 0}},
            "watchdog": {
                "enabled": True,
                "triggered": False,
            },
        },
    )


def _pointer(pointer: Path, manifest: Path) -> None:
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.write_text(str(manifest.resolve()) + "\n", encoding="utf-8")


def _stage(pointer: Path) -> dict[str, object]:
    return {
        "status": "completed",
        "exit_code": 0,
        "failures": [],
        "guard_pointer": str(pointer.resolve()),
        "input_identity": {"business_revision": BUSINESS},
        "output_manifest_sha256": "1" * 64,
    }


def _fixture(tmp_path: Path) -> dict[str, object]:
    panel = tmp_path / "continuations" / "panel"
    factor = tmp_path / "continuations" / "factor"
    current = tmp_path / "continuations" / "current"
    output = tmp_path / "algobench"
    for root in (panel, factor, current, output):
        root.mkdir(parents=True)

    panel_pointer = panel / "guards" / "formal.manifest_path"
    panel_manifest = panel / "guards" / "panel.json"
    _guard(
        panel_manifest,
        name="evaluation_full_resume",
        revision=PANEL_EXECUTION,
        argv=_wrapper_argv(
            panel, PANEL_EXECUTION, factor=False, validation=False
        ),
        exit_code=1,
    )
    _pointer(panel_pointer, panel_manifest)
    panel_ledger = panel / "EVALUATION_CONTINUATION_STAGES.json"
    _write_json(
        panel_ledger,
        {
            "schema_version": "intraday_evaluation_stages_v1",
            "stages": {"panel_labels": _stage(panel_pointer)},
        },
    )

    factor_pointer = (
        factor / "evidence" / "execution_guard" / "formal.manifest_path"
    )
    factor_manifest = factor / "guards" / "factor.json"
    _guard(
        factor_manifest,
        name="evaluation_full_resume",
        revision=FACTOR_EXECUTION,
        argv=_wrapper_argv(
            factor, FACTOR_EXECUTION, factor=True, validation=False
        ),
        exit_code=1,
    )
    _pointer(factor_pointer, factor_manifest)
    factor_ledger = factor / "EVALUATION_CONTINUATION_STAGES.json"
    _write_json(
        factor_ledger,
        {
            "schema_version": "intraday_evaluation_stages_v1",
            "stages": {
                "factor_evaluation": _stage(factor_pointer),
            },
        },
    )
    _write_json(
        factor / "INTRADAY_FEASIBILITY_RESUME_RESULT.json",
        {
            "continuation_id": factor.name,
            "continuation_root": str(factor.resolve()),
            "business_revision": BUSINESS,
            "execution_revision": FACTOR_EXECUTION,
        },
    )

    current_pointer = (
        current / "evidence" / "execution_guard" / "formal.manifest_path"
    )
    current_manifest = current / "guards" / "current.json"
    _guard(
        current_manifest,
        name="evaluation_full_resume",
        revision=CURRENT_EXECUTION,
        argv=_wrapper_argv(
            current, CURRENT_EXECUTION, factor=True, validation=True
        ),
    )
    _pointer(current_pointer, current_manifest)
    current_ledger = current / "EVALUATION_CONTINUATION_STAGES.json"
    _write_json(
        current_ledger,
        {
            "schema_version": "intraday_evaluation_stages_v1",
            "stages": {
                "output_validation": _stage(current_pointer),
            },
        },
    )

    notebook_pointer = current / "guards" / "notebooks.manifest_path"
    notebook_manifest = current / "guards" / "notebooks.json"
    _guard(
        notebook_manifest,
        name="q2_intraday_notebooks",
        revision=CURRENT_EXECUTION,
        argv=[
            "python",
            "-u",
            "scripts/build_formal_notebooks.py",
            "--registry",
            "PLAN/factor_preregister_2026q2_intraday_feasibility_v4.yaml",
            "--evaluation-config",
            (
                "因子/algobench/configs/"
                "formal_evaluation_intraday_2026q2_v1.yaml"
            ),
            "--execute",
            "--output-root",
            str((current / "notebooks").resolve()),
            "--staging-root",
            str((tmp_path / "local-staging").resolve()),
        ],
    )
    _pointer(notebook_pointer, notebook_manifest)

    canonical_path = current / "CANONICAL_PANEL_EVIDENCE.json"
    _write_json(
        canonical_path,
        {
            "schema_version": "canonical_intraday_panel_evidence_v1",
            "status": "passed",
            "owner": {
                "continuation_root": str(current.resolve()),
            },
            "inheritance_chain": [
                {"continuation_root": str(panel.resolve())}
            ],
            "panel": {
                "panel_continuation_root": str(panel.resolve()),
                "execution_revision": PANEL_EXECUTION,
                "summary": (
                    "formal-multiwindow dates=60 windows=1 "
                    "processed=19 skipped=41 failed=0"
                ),
                "guard": {
                    "pointer_path": str(panel_pointer.resolve()),
                    "pointer_sha256": _sha(panel_pointer),
                    "manifest_sha256": _sha(panel_manifest),
                    "argv": json.loads(
                        panel_manifest.read_text(encoding="utf-8")
                    )["argv"],
                },
                "stage_ledger": {
                    "path": str(panel_ledger.resolve()),
                    "sha256": _sha(panel_ledger),
                },
            },
        },
    )
    return {
        "run_dir": current,
        "output_root": output,
        "canonical": canonical_path,
        "factor_root": factor,
        "current_ledger": current_ledger,
        "current_pointer": current_pointer,
        "notebook_pointer": notebook_pointer,
        "panel_manifest": panel_manifest,
        "factor_manifest": factor_manifest,
        "factor_result": (
            factor / "INTRADAY_FEASIBILITY_RESUME_RESULT.json"
        ),
        "notebook_manifest": notebook_manifest,
    }


def _build(module, values):
    return module._resume_guard_evidence(
        run_dir=values["run_dir"],
        output_root=values["output_root"],
        business_revision=BUSINESS,
        revision_provenance={
            "business_revision": BUSINESS,
            "execution_revision": CURRENT_EXECUTION,
            "control_revision": CURRENT_EXECUTION,
        },
        canonical_panel_evidence=values["canonical"],
        factor_continuation_root=values["factor_root"],
        current_stage_ledger=values["current_ledger"],
        current_guard_pointer=values["current_pointer"],
        notebook_guard_pointer=values["notebook_pointer"],
    )


def test_resume_resource_usage_traces_only_real_guard_commands(
    tmp_path: Path,
) -> None:
    module = _module()
    result = _build(module, _fixture(tmp_path))

    assert result["resource_usage"]["guard_execution_count"] == 4
    assert result["resource_usage"][
        "resource_values_are_unique_guard_executions"
    ] is True
    evidence = result["execution_observability"]
    assert [value["stage"] for value in evidence["inherited_stage_evidence"]] == [
        "panel_labels",
        "factor_evaluation",
    ]
    assert all(value["argv"] for value in evidence["guard_executions"])


def test_prepare_guard_cannot_impersonate_factor_evaluation(
    tmp_path: Path,
) -> None:
    module = _module()
    values = _fixture(tmp_path)
    payload = json.loads(values["factor_manifest"].read_text(encoding="utf-8"))
    payload["name"] = "q2_intraday_factor_evaluation_a429f9f9"
    payload["argv"] = [
        "python",
        "scripts/formal_study_control.py",
        "prepare",
    ]
    _write_json(values["factor_manifest"], payload)

    with pytest.raises(ValueError, match="argv"):
        _build(module, values)


def test_seven_renamed_prepare_argv_cannot_satisfy_resume_inventory(
    tmp_path: Path,
) -> None:
    module = _module()
    values = _fixture(tmp_path)
    for path in (
        values["factor_manifest"],
        values["notebook_manifest"],
    ):
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["argv"] = [
            "python",
            "scripts/formal_study_control.py",
            "prepare",
        ]
        _write_json(path, payload)

    with pytest.raises(ValueError):
        _build(module, values)


def test_inherited_guard_hash_and_identity_changes_fail_closed(
    tmp_path: Path,
) -> None:
    module = _module()
    values = _fixture(tmp_path)
    values["panel_manifest"].write_text(
        values["panel_manifest"].read_text(encoding="utf-8") + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="canonical panel guard changed"):
        _build(module, values)

    values = _fixture(tmp_path / "identity")
    payload = json.loads(values["factor_result"].read_text(encoding="utf-8"))
    payload["continuation_id"] = "different"
    _write_json(values["factor_result"], payload)
    with pytest.raises(ValueError, match="identity mismatch"):
        _build(module, values)


def test_notebook_guard_must_execute_builder_with_frozen_bindings(
    tmp_path: Path,
) -> None:
    module = _module()
    values = _fixture(tmp_path)
    payload = json.loads(
        values["notebook_manifest"].read_text(encoding="utf-8")
    )
    payload["argv"] = ["python", "-c", "pass"]
    _write_json(values["notebook_manifest"], payload)

    with pytest.raises(ValueError, match="Notebook guard argv"):
        _build(module, values)


def test_control_provenance_binds_actual_script_and_rejects_dirty_checkout(
    monkeypatch,
) -> None:
    module = _module()
    actual = module.file_sha256(SCRIPT)
    monkeypatch.setattr(module, "git_revision", lambda: CURRENT_EXECUTION)
    monkeypatch.setattr(module, "_git_status", lambda: "")

    evidence = module._revision_provenance(
        business_revision=BUSINESS,
        execution_revision=CURRENT_EXECUTION,
        control_revision=CURRENT_EXECUTION,
        expected_control_script_sha256=actual,
        compatibility_schema_version=(
            module.CONTROL_PROVENANCE_SCHEMA_VERSION
        ),
        compatibility_patch_sha256=None,
    )
    assert evidence["business_revision"] != evidence["control_revision"]
    assert evidence["control_script"]["sha256"] == actual

    with pytest.raises(ValueError, match="clean execution checkout"):
        module._revision_provenance(
            business_revision=BUSINESS,
            execution_revision=CURRENT_EXECUTION,
            control_revision=CURRENT_EXECUTION,
            expected_control_script_sha256="0" * 64,
            compatibility_schema_version=(
                module.CONTROL_PROVENANCE_SCHEMA_VERSION
            ),
            compatibility_patch_sha256=None,
        )
    monkeypatch.setattr(module, "_git_status", lambda: " M script.py\n")
    with pytest.raises(ValueError, match="clean execution checkout"):
        module._revision_provenance(
            business_revision=BUSINESS,
            execution_revision=CURRENT_EXECUTION,
            control_revision=CURRENT_EXECUTION,
            expected_control_script_sha256=actual,
            compatibility_schema_version=(
                module.CONTROL_PROVENANCE_SCHEMA_VERSION
            ),
            compatibility_patch_sha256=None,
        )


def test_control_provenance_allows_hashed_descendant_control_upgrade(
    monkeypatch,
) -> None:
    module = _module()
    control_revision = "f" * 40
    patch_sha256 = "a" * 64
    actual = module.file_sha256(SCRIPT)
    monkeypatch.setattr(module, "git_revision", lambda: control_revision)
    monkeypatch.setattr(module, "_git_status", lambda: "")
    monkeypatch.setattr(
        module, "_control_patch_sha256", lambda _source, _target: patch_sha256
    )
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *args, **kwargs: types.SimpleNamespace(returncode=0),
    )

    evidence = module._revision_provenance(
        business_revision=BUSINESS,
        execution_revision=CURRENT_EXECUTION,
        control_revision=control_revision,
        expected_control_script_sha256=actual,
        compatibility_schema_version=(
            module.CONTROL_PROVENANCE_SCHEMA_VERSION
        ),
        compatibility_patch_sha256=patch_sha256,
    )
    artifact = dict(evidence)
    artifact["control_revision"] = CURRENT_EXECUTION
    artifact["control_script"] = {"path": "old", "sha256": "b" * 64}
    artifact["compatibility"] = {
        "schema_version": module.CONTROL_PROVENANCE_SCHEMA_VERSION,
        "patch_sha256": None,
        "mode": "declared_compatibility_patch",
    }

    assert evidence["control_revision"] == control_revision
    assert evidence["compatibility"] == {
        "schema_version": module.CONTROL_PROVENANCE_SCHEMA_VERSION,
        "patch_sha256": patch_sha256,
        "mode": "control_revision_upgrade",
    }
    assert module._control_provenance_compatible(artifact, evidence)
    artifact["execution_revision"] = "d" * 40
    assert not module._control_provenance_compatible(artifact, evidence)


def test_resume_validation_exclusion_compatibility_is_exact() -> None:
    module = _module()

    compatibility = module._resume_validation_exclusion_compatibility(
        validator_exclusions={"f08", "f09", "f48", "f49", "f50", "f53"},
        observed_exclusions={
            "ctrl05",
            "f08",
            "f09",
            "f39",
            "f48",
            "f49",
            "f50",
            "f53",
        },
    )

    assert compatibility["status"] == "applied"
    assert compatibility["approved_added_base_factors"] == ["ctrl05", "f39"]
    assert compatibility["business_semantics_changed"] is False


def test_resume_validation_source_compatibility_is_exact() -> None:
    module = _module()
    source = (
        "def validate_outputs(root):\n"
        '    panel = root / "panel_win09300933" / "shards"\n'
        "    return panel\n"
    )

    patched, evidence = module._resume_validation_source_compatibility(source)

    assert 'root / "panel_win0930_0933" / "shards"' in patched
    assert "panel_win09300933" not in patched
    assert evidence["status"] == "applied"
    assert evidence["transformations"][0]["occurrences"] == 1
    assert len(evidence["patch_sha256"]) == 64


@pytest.mark.parametrize(
    "source",
    [
        "def validate_outputs(root):\n    return root\n",
        (
            'a = root / "panel_win09300933" / "shards"\n'
            'b = root / "panel_win09300933" / "shards"\n'
        ),
        'a = root / "panel_win0930_0933" / "shards"\n',
    ],
)
def test_resume_validation_source_compatibility_rejects_other_deltas(
    source: str,
) -> None:
    module = _module()

    with pytest.raises(ValueError, match="single-token delta"):
        module._resume_validation_source_compatibility(source)


@pytest.mark.parametrize(
    ("validator_exclusions", "observed_exclusions"),
    [
        (
            {"f08", "f09", "f48", "f49", "f50"},
            {"ctrl05", "f08", "f09", "f39", "f48", "f49", "f50", "f53"},
        ),
        (
            {"f08", "f09", "f48", "f49", "f50", "f53"},
            {"f08", "f09", "f39", "f48", "f49", "f50", "f53"},
        ),
        (
            {"f08", "f09", "f48", "f49", "f50", "f53"},
            {
                "ctrl05",
                "f08",
                "f09",
                "f39",
                "f48",
                "f49",
                "f50",
                "f53",
                "unexpected",
            },
        ),
    ],
)
def test_resume_validation_exclusion_compatibility_rejects_any_other_delta(
    validator_exclusions: set[str],
    observed_exclusions: set[str],
) -> None:
    module = _module()

    with pytest.raises(ValueError, match="approved exact v4 delta"):
        module._resume_validation_exclusion_compatibility(
            validator_exclusions=validator_exclusions,
            observed_exclusions=observed_exclusions,
        )


def test_formal_control_exposes_resume_validation_command() -> None:
    module = _module()
    parser = module.build_parser()

    args = parser.parse_args(
        [
            "validate-resume",
            "--output-root",
            "output",
            "--business-validator",
            "business/scripts/validate_intraday_study_outputs.py",
        ]
    )

    assert args.command == "validate-resume"
    assert args.business_validator.name == "validate_intraday_study_outputs.py"


def test_archive_is_built_from_local_cache_and_published_with_sha256(
    tmp_path: Path,
    monkeypatch,
) -> None:
    module = _module()
    monkeypatch.setattr(module, "_filesystem_type", lambda _path: "ext4")
    cache = tmp_path / "cache"
    target_root = tmp_path / "official"
    cache.mkdir()
    target_root.mkdir()
    entries = []
    for index in range(165):
        relative = Path("layer") / f"factor_{index:03d}.ipynb"
        path = cache / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "metadata": {
                        "sirui": {
                            "record_id": f"factor_{index:03d}",
                            "template_state": "executed",
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        entries.append(
            {
                "record_id": f"factor_{index:03d}",
                "relative_path": relative.as_posix(),
                "bytes": path.stat().st_size,
                "sha256": _sha(path),
            }
        )
    manifest = {
        "notebook_local_cache_root": str(cache.resolve()),
        "notebooks": entries,
    }
    cache_manifest = cache / "NOTEBOOK_EXECUTION_MANIFEST.json"
    official_manifest = target_root / "NOTEBOOK_EXECUTION_MANIFEST.json"
    _write_json(cache_manifest, manifest)
    official_manifest.write_bytes(cache_manifest.read_bytes())

    evidence = module._build_and_publish_notebook_archive(
        notebook_manifest=official_manifest,
        local_cache_root=cache,
        local_archive=cache / "formal_notebooks.tar.gz",
        target_archive=target_root / "formal_notebooks.tar.gz",
        target_sha256=target_root / "FORMAL_NOTEBOOKS_SHA256SUMS",
    )

    assert evidence["notebook_count"] == 165
    assert evidence["bytes"] == (
        target_root / "formal_notebooks.tar.gz"
    ).stat().st_size
    assert evidence["sha256"] == _sha(
        target_root / "formal_notebooks.tar.gz"
    )
    with tarfile.open(cache / "formal_notebooks.tar.gz", "r:gz") as bundle:
        names = {member.name for member in bundle}
    assert len([name for name in names if name.endswith(".ipynb")]) == 165
    assert "notebooks/NOTEBOOK_EXECUTION_MANIFEST.json" in names
