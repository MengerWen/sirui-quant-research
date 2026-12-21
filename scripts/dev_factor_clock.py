"""Development-only diagnostic of SZSE opening information through the trading day."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from time import perf_counter

for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[var] = "1"

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from scipy.stats import rankdata

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from research.eval_os.evaluate import statistics

START, END = "2024-07-01", "2025-09-30"
SOURCE = Path("E:/MG/_TaskRuntime/sirui/master-plan-ops/phase2-axis1-plateau")
SLICE = Path("D:/DevCache/tmp/sirui/v4-dev308-slice")
RECEIPT = "61a3858a33423e28309d4ad5112401fca3a4cc73210424d66579c99efed03976"
MINUTES = "rq1m-full-20261031-r01"
CLOCK = np.r_[571:691, 781:901]
NAMES = ("gap", "path", "combined")
ENDS = ("3m", "15m", "1455")


def check(ok, message):
    if not ok:
        raise ValueError(message)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def panel(stem, columns):
    index = SLICE / "schema_and_hashes.json"
    check(sha(index) == RECEIPT, "slice identity")
    p = SLICE / (stem + ".parquet")
    check(sha(p) == json.loads(index.read_text(encoding="utf8"))[p.name]["sha256"], stem)
    a = pq.ParquetFile(p).read(columns=["date", "code", *columns]).to_pandas()
    check(len(a) == 879217 and a.date.nunique() == 308 and
          a.date.min() == START and a.date.max() == END, "development calendar")
    return a.set_index(["date", "code"], verify_integrity=True).sort_index()


def minute_inputs(dates):
    receipt = SOURCE / "receipts" / (MINUTES + "-manifest.json")
    records = json.loads(receipt.read_text(encoding="utf8"))["files"]
    by_date = {d: {} for d in dates}
    for r in records:
        p = Path(r["path"])
        if p.stem in by_date and r["path"].startswith("stocks/XSHE/"):
            check(len(p.parts) == 4 and p.suffix == ".parquet" and p.parent.name.isdigit(),
                  "minute path")
            by_date[p.stem][p.parent.name] = r
    check(all(set(v) == {f"{i:03}" for i in range(12)} for v in by_date.values()), "buckets")
    return by_date, sha(receipt)


def minute_matrix(day, buckets, *, with_amount=False):
    check(START <= day <= END, "development only")
    codes, data, amounts = [], [], []
    for r in buckets.values():
        p = SOURCE / "cache/minutes" / MINUTES / r["path"]
        check(p.stem == day, "wrong session")
        buf = p.read_bytes()
        check(hashlib.sha256(buf).hexdigest() == r["sha256"], str(p))
        fields = ["rq_code", "timestamp", "open", "close", "volume"]
        if with_amount:
            fields.append("total_turnover")
        t = pq.ParquetFile(pa.BufferReader(buf)).read(columns=fields, use_threads=False)
        if with_amount:
            amounts.append(t["total_turnover"].to_numpy().reshape(-1, 240))
        check(len(t) == r["rows"] and len(t) % 240 == 0, "incomplete minute file")
        ts = t["timestamp"].to_numpy().reshape(-1, 240)
        check(np.all(ts == np.datetime64(day) + CLOCK.astype("timedelta64[m]")), "minute grid")
        ids = t["rq_code"].combine_chunks().dictionary_encode()
        keys = ids.indices.to_numpy().reshape(-1, 240)
        check(np.all(keys == keys[:, :1]), "stock order")
        codes.extend(ids.dictionary.take(keys[:, 0]).to_pylist())
        op, px, vol = (t[k].to_numpy().reshape(-1, 240) for k in ("open", "close", "volume"))
        data.append((op[:, 0], np.where((vol > 0) & (px > 0), px, np.nan)))
    check(len(codes) == len(set(codes)) and all(c.endswith(".XSHE") for c in codes), "ids")
    result = ([c[:-5] for c in codes], np.concatenate([v[0] for v in data]),
              np.vstack([v[1] for v in data]).T)
    return (*result, np.vstack(amounts).T) if with_amount else result


def clock_grid():
    # Decision minutes include 13:00. The last fully elapsed minute there ends at 11:30.
    t = np.r_[572:690, 780:897]
    enter = CLOCK.searchsorted(t, side="right")
    known = CLOCK.searchsorted(t, side="left") - 1
    close = int(CLOCK.searchsorted(895))
    end = np.stack([enter + 3, enter + 15, np.full_like(enter, close)])
    return t, known, enter, np.where((end < 237) & (end > enter), end, -1)


def signals(prev, op, px, known):
    with np.errstate(invalid="ignore", divide="ignore"):
        ok = (prev > 0) & (op > 0) & np.isfinite(prev) & np.isfinite(op)
        gap = np.where(ok, op / prev, np.nan)
        path = np.where(ok, px[known] / op, np.nan)
        total = np.where(ok, px[known] / prev, np.nan)
    return gap[None, :], path, total


def scan_day(args):
    day, buckets, ref = args
    ids, op, px = minute_matrix(day, buckets)
    check(set(ids) == set(ref.index[ref.minute_rows.eq(240)]), "coverage")
    ref = ref.loc[ids]
    t, known, enter, end = clock_grid()
    out = np.full((len(t), 3, 3, 5), np.nan)
    for j, x in enumerate(signals(ref.prev_close.to_numpy(), op, px, known)):
        rank = rankdata(x, axis=1, nan_policy="omit")
        n = np.isfinite(rank).sum(axis=1, keepdims=True)
        # Equal values always stay on the same side of each cut.
        long = rank <= (0.1 * n + 0.5)
        short = rank >= (0.9 * n + 0.5)
        for k, stop in enumerate(end):
            take = stop >= 0
            ret = 1e4 * (px[stop[take]] / px[enter[take]] - 1)
            sides = []
            for group in (long, short):
                g = np.broadcast_to(group, (len(t), len(ids)))[take]
                good = g & np.isfinite(ret)
                cnt = good.sum(axis=1)
                # Extreme days can have a limit-price tie spanning the entire tail.
                avg = np.divide(np.where(good, ret, 0.).sum(axis=1), cnt,
                                out=np.full(cnt.shape, np.nan), where=cnt > 0)
                sides.append((avg, cnt, g.sum(axis=1)))
            a, b = sides
            out[take, j, k] = np.column_stack((a[0] - b[0], a[1], b[1], a[2], b[2]))
    return out, len(ids)


def run_clock(out, pilot):
    from concurrent.futures import ThreadPoolExecutor
    import psutil

    start = perf_counter()
    pa.set_cpu_count(3)
    ref = panel("reference_panel_dev308", ["prev_close", "minute_rows"])
    dates = list(ref.index.levels[0])
    buckets, receipt = minute_inputs(dates)
    if pilot:
        dates = [START, "2024-10-08", END]
    t, _, _, end = clock_grid()
    proc = psutil.Process()
    jobs = [(d, buckets[d], ref.loc[d]) for d in dates]
    with ThreadPoolExecutor(max_workers=3) as pool:
        obs = []
        for i, result in enumerate(pool.map(scan_day, jobs), 1):
            obs.append(result)
            if i % 50 == 0 or i == len(jobs):
                print(i, round(perf_counter() - start, 2), proc.memory_info().peak_wset, flush=True)
    values = np.stack([o[0] for o in obs])
    counts = sum(o[1] for o in obs)
    check(pilot or counts == 876723, "stock days")
    rows = []
    for i, j, k in np.ndindex(values.shape[1:4]):
        if end[k, i] < 0:
            continue
        a = values[:, i, j, k]
        stat = statistics(a[:, 0])
        rows.append(dict(time=f"{t[i]//60:02}:{t[i]%60:02}", signal=NAMES[j],
                         horizon=ENDS[k], days=stat["n"], spread_bp=stat["mean"],
                         hac_se=stat["hac_se"], observed=int(a[:, 1:3].sum()),
                         selected=int(a[:, 3:5].sum())))
    print("coordinates", len(rows), "stock days", counts, "elapsed", perf_counter()-start)
    if not pilot:
        out.mkdir(parents=True, exist_ok=True)
        with (out / "clock.csv").open("x", encoding="utf8", newline="") as f:
            pd.DataFrame(rows).to_csv(f, index=False)
        with (out / "clock.npz").open("xb") as f:
            np.savez_compressed(f, values=values, dates=dates, minutes=t, receipt=receipt,
                                signals=NAMES, horizons=ENDS)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--pilot", action="store_true")
    args = parser.parse_args()
    run_clock(args.output, args.pilot)
