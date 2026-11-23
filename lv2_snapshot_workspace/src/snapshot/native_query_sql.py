"""Load the typed Doris query renderer used by the market-data gateway."""
import ctypes
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path


@lru_cache(maxsize=1)
def query_library():
    mode = os.environ.get("SIRUI_QUERY_SQL_ENGINE", "auto")
    if mode not in {"auto", "native", "python"}:
        raise ValueError("unknown query renderer")
    if mode == "python":
        return None
    workspace = Path(__file__).resolve().parents[2]
    filename = "doris_select.dll" if os.name == "nt" else "libdoris_select.so"
    explicit = os.environ.get("SIRUI_QUERY_SQL_LIBRARY")
    path = Path(explicit) if explicit else workspace.parent / ".local-output/native/bin" / filename
    if mode == "auto" and not explicit and not path.exists():
        return None
    library = ctypes.CDLL(str(path.resolve(strict=True)))
    for field, source in ((library.doris_sql_source, workspace / "native/doris_select.cpp"),
                          (library.doris_sql_json_source, workspace.parent / "third_party/nlohmann-json/json.hpp")):
        field.restype = ctypes.c_char_p
        if field() != hashlib.sha256(source.read_bytes()).hexdigest().encode("ascii"):
            raise ValueError("Doris query renderer differs from its source")
    library.doris_select.argtypes = (ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_int))
    library.doris_select.restype = ctypes.c_char_p
    return library


def render(library, spec):
    payload = dict(date=spec.date, table=spec.table, columns=spec.columns, codes=spec.codes,
        priority_codes=spec.priority_codes, code_range=spec.code_range, order_by_code_only=spec.order_by_code_only,
        data_time_intervals=[dict(start_inclusive=i.start_inclusive, end_exclusive=i.end_exclusive)
                             for i in spec.data_time_intervals])
    return _render_payload(library, payload)


def render_history_snapshot(library, spec, date_column, physical):
    interval = spec.data_time_intervals[0]
    return _render_payload(library, dict(table="official_snapshot_history_raw", date=spec.date, date_column=date_column,
        columns=[physical.get(column, column) for column in spec.columns], code_range=spec.code_range,
        start=interval.start_inclusive, end=interval.end_exclusive))


def render_snapshot_event_time(library, spec, clocks):
    return _render_payload(library, dict(table="snapshot_event_time", date=spec.date, columns=spec.columns,
        code_range=spec.code_range, data_time_intervals=[dict(start_inclusive=interval.start_inclusive,
            end_exclusive=interval.end_exclusive) for interval in spec.data_time_intervals],
        rules=[dict(basis=basis, run_id=run, shift_hours=int(hours)) for basis, run, hours in clocks]))


def _render_payload(library, payload):
    data = json.dumps(payload, separators=(",", ":")).encode("ascii")
    status = ctypes.c_int()
    result = library.doris_select(data, len(data), ctypes.byref(status))
    if result is None or status.value:
        raise ValueError(result.decode() if result else "native Doris query rendering failed")
    return result.decode("ascii")
