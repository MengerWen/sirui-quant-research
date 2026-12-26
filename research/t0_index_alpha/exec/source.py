"""Read only the trailer and metadata until the single-day bounds are proven."""
import hashlib

import pyarrow as pa
import pyarrow.parquet as pq


class PinnedSource:
    def __init__(self, client):
        self.client = client

    def head(self, key):
        return self.client.head(key)

    def read_range(self, key, first, last, etag, size):
        client = self.client
        data, headers = client._call(
            client._raw_request, "GET", client._ctrl.object_path(key),
            headers={"if-match": etag, "range": f"bytes={first}-{last}"},
            max_bytes=last-first+1,
        )
        if (headers.get("Content-Range") != f"bytes {first}-{last}/{size}"
                or headers.get("ETag") != etag):
            raise ValueError("unverified version or range")
        return data


def read_day(s3, key, day):
    import datetime as dt

    if not ("2024-01-02" <= day <= "2025-09-30" and dt.date.fromisoformat(day).isoformat() == day
            and key.endswith("/" + day + ".parquet")):
        raise ValueError("day outside development or wrong partition")
    head = s3.head(key)
    if not head or not head.get("etag") or not 12 < head["bytes"] <= 256 * 1024**2:
        raise ValueError("absent or unversioned partition")
    size = head["bytes"]

    def read(start, end):
        data = s3.read_range(key, start, end-1, head["etag"], size)
        if len(data) != end-start:
            raise ValueError("incomplete range")
        return data

    trailer = read(size-8, size)
    length = int.from_bytes(trailer[:4], "little")
    if trailer[4:] != b"PAR1" or not 0 < length <= min(size-12, 8 * 1024**2):
        raise ValueError("invalid footer")
    offset = size-8-length
    tail = read(offset, size-8) + trailer
    meta = pq.read_metadata(pa.BufferReader(b"PAR1" + tail))
    if not meta.num_row_groups or meta.schema.names.count("date") != 1:
        raise ValueError("unproved day")
    col = meta.schema.names.index("date")
    for i in range(meta.num_row_groups):
        rg = meta.row_group(i)
        field = rg.column(col)
        stats = field.statistics
        if (not rg.num_rows or field.path_in_schema != "date" or stats is None
                or not stats.has_min_max or stats.null_count != 0 or stats.num_values != rg.num_rows
                or str(stats.min) != day or str(stats.max) != day):
            raise ValueError("unproved or mixed day")
    raw = read(0, offset) + tail
    if raw[:4] != b"PAR1" or head != s3.head(key):
        raise ValueError("source changed")
    return raw, dict(head, sha256=hashlib.sha256(raw).hexdigest(),
                     footer_sha256=hashlib.sha256(tail).hexdigest())
