import hashlib
import json
from pathlib import Path
import shutil
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import calibrate_open5m_f40_stages as stages
import run_open5m_selected_date_calibration as selected
from algobench.formal_f40_stages import archive_f40_sources
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from test_formal_f40_stages import write_source


@pytest.fixture
def completed_sources(tmp_path):
    initial, remaining = tmp_path / "initial", tmp_path / "remaining"
    remaining.mkdir()
    day = "2026-04-22"
    root = initial / "daily_supports" / f"date={day}"
    _, source = write_source(root / "f40_sources")
    manifest = {"date": day, "business_revision": "source", "universe_hash": "u",
        "expected_stock_days": 1, "no_evidence_codes": [], "sources": [source]}
    manifest["archive"] = archive_f40_sources(root / "f40_sources", root / "facts.tar", [source])
    path = root / "f40_sources.json"
    path.write_text(json.dumps(manifest))
    (root / "receipt.json").write_text(json.dumps({"universe_hash": "u", "business_revision": "source",
        "f40_sources_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}))
    result = stages.calibrate_f40_stages(output_root=initial, dates=[day],
        revision="source", dates_sha256="dates", workers=1)
    (remaining / "f40_stages" / "cost").mkdir(parents=True)
    shutil.move(initial / "f40_stages" / "cost" / f"date={day}",
                remaining / "f40_stages" / "cost" / f"date={day}")
    return initial, remaining, day, path, manifest, result


def test_resume_reuses_stages_and_prepared_facts_from_multiple_immutable_roots(completed_sources, tmp_path, monkeypatch):
    initial, remaining, day, source_path, source, expected = completed_sources
    def recomputation(task):
        raise AssertionError("completed stock stages must be reused")
    monkeypatch.setattr(stages, "_collect_f40_stage_with_resources", recomputation)
    output = tmp_path / "resumed"
    actual = stages.calibrate_f40_stages(output_root=output, dates=[day], revision="resumed",
        dates_sha256="dates", workers=1, source_root=initial,
        reuse_root=initial, reuse_roots=(remaining,))
    assert actual["parameters"] == expected["parameters"]
    assert actual["theta40_L"] == expected["theta40_L"]
    assert actual["stages"] == expected["stages"]
    assert actual["immutable_reuse_roots"] == [str(remaining.resolve()), str(initial.resolve())]
    for stage in ("episode", "anchor", "cost", "match_1"):
        reuse = json.loads((output / "f40_reuse" / f"{stage}-{day}.json").read_text())
        owner = remaining if stage == "cost" else initial
        assert Path(reuse["receipt"]).is_relative_to(owner)
        assert not (output / "f40_stages" / stage / f"date={day}" / "supports.npz").exists()
    parameters = StructuralCalibrationParameters(**expected["stages"][1]["input_parameters"])
    prepared_path, manifest = stages._prepared_day(output, day, source_path, source, parameters,
        None, output / "progress.json", reuse_root=initial, reuse_roots=(remaining,))
    assert prepared_path.is_relative_to(initial)
    assert manifest["archive"]["sha256"] == json.loads((output / "f40_reuse" / f"episodes-{day}.json").read_text())["archive_sha256"]


@pytest.mark.parametrize("tamper", ("identity", "supports", "audit"))
def test_resume_rejects_changed_stage_before_fallback(completed_sources, tmp_path, tamper):
    initial, remaining, day, source_path, source, result = completed_sources
    cost = remaining / "f40_stages" / "cost" / f"date={day}"
    if tamper == "identity":
        receipt = json.loads((cost / "receipt.json").read_text())
        receipt["identity_sha256"] = "0" * 64
        (cost / "receipt.json").write_text(json.dumps(receipt))
    else:
        target = cost / ("supports.npz" if tamper == "supports" else "stock_audit.jsonl")
        with target.open("ab") as handle:
            handle.write(b"changed")
    parameters = StructuralCalibrationParameters(**result["stages"][2]["input_parameters"])
    with pytest.raises(ValueError, match="immutable F40 stage failed validation"):
        stages._day_stage(root=tmp_path / "resumed", day=day, source_path=source_path, source=source,
            stage="cost", parameters=parameters, theta_length=1., pool=None,
            progress_path=tmp_path / "progress.json", reuse_root=initial, reuse_roots=(remaining,))


@pytest.mark.parametrize("output", ("same", "inside", "contains"))
def test_resume_output_cannot_overlap_any_immutable_source(tmp_path, output):
    prior = tmp_path / "prior"
    prior.mkdir()
    root = {"same": prior, "inside": prior / "new", "contains": tmp_path}[output]
    with pytest.raises(ValueError, match="outside its immutable source"):
        stages.calibrate_f40_stages(output_root=root, dates=["2026-04-22"], revision="rev",
            dates_sha256="dates", reuse_roots=(prior,))


def test_selected_date_cli_keeps_completed_days_and_additional_f40_sources_separate():
    args = selected.parse_args(["--config", "config.yaml", "--dates-file", "dates.txt",
        "--expected-dates-sha256", "1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1", "--expected-date-count", "601", "--output-root", "out",
        "--scratch-root", "scratch", "--expected-revision", "rev", "--progress-path", "progress.json",
        "--mode", "selected-date-calibration", "--reuse-completed-root", "initial",
        "--reuse-f40-root", "remaining", "--reuse-f40-root", "more"])
    assert args.reuse_completed_root == Path("initial")
    assert args.reuse_f40_root == [Path("remaining"), Path("more")]
