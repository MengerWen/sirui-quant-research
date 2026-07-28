from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "record_intraday_evaluation_stage.py"


def _base(tmp_path: Path) -> list[str]:
    inputs = []
    for name in ("study.yaml", "evaluation.yaml", "registry.yaml"):
        path = tmp_path / name
        path.write_text(f"name: {name}\n", encoding="utf-8")
        inputs.append(path)
    frozen = tmp_path / "frozen"
    frozen.mkdir()
    (frozen / "parameters.yaml").write_text(
        "schema_version: test\n",
        encoding="utf-8",
    )
    guard = tmp_path / "guard.pointer"
    return [
        "--ledger",
        str(tmp_path / "stages.json"),
        "--business-revision",
        "1" * 40,
        "--study-config",
        str(inputs[0]),
        "--evaluation-config",
        str(inputs[1]),
        "--registry",
        str(inputs[2]),
        "--frozen-parameters-root",
        str(frozen),
        "--guard-pointer",
        str(guard),
    ]


def _run(*args: str, check: bool = True):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=REPO_ROOT,
        check=check,
        capture_output=True,
        text=True,
    )


def test_stage_ledger_requires_order_and_records_output_hash(
    tmp_path: Path,
) -> None:
    base = _base(tmp_path)
    output = tmp_path / "output"
    output.mkdir()
    (output / "panel.json").write_text("{}", encoding="utf-8")

    _run(
        "--event",
        "begin",
        "--stage",
        "panel_labels",
        *base,
    )
    _run(
        "--event",
        "end",
        "--stage",
        "panel_labels",
        *base,
        "--output-root",
        str(output),
        "--include-glob",
        "panel.json",
        "--exit-code",
        "0",
    )

    ledger = json.loads(
        (tmp_path / "stages.json").read_text(encoding="utf-8")
    )
    record = ledger["stages"]["panel_labels"]
    assert record["status"] == "completed"
    assert len(record["output_manifest_sha256"]) == 64
    assert record["output_inventory"][0]["relative_path"] == "panel.json"


def test_stage_ledger_rejects_skipping_panel(tmp_path: Path) -> None:
    completed = _run(
        "--event",
        "begin",
        "--stage",
        "factor_evaluation",
        *_base(tmp_path),
        check=False,
    )

    assert completed.returncode != 0
    assert not (tmp_path / "stages.json").exists()
