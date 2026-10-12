"""Full-field raw L1 daily bars using the existing bounded reference gateway."""
from __future__ import annotations

import hashlib
import json
import re

from .anchors import l1_io


def daily_code_ranges(codes):
    codes = tuple(sorted(codes))
    if not codes or len(codes) != len(set(codes)) or any(not re.fullmatch(r"[03]\d{5}", c) for c in codes):
        raise ValueError("quote collection requires unique XSHE equity codes")
    ranges, index, width = [], 0, 80
    while index < len(codes):
        page = codes[index:index + width]
        for position in range(1, len(page)):
            if int(page[position]) - int(page[position - 1]) > 1000:
                page = page[:position]
                break
        ranges.append((page[0], page[-1]))
        index += len(page)
        # daily_bar has one row per instrument/date, unlike the event tables.
        width = 512
    return tuple(ranges)


def read_daily_bars(day, codes, *, reader=None):
    rows = []
    frame = l1_io.fetch_l1_day("daily_bar", day=day, exchange="XSHE", ranges=daily_code_ranges(codes),
                             reader=reader or l1_io.read_l1_day_page, telemetry=rows.append)
    codes = set(codes)
    keep = frame.order_book_id.astype(str).str.endswith(".XSHE") & frame.order_book_id.astype(str).str.split(".").str[0].isin(codes)
    frame = frame.loc[keep].reset_index(drop=True)
    return frame, dict(date=day, policy="single-date-code-range-v1", fields=list(l1_io.DAY_TABLE_COLUMNS["daily_bar"]),
        queries=rows, query_identity_sha256=hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest())
