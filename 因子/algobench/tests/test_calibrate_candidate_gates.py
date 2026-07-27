from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import pandas as pd

from test_formal_candidate_gate_calibration import candidate_fixture


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "calibrate_candidate_gates.py"
STUDY = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_feasibility_2026q2_v2.yaml"
)


def _load_script():
    spec = importlib.util.spec_from_file_location("calibrate_candidate_gates", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_cli_writes_matrix_summary_and_report_without_label_options(tmp_path, capsys):
    script = _load_script()
    candidate_root = tmp_path / "candidates"
    candidate_root.mkdir()
    candidate_fixture().to_parquet(candidate_root / "components.parquet", index=False)
    label_root = tmp_path / "labels"
    label_root.mkdir()
    pd.DataFrame({"forward_return": [0.01]}).to_parquet(
        label_root / "labels.parquet", index=False
    )
    output_root = tmp_path / "output"
    matrix = tmp_path / "matrix.parquet"
    summary = tmp_path / "summary.json"
    report = tmp_path / "report.md"

    assert script.main(
        [
            "--study-config",
            str(STUDY),
            "--candidate-root",
            str(candidate_root),
            "--output-root",
            str(output_root),
            "--matrix-output",
            str(matrix),
            "--json-output",
            str(summary),
            "--report-output",
            str(report),
            "--workers",
            "1",
        ]
    ) == 0

    stdout = json.loads(capsys.readouterr().out)
    payload = json.loads(summary.read_text(encoding="utf-8"))
    assert stdout["status"] == "complete"
    assert len(pd.read_parquet(matrix)) == 36
    assert payload["return_labels_read"] is False
    assert payload["placebo_read"] is False
    assert payload["study_id"] == "formal_logic_intraday_feasibility_2026q2_v2"
    report_text = report.read_text(encoding="utf-8")
    assert "6×6 matrix" in report_text
    assert "explicit user approval is still required" in report_text
    assert label_root.joinpath("labels.parquet").is_file()


def test_cli_surface_has_no_label_return_or_evaluation_period_arguments():
    parser = _load_script().build_parser()
    destinations = {action.dest for action in parser._actions}

    assert {
        "study_config",
        "candidate_root",
        "selection_dates",
        "stability_dates",
        "quantity_grid",
        "price_grid",
        "output_root",
        "report_output",
        "matrix_output",
        "json_output",
        "workers",
    }.issubset(destinations)
    assert not destinations.intersection(
        {"label", "labels", "return", "returns", "evaluation_start", "evaluation_end"}
    )
