from __future__ import annotations

import pandas as pd
import pytest

from algobench.three_second_gate_audit import (
    build_three_second_gate_audit_sql,
    parse_three_second_gate_audit_rows,
)


def test_sql_is_read_only_and_free_of_outcome_data() -> None:
    sql = build_three_second_gate_audit_sql("2026-03-23", ("000001", "300750"))
    lowered = sql.lower()
    assert "from `order`" in lowered
    assert "from cancel" in lowered
    assert "from trade" not in lowered
    assert "return" not in lowered
    assert "label" not in lowered
    assert "insert" not in lowered
    assert "update" not in lowered
    assert "delete" not in lowered
    assert "milliseconds_add" in lowered
    assert "ntile(5)" in lowered


def test_sql_rejects_non_szse_or_invalid_identity() -> None:
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        build_three_second_gate_audit_sql("20260323", ("000001",))
    with pytest.raises(ValueError, match="SZSE"):
        build_three_second_gate_audit_sql("2026-03-23", ("600000",))


def test_parser_reconciles_actual_and_null_anchors() -> None:
    # 22 columns: identity 4 + summary values 18.
    summary_values = [10, 9, 2, 3, 4, 5, 6, 7, 8, 9, 9, 1, 1, 1, 1, 2, 2, 1, 2]
    rows = []
    for kind in (1, 2, 3, 4):
        values = summary_values.copy()
        if kind != 1:
            values[-4:] = [0, 0, 0, 0]
        rows.append("\t".join(map(str, ["summary", kind, 1, "000001", *values])))
        rows.append("\t".join(map(str, ["hist", kind, 0, "", 0, 2, *([0] * 17)])))
    parsed = parse_three_second_gate_audit_rows("2026-03-23", "\n".join(rows))
    assert isinstance(parsed.summary, pd.DataFrame)
    assert parsed.summary["anchor_count"].sum() == 40
    assert parsed.histogram["count"].sum() == 8


def test_parser_rejects_anchor_nonconservation() -> None:
    values = [10, 9, 2, 3, 4, 5, 6, 7, 8, 9, 9, 1, 1, 1, 1, 2, 2, 1, 2]
    rows = []
    for kind in (1, 2, 3, 4):
        current = values.copy()
        current[0] += int(kind == 4)
        if kind != 1:
            current[-4:] = [0, 0, 0, 0]
        rows.append("\t".join(map(str, ["summary", kind, 1, "000001", *current])))
        rows.append("\t".join(map(str, ["hist", kind, 0, "", 0, 2, *([0] * 17)])))
    with pytest.raises(ValueError, match="not conserved"):
        parse_three_second_gate_audit_rows("2026-03-23", "\n".join(rows))
