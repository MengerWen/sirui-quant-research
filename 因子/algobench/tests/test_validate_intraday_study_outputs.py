from __future__ import annotations

import importlib.util
import json
from pathlib import Path


REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "validate_intraday_study_outputs.py"


def _module():
    spec = importlib.util.spec_from_file_location(
        "validate_intraday_study_outputs", SCRIPT
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_seeded_label_revision_guard_is_bound_to_each_daily_manifest(
    tmp_path,
):
    module = _module()
    manifest_path = tmp_path / "date=2025-01-02.manifest.json"
    manifest_path.write_text(
        json.dumps({"code_revision": "legacy"}) + "\n", encoding="utf-8"
    )
    digest = module.file_sha256(manifest_path)
    assert module._label_code_revision_matches(
        is_seeded=True,
        imported_label={"source_sha256": digest},
        manifest_path=manifest_path,
        manifest={"code_revision": "legacy"},
    )
    assert not module._label_code_revision_matches(
        is_seeded=True,
        imported_label={"source_sha256": "0" * 64},
        manifest_path=manifest_path,
        manifest={"code_revision": "legacy"},
    )


def test_new_label_revision_guard_uses_current_code_revision(monkeypatch, tmp_path):
    module = _module()
    manifest_path = tmp_path / "date=2025-11-26.manifest.json"
    manifest_path.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(
        module, "intraday_label_code_revision", lambda: "current"
    )
    assert module._label_code_revision_matches(
        is_seeded=False,
        imported_label=None,
        manifest_path=manifest_path,
        manifest={"code_revision": "current"},
    )
    assert not module._label_code_revision_matches(
        is_seeded=False,
        imported_label=None,
        manifest_path=manifest_path,
        manifest={"code_revision": "legacy"},
    )


def test_label_revision_guard_runs_only_after_daily_manifest_load():
    source = SCRIPT.read_text(encoding="utf-8")
    panel_block = source.split("panel_artifacts:", 1)[1].split(
        "label_root =", 1
    )[0]
    label_block = source.split("label_rows = 0", 1)[1].split(
        "evaluation_manifest_path =", 1
    )[0]
    assert "_label_code_revision_matches(" not in panel_block
    assert label_block.index("manifest = _load_json(manifest_path)") < (
        label_block.index("_label_code_revision_matches(")
    )


def test_evaluation_provenance_requires_exact_label_compatibility_contract():
    module = _module()
    business = "a" * 40
    execution = "b" * 40
    provenance = {
        "business_revision": business,
        "execution_revision": execution,
        "semantic_diff_status": "empty_for_business_path",
        "algobench_src_diff_empty": True,
        "algobench_src_control_only_allowlist": list(
            module.EVALUATION_CONTROL_ONLY_ALLOWLIST
        ),
        "algobench_src_control_only_diff_paths": list(
            module.EVALUATION_CONTROL_ONLY_DIFF_PATHS
        ),
        "intraday_label_input_compatibility": dict(
            module.INTRADAY_LABEL_INPUT_COMPATIBILITY
        ),
    }
    assert module._evaluation_revision_provenance_matches(
        provenance,
        business_revision=business,
        execution_revision=execution,
    )
    for mutation in ("missing_label_path", "wrong_blob", "extra_path"):
        candidate = json.loads(json.dumps(provenance))
        if mutation == "missing_label_path":
            candidate["algobench_src_control_only_diff_paths"].pop()
        elif mutation == "wrong_blob":
            candidate["intraday_label_input_compatibility"][
                "execution_blob"
            ] = "0" * 40
        else:
            candidate["algobench_src_control_only_diff_paths"].append(
                "因子/algobench/src/algobench/unapproved.py"
            )
        assert not module._evaluation_revision_provenance_matches(
            candidate,
            business_revision=business,
            execution_revision=execution,
        )


def test_evaluation_provenance_accepts_only_exact_same_revision_contract():
    module = _module()
    revision = "a" * 40
    provenance = {
        "business_revision": revision,
        "execution_revision": revision,
        "semantic_diff_status": "same_revision",
    }

    assert module._evaluation_revision_provenance_matches(
        provenance,
        business_revision=revision,
        execution_revision=revision,
    )
    provenance["unexpected"] = True
    assert not module._evaluation_revision_provenance_matches(
        provenance,
        business_revision=revision,
        execution_revision=revision,
    )
