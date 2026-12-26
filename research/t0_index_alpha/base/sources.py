"""Read signed Dev objects or selected physical column chunks of pure Dev row groups."""

import json
import struct

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .ledger import DAYS, require, sha

FIRST, END = "2024-07-01", "2025-09-30"
PREFIX = "outputs/sirui/"
ARCHIVE = "published/d4b-344-b0-predictions-20261207/"
PINS = {
    "morning-b0.parquet": "e3da241dbb19bbf4eea66fd11ed7f283d6cfe2bfa78247ca86865ac68fd9714e",
    "morning-d4b-d-aware.parquet": "fcbd1e3d5b376183b0091f0171943663de53b8c2dcb35654126566ebc373f84d",
    "validation.json": "29bbeb81f68b2a9f752efe98a81b82d8d973c9919f5d6e8c3b35f0ae95796308",
}
ROSTER = "wangly-n05-p1-20261121/roster.parquet"
IM = "imported/wenjie/rqdata-futures-contracts/rq-futures-contracts-20261102-r01/daily.parquet"


def intervals(meta):
    col = meta.schema.names.index("date")
    for j in range(meta.num_row_groups):
        stat = meta.row_group(j).column(col).statistics
        require(stat and stat.has_min_max and stat.null_count == 0, "date statistics")
        yield str(stat.min), str(stat.max)


def dev_groups(meta, days):
    require(days and all(FIRST <= d <= END for d in days), "request outside Dev")
    found = []
    for j, (lo, hi) in enumerate(intervals(meta)):
        if any(lo <= d <= hi for d in days):
            require(FIRST <= lo <= hi <= END, "mixed date group")
            found.append(j)
    require(found, "missing date groups")
    return found


