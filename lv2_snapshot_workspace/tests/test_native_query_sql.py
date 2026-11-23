import json
import os
from pathlib import Path
import subprocess

import pytest

from snapshot import io
from snapshot.native_query_sql import query_library, render


def select_cli():
    filename = "doris_select.exe" if os.name == "nt" else "doris_select"
    default = Path(__file__).resolve().parents[2] / ".local-output/native/bin" / filename
    binary = Path(os.environ.get("SIRUI_QUERY_SQL_CLI", default))
    if not binary.is_file():
        pytest.skip("build the native Doris SQL executable")
    return binary


def test_native_gateway_matches_frozen_order_and_time_predicates():
    binary = select_cli()
    library = query_library()
    records, expected = [], []
    for day in ("2024-02-29", "2026-04-22"):
        for table, columns in io.TABLE_COLUMNS.items():
            for codes, priority, bounds in ((None, (), None), (("600000",), (), None),
                    (("000002", "000001", "000002"), ("000002", "000001"), None),
                    (("000002", "000001"), (), ("000001", "000003"))):
                for spans in ((), (io.DataTimeInterval(None, day+" 09:25:00"),
                                   io.DataTimeInterval(day+" 09:30:00",day+" 09:35:00"))):
                    for order_only in (False, True):
                        spec = io.make_query_spec(day, table, codes, priority_codes=priority, code_range=bounds,
                            columns=columns[::-1], data_time_intervals=spans, order_by_code_only=order_only)
                        reference = io._reference_select_sql(spec)
                        if library is not None:
                            assert render(library, spec) == reference
                        records.append(dict(date=day, table=table, codes=codes, priority_codes=priority,
                            columns=columns[::-1], code_range=bounds, order_by_code_only=order_only,
                            data_time_intervals=[vars(interval) for interval in spans]))
                        expected.append(reference)
    result = subprocess.run([binary], input="".join(json.dumps(row)+"\n" for row in records),
                            text=True, capture_output=True, check=True)
    assert [json.loads(line) for line in result.stdout.splitlines()] == expected


def test_native_snapshot_projection_uses_the_source_clock_and_explicit_range():
    record = dict(date="2024-02-29", table="snapshot", columns=["code", "data_time", "bid_price_1"],
                  codes=["600000", "600003"], code_range=["600000", "600004"],
                  data_time_intervals=[dict(start_inclusive="2024-02-29 09:30:00",
                                            end_exclusive="2024-02-29 09:35:00")])
    actual = subprocess.check_output([select_cli()], input=json.dumps(record) + "\n", text=True)
    assert json.loads(actual) == (
        "SELECT code, source_event_time, bid_price_1\n"
        "FROM snapshot\n"
        "WHERE date = '2024-02-29' AND ((source_event_time >= '2024-02-29 09:30:00' "
        "AND source_event_time < '2024-02-29 09:35:00')) AND code >= '600000' AND code <= '600004';"
    )


@pytest.mark.parametrize("change", [dict(code_range=None), dict(columns=[]), dict(columns=["not a column"])])
def test_native_snapshot_projection_requires_a_range_and_valid_column_names(change):
    record = dict(date="2024-02-29", table="snapshot", columns=["code", "source_event_time"],
                  codes=["600000"], code_range=["600000", "600004"])
    result = subprocess.run([select_cli()], input=json.dumps({**record, **change}) + "\n",
                            text=True, capture_output=True)
    assert result.returncode and result.stdout == ""


