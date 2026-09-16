from types import SimpleNamespace

import pytest

from snapshot.io import DorisQueryError, make_query_spec
from snapshot.resource_counts import build_count_sql, count_rows_by_code


def test_counts_preserve_formal_universe_and_initialization_interval(monkeypatch):
    spec = make_query_spec("2026-01-13", "order", ["000001", "002195"],
        data_time_upper_bound="2026-01-13 09:35:00")
    sql = build_count_sql(spec)
    assert "SELECT code, COUNT(*)\nFROM `order`" in sql
    assert "date = '2026-01-13'" in sql
    assert "data_time < '2026-01-13 09:35:00'" in sql
    assert "code IN ('000001', '002195')" in sql
    assert "GROUP BY code\nORDER BY code;" in sql
    def run(command, **kwargs):
        assert "--login-path=l2" in command
        assert kwargs["input"] == sql
        return SimpleNamespace(returncode=0, stdout="000001\t12\n002195\t947738\n", stderr="")
    monkeypatch.setattr("snapshot.resource_counts.subprocess.run", run)
    assert count_rows_by_code(spec) == {"000001": 12, "002195": 947738}


@pytest.mark.parametrize("output", ["000001\t-1\n", "000001\t1.5\n", "000001\t1\n000001\t2\n",
    "002195\t1\n", "NULL\t2\n", "code\tcount\n"])
def test_counts_reject_unusable_resource_inventory(monkeypatch, output):
    monkeypatch.setattr("snapshot.resource_counts.subprocess.run", lambda *a, **k:
        SimpleNamespace(returncode=0, stdout=output, stderr=""))
    with pytest.raises(DorisQueryError):
        count_rows_by_code(make_query_spec("2026-01-13", "trade", ["000001"]))


def test_count_query_rejects_invalid_spec():
    with pytest.raises(TypeError):
        build_count_sql("SELECT code FROM order")
