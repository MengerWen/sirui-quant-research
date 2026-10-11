import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import validate_open5m_exact_date_quantiles as validation
from algobench.formal_f40_stages import file_sha256


@pytest.mark.parametrize("tamper", (None, "supports", "audit"))
def test_existing_support_validation_binds_files_and_keeps_all_boundary_bits(tmp_path, tamper):
    paths = []
    for index in range(3):
        root = tmp_path / str(index)
        root.mkdir()
        values = np.arange(501, dtype=np.float64) * 3 + index
        weights = np.exp2(np.linspace(-40., 0., len(values)))
        np.savez(root / "supports.npz", lambda40_values=values, lambda40_weights=weights)
        (root / "stock_audit.jsonl").write_text('{}\n')
        receipt = {"stage": "cost", "support_sha256": file_sha256(root / "supports.npz"),
            "audit_sha256": file_sha256(root / "stock_audit.jsonl"), "eligible": {"lambda40": len(values)}}
        (root / "receipt.json").write_text(json.dumps(receipt))
        paths.append(root / "receipt.json")
    if tamper:
        target = paths[0].parent / ("supports.npz" if tamper == "supports" else "stock_audit.jsonl")
        with target.open("ab") as handle:
            handle.write(b"changed")
        with pytest.raises(ValueError, match="failed validation"):
            validation.run(SimpleNamespace(receipt=paths, stream_count=17,
                expected_revision="rev", output=tmp_path / "result.json"))
        return
    assert validation.run(SimpleNamespace(receipt=paths, stream_count=17,
        expected_revision="rev", output=tmp_path / "result.json")) == 0
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["passed"]
    assert result["real_complete_date_supports"]["stream_count"] == 3
    stress = result["algorithm_partition_stress"]
    assert stress["stream_count"] == 17
    assert stress["support_value_count"] == 1503
    assert len(stress["progress"]) == 3
    assert stress["input_array_bytes"] + stress["workspace_array_bytes"] < stress["reference_array_admission_bytes"]