@pytest.mark.parametrize("date_column", ["date", "trade_date"])
def test_historical_snapshot_projection_matches_the_gateway(date_column):
    from snapshot.external_snapshot import external_gateway

    day = "2024-02-29"
    columns = ("code", "mdtime", "tradingphasecode")
    span = io.DataTimeInterval(day + " 09:30:00", day + " 09:35:00")
    with external_gateway(day, columns, history=True, date_column=date_column,
                          physical={"code": "nescsecurityid"}):
        spec = io.make_query_spec(day, "snapshot", ["600000", "600003"], columns=columns,
                                  code_range=("600000", "600004"), data_time_intervals=(span,))
        expected = io.build_select_sql(spec)
    record = dict(date=day, date_column=date_column, table="official_snapshot_history_raw",
                  columns=["nescsecurityid", "mdtime", "tradingphasecode"], code_range=spec.code_range,
                  start=span.start_inclusive, end=span.end_exclusive)
    actual = subprocess.check_output([select_cli()], input=json.dumps(record) + "\n", text=True)
    assert json.loads(actual) == expected == (
        f"SELECT `nescsecurityid`,`mdtime`,`tradingphasecode` FROM l2.official_snapshot_history_raw "
        f"WHERE `{date_column}` = '{day}' AND nescsecurityid >= '600000.SH' "
        "AND nescsecurityid <= '600004.SH' AND mdtime >= 93000000 AND mdtime < 93500000"
    )


def test_native_snapshot_event_clock_matches_reference_for_disjoint_ranges(monkeypatch):
    from snapshot import native_query_sql
    from snapshot.external_snapshot import external_gateway

    binary = select_cli()
    day = "2024-02-29"
    columns = ("code", "source_event_time", "source_time_basis", "run_id")
    rule_pairs = (("DISK_SZ_ORIGTIME_MILLISECONDS", "first_run", 8),
                  ("xtp_data_time;receiver_unavailable", "second-run", 0))
    rules = {f"{basis}|{run}": hours for basis, run, hours in rule_pairs}
    intervals = (io.DataTimeInterval(day + " 09:30:00", day + " 09:35:00"),
                 io.DataTimeInterval(day + " 17:25:00", day + " 17:26:00"))
    bounds = ("600000", "600010")
    with external_gateway(day, columns, history=False, date_column="date", physical={}, clock_rules=rules):
        spec = io.make_query_spec(day, "snapshot", ["600000", "600010"], columns=columns,
                                  code_range=bounds, data_time_intervals=intervals)
        actual = io.build_select_sql(spec)
        with monkeypatch.context() as context:
            context.setattr(native_query_sql, 'query_library', lambda: None)
            assert actual == io.build_select_sql(spec)
    record = dict(date=day, table="snapshot_event_time", columns=columns, code_range=bounds,
                  data_time_intervals=[vars(interval) for interval in intervals],
                  rules=[dict(basis=basis, run_id=run, shift_hours=hours) for basis, run, hours in rule_pairs])
    assert json.loads(subprocess.check_output([binary], input=json.dumps(record) + "\n", text=True)) == actual
    assert "source_event_time >= '2024-03-01 01:25:00'" in actual
    assert "source_event_time < '2024-02-29 17:26:00'" in actual
    assert "source_time_basis IS NULL OR run_id IS NULL" in actual


@pytest.mark.parametrize("change", [
    {"date": "2025-02-29"}, {"date": "0000-01-01"}, {"columns": ["price", "price"]},
    {"columns": ["bid_id"]}, {"codes": []}, {"codes": ["60000"]}, {"priority_codes": ["600001"]},
    {"code_range": ["600001", "600001"]}, {"data_time_upper_bound": "2024-02-29 24:00:00"},
    {"data_time_intervals": [{"start_inclusive": "2024-02-29 10:00:00", "end_exclusive": "2024-02-29 09:30:00"}]},
    {"order_by_code_only": "false"}, {"table": "unregistered_table"}, {"unregistered_field": True},
])
def test_standalone_renderer_rejects_unregistered_or_inconsistent_inputs(change):
    spec = dict(date="2024-02-29", table="order", codes=["600000"])
    result = subprocess.run([select_cli()], input=json.dumps({**spec, **change})+"\n",
                            text=True, capture_output=True)
    assert result.returncode and result.stdout == ""
