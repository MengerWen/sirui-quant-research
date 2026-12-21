"""复原深市 D4b 开发期分数和 19 日容量预热，用于连续账户对照。"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import argparse
import json
import struct

import numpy as np
import pandas as pd
import pyarrow as pa

import prepare_sz as p
from n1_prepare import require
from prepare_scores import sha

ARCHIVE = "published/d4b-344-b0-predictions-20261207/"
D4B = {"morning": "fcbd1e3d5b376183b0091f0171943663de53b8c2dcb35654126566ebc373f84d",
       "close": "448a48bfb20380ee6622f540167976527bbb2aec2bdea825832bfbf0ab510189"}
WARM = "9eaedd10c18e0c2693a0879724b5536df96d83da4b8c116da9a905447ba4c054"


def archive(root):
    ledger = p.doc(ARCHIVE+"_ledger.json", "d5afa756b040db1a7c1b865d2497b3d3053639c418d921d01535ef53e76dbbe5")
    require(ledger["sealed"] and ledger["objects"] == 5, "archive")
    p.fetch(ARCHIVE+"_keys.jsonl.gz", "2400d8890c07d04650c849098a5292c7e440cf57cfe6b631d20fc98070ba128f")
    receipts = p.doc(ARCHIVE+"validation.json", "29bbeb81f68b2a9f752efe98a81b82d8d973c9919f5d6e8c3b35f0ae95796308")
    require({r["channel"]: r["sha256"] for r in receipts} == D4B, "validation")
    for suffix, pins in [("b0", p.SCORE_PINS), ("d4b-d-aware", D4B)]:
        for ch, digest in pins.items():
            name = f"{ch}-{suffix}.parquet"
            (root/name).write_bytes(p.fetch(ARCHIVE+name, digest))


def scores(root, work, dates, codes):
    frames = []
    for ch, pin in D4B.items():
        def read(suffix, digest):
            return p.bounded(root/f"{ch}-{suffix}.parquet", ["date", "code", "score"], digest)
        a = read("d4b-d-aware", pin)
        b = read("b0", p.SCORE_PINS[ch])
        require(len(a) == 876572 and a[["date", "code"]].equals(b[["date", "code"]])
                and a.score.isna().equals(b.score.isna()), "prediction keys and mask")
        frame = p.native(a, dates, codes, venue="XSHE", channel=ch)
        require(len(frame) == 875935, "prediction coverage")
        frames.append(frame)
    out = work/"d4b.scores"
    pd.concat(frames, ignore_index=True).sort_values(["date", "market", "code", "channel"]).to_csv(
        out, index=False, header=False, sep=" ", float_format="%.17g")
    return sha(out)


def warmup(work, codes):
    calendar = p.doc(p.QUOTE+"collection.json", "75d55670c8f2feaea7e0a1f9a8b3b3df6deb96c7beb6b200bba9bc58e39941e5")
    dates = [d for d in calendar["dates"] if "2024-06-01" <= d < p.FIRST]
    require(len(dates) == 19 and dates == sorted(set(dates)), "June calendar")
    records = {}
    for run, pin in p.PINS.items():
        m = p.doc(p.MINUTE+run+"/manifest.json", pin)
        require(m["complete"] and m["adjust_type"] == "none", "minutes")
        records[run] = {r["path"]: r for r in m["files"] if Path(r["path"]).stem in dates}

    def aligned(day):
        caps, _, exits, support, _, objects = p.minutes(day, pd.DataFrame(index=codes), records)
        require(objects == 12, "June shards")
        return np.column_stack([caps[:, 0], exits[:, 0], exits[:, 2], support[:, 0]]).astype("<f8")

    path = work/"capacity-warmup.bin"
    with ThreadPoolExecutor(max_workers=8) as pool, path.open("xb") as f:
        f.write(struct.pack("<II", len(dates), len(codes)))
        for date, rows in zip(dates, pool.map(aligned, dates), strict=True):
            f.write(date.encode("ascii"))
            f.write(rows.tobytes())
    require(sha(path) == WARM, "June native signature")


def prepare(root):
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    work = root/"work"
    root.mkdir()
    archive(root)
    p.main(work, root, 8, risk_flags=True)
    dates = (work/"calendar.txt").read_text().split()
    codes = pd.Index((work/"codes.txt").read_text().split())
    audit = json.loads((work/"prepare-audit.json").read_bytes())
    require(audit["ordered_keys_sha256"] == "4f4a99b22ef02b3f55435a30d6934609e003fa483af6ed40c896a58cb546264c"
            and audit["projected_rows"] == 879217 and len(codes) == 2912, "frozen axes")
    score_sha = scores(root, work, dates, codes)
    warmup(work, codes)
    risk = sha256()
    for date in dates:
        risk.update((work/"risk"/(date+".bin")).read_bytes())
    receipt = dict(d4b=D4B, b0=p.SCORE_PINS, score_sha256=score_sha, warmup_sha256=WARM,
                   risk_sha256=risk.hexdigest(), mixed_container_io_filtered=True)
    (root/"inputs.json").write_text(json.dumps(receipt, indent=2)+"\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    prepare(parser.parse_args().root)
