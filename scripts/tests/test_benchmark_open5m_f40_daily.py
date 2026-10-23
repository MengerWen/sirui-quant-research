import json

import numpy as np
import pytest

from benchmark_open5m_f40_daily import verify_day_output
from calibrate_open5m_f40_stages import file_sha256
from algobench.formal_calibration_quantiles import WeightedSupportRun


def published_day(tmp_path):
    directory = tmp_path / "f40_stages/cost/date=2025-04-02"
    directory.mkdir(parents=True)
    support = WeightedSupportRun(np.array([0.5]), np.array([1.]), 1)
    np.savez(directory / "supports.npz", lambda40_values=support.values, lambda40_weights=support.weights)
    (directory / "stock_audit.jsonl").write_text('{"code":"000001"}\n')
    receipt = dict(support_sha256=file_sha256(directory / "supports.npz"),
                   audit_sha256=file_sha256(directory / "stock_audit.jsonl"),
                   eligible={"lambda40": 1}, completed_stocks=1)
    (directory / "receipt.json").write_text(json.dumps(receipt))
    return directory, support, receipt


def test_persistent_support_must_equal_returned_calculation(tmp_path):
    _, support, receipt = published_day(tmp_path)
    assert verify_day_output(tmp_path, "cost", "2025-04-02", {"lambda40": support}, receipt)[0]["code"] == "000001"
    other = WeightedSupportRun(np.array([0.6]), np.array([1.]), 1)
    with pytest.raises(ValueError, match="support values differ"):
        verify_day_output(tmp_path, "cost", "2025-04-02", {"lambda40": other}, receipt)


def test_persistent_support_corruption_is_rejected(tmp_path):
    directory, support, receipt = published_day(tmp_path)
    (directory / "supports.npz").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="hash differs"):
        verify_day_output(tmp_path, "cost", "2025-04-02", {"lambda40": support}, receipt)
