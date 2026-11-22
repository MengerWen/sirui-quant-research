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
