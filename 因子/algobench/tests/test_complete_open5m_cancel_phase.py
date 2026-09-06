from pathlib import Path
import json
import sys
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import complete_open5m_cancel_phase as completion


def test_reports_resume_verifies_inputs_and_preserves_evaluation_revision(tmp_path, monkeypatch):
    root = tmp_path
    (root / "evaluation").mkdir()
    (root / "labels").mkdir()
    (root / "completion/label_evaluation").mkdir(parents=True)
    label = root / "labels/day.parquet"
    label.write_bytes(b"verified-label")
    manifest = dict(dates=["2026-06-30"], revision="factor-revision", registry_hash="registry")
    evaluation = dict(manifest, status="complete", evaluation_revision="evaluation-revision",
        label_files=[dict(date="2026-06-30", path=str(label), sha256=completion.file_hash(label))])
    (root / "evaluation/evaluation_manifest.json").write_text(json.dumps(evaluation))
    (root / "labels/label_result.json").write_text(json.dumps(dict(status="complete", dates=manifest["dates"], wall_seconds=20)))
    (root / "completion/label_evaluation/formal.log").write_text("stage=evaluation status=complete wall=2.500s\n")
    monkeypatch.setattr(completion.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=""))
    verified = []
    monkeypatch.setattr(completion, "validate_day", verified.append)
    _, revision, stages = completion.reuse_evaluation(root, manifest)
    assert revision == "evaluation-revision"
    assert stages == dict(labels=20, evaluation=2.5)
    assert len(verified) == 1
    evidence = json.loads((root / "completion/evaluation_reuse.json").read_text())
    assert evidence["input_days_verified"] == 1
    label.write_bytes(b"changed-label")
    with pytest.raises(ValueError, match="input changed"):
        completion.reuse_evaluation(root, manifest)
    monkeypatch.setattr(completion.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout="changed.py"))
    with pytest.raises(ValueError, match="implementation changed"):
        completion.reuse_evaluation(root, manifest)