class Reader:
    def __init__(self, client):
        self.client = client
        self.sources = {}

    def head(self, name):
        key = PREFIX + name
        obj = self.client.head(key)
        require(obj and 0 < obj["bytes"] <= 256 << 20, "source bounds")
        require(
            self.sources.setdefault(name, obj)["etag"] == obj["etag"], "object changed"
        )
        return obj

    def part(self, obj, start, end):
        require(0 <= start < end <= obj["bytes"], "read boundary")
        chunks = []
        for a in range(start, end, 4 << 20):
            b = min(end, a + (4 << 20))
            block, headers = self.client.request(
                "GET",
                self.client.object_path(obj["key"]),
                headers={"range": f"bytes={a}-{b - 1}", "if-match": obj["etag"]},
            )
            require(
                len(block) == b - a
                and headers["ETag"] == obj["etag"]
                and headers["Content-Range"] == f"bytes {a}-{b - 1}/{obj['bytes']}",
                "range",
            )
            chunks.append(block)
        return b"".join(chunks)

    def signed(self, name, pin):
        obj = self.head(name)
        data = self.part(obj, 0, obj["bytes"])
        require(sha(data) == pin, "source digest")
        obj["sha256"] = pin
        return data

    def footer(self, name):
        obj = self.head(name)
        end = obj["bytes"]
        tail = self.part(obj, end - 8, end)
        n, magic = struct.unpack("<I4s", tail)
        require(magic == b"PAR1" and n <= 4 << 20, "parquet footer")
        trailer = self.part(obj, end - 8 - n, end - 8) + tail
        obj["footer_sha256"] = sha(trailer)
        return obj, trailer, pq.read_metadata(pa.BufferReader(b"PAR1" + trailer))

    def roster(self):
        obj, trailer, meta = self.footer(ROSTER)
        require(
            obj["etag"].strip('"') == "2548e3053317c1d71725957f76785122",
            "roster identity",
        )
        fields = ["date", "code", "csi2000"]
        groups = dev_groups(meta, DAYS)
        # Local sparse image keeps original offsets. No filesystem or Arrow range prefetch.
        image = bytearray(obj["bytes"])
        image[:4], image[-len(trailer) :] = b"PAR1", trailer
        for j in groups:
            for name in fields:
                chunk = meta.row_group(j).column(meta.schema.names.index(name))
                pos = (
                    chunk.dictionary_page_offset
                    if chunk.has_dictionary_page
                    else chunk.data_page_offset
                )
                stop = pos + chunk.total_compressed_size
                require(4 <= pos < stop <= len(image) - len(trailer), "chunk bounds")
                image[pos:stop] = self.part(obj, pos, stop)
        obj.update(groups=groups, columns=fields, sparse_sha256=sha(image))
        pf = pq.ParquetFile(pa.BufferReader(image))
        frame = pf.read_row_groups(
            groups, columns=fields, use_threads=False
        ).to_pandas()
        require(frame.date.between(FIRST, END).all(), "roster date")
        frame = frame.loc[frame.date.isin(DAYS)]
        require(
            set(frame.date) == set(DAYS)
            and not frame.duplicated(["date", "code"]).any()
            and frame.csi2000.notna().all(),
            "roster keys",
        )
        return frame.loc[frame.csi2000, ["date", "code"]]

    def daily(self):
        manifest = json.loads(
            self.signed(
                "factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs/manifest.json",
                "ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a",
            )
        )
        result = []
        for month in sorted({d[:7] for d in DAYS}):
            (rec,) = [item for item in manifest["files"] if item["month"] == month]
            key = rec["path"].removeprefix("/home/wangly/hdd-store/outputs/sirui/")
            require(".." not in key and not key.startswith("/"), "monthly path")
            _, _, meta = self.footer(key)
            require(
                all(lo[:7] == hi[:7] == month for lo, hi in intervals(meta)),
                "month fence",
            )
            data = self.signed(key, rec["sha256"])
            table = pq.read_table(
                pa.BufferReader(data),
                columns=["date", "code", "market", "de_listed_date", "prev_close"],
                filters=[("date", "in", list(DAYS))],
                use_threads=False,
            )
            frame = table.to_pandas()
            result.append(frame.loc[frame.market.eq("szse")])
        daily = pd.concat(result, ignore_index=True)
        require(
            set(daily.date) == set(DAYS)
            and not daily.duplicated(["date", "code"]).any(),
            "daily keys",
        )
        return daily

    def scores(self, name):
        key = ARCHIVE + name
        obj, _, meta = self.footer(key)
        require(
            meta.num_rows == 876572
            and all(FIRST <= lo <= hi <= END for lo, hi in intervals(meta)),
            "Dev forecast date fence",
        )
        data = self.signed(key, PINS[name])
        pf = pq.ParquetFile(pa.BufferReader(data))
        dates = (
            pf.read(columns=["date"], use_threads=False)["date"].unique().to_pylist()
        )
        require(
            len(dates) == 308 and min(dates) == FIRST and max(dates) == END,
            "OOF coverage",
        )
        obj.update(
            columns=meta.schema.names,
            days=len(dates),
            rows=meta.num_rows,
            calendar_sha256=sha(("\n".join(sorted(dates)) + "\n").encode()),
        )
        require(
            obj["calendar_sha256"]
            == "129ea9b7588bf3cd48d049655cad98b529903941df38d1ea0b99ea0e72efad94",
            "signed calendar",
        )
        table = pq.read_table(
            pa.BufferReader(data),
            columns=["date", "code", "score"],
            filters=[("date", "in", list(DAYS))],
            use_threads=False,
        )
        return table.to_pandas()


def pool(daily, members):
    keys = ["date", "code"]
    merged = members.merge(
        daily, on=keys, how="left", validate="one_to_one", indicator=True
    )
    require(merged["_merge"].eq("both").all(), "missing member")
    delist = merged.de_listed_date.fillna("")
    active = merged.loc[delist.eq("") | delist.ge(merged.date)].copy()
    active["weight"] = 1 / active.groupby("date")["code"].transform("size")
    require(
        set(active.date) == set(DAYS)
        and np.allclose(active.groupby("date").weight.sum(), 1),
        "historical member weights",
    )
    return active[keys + ["prev_close", "weight"]]
