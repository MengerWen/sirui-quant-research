"""Read signed stock-day inputs from the account's local MinIO. No SQL or L2 replay."""

import argparse
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import time

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
from cleanup_wangly_s3 import Objects

LAST = "2026-10-30"
EVENT = "outputs/sirui/szse-full683-20261124/"
TRACK_D = "outputs/sirui/published/track-d-phase1-archive-20261204/szse/"
DAILY = "outputs/sirui/factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs/"
INDUSTRY = ("outputs/sirui/imported/wenjie/factor-candidates-reference/"
            "fc-batch1a-rq-20261102-r01/")
MINUTES = "outputs/sirui/imported/wenjie/rqdata-1m/"
SOURCES = {
    "rq1m-full-20261031-r01": "213a273157b8a35dbc218afc474958fb69e532d6d80a2c1536a8faf8509902ed",
    "rq1m-szse-signal-20261029-r01": "8db32c822a5b34dc7155fce94ed8ebda40eee6298bc83fe6b2d48debf8134d6f",
}
SPLITS = {
    "oof": ("2024-07-01", "2025-09-30", 308),
    "seen": ("2025-10-09", "2026-06-30", 176),
    "stress": ("2026-07-01", LAST, 82),
}
TIMES = (571, 572, 576, 577, 578, 690, 781, 782, 783, 784, 785, 786, 787, 810, 840, 897, 900)
WINDOWS = {"early": ("09:35", "09:37"), "prem": ("11:25", "11:30"), "noon": ("13:00", "13:05")}
METRICS = ["order", "trade", "cancel", "cancel_submit_1s"]
OBJECTS = Objects(timeout=45)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def get(key, digest=None):
    key = key.removeprefix("/home/wangly/hdd-store/")
    for attempt in range(3):
        try:
            with OBJECTS.request("GET", "/wangly/" + key) as response:
                raw = response.read()
            break
        except (TimeoutError, OSError):
            if attempt == 2:
                raise
            time.sleep(attempt + 1)
    if digest:
        require(sha256(raw).hexdigest() == digest, f"signed payload hash mismatch: {key}")
    return raw


def document(key, digest=None):
    return json.loads(get(key, digest))


def signed_table(prefix, row, columns):
    return pq.read_table(pa.BufferReader(get(prefix + row["path"], row["sha256"])),
                         columns=columns, use_threads=False)


def atomic_json(path, value):
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
                   encoding="utf-8")
    tmp.replace(path)


def metadata():
    track = document(TRACK_D + "index.json",
                     "a6fc89febec1fcd8b39eb2b066e8e9344f8cb9c6b44798d07eeaf05d7071775c")
    ledger = document(TRACK_D + "_ledger.json",
                      "45b0825afbd4ee9b4feb122c0a3f29085031531c5999ac7ebcc9ac4a36771ea0")
    complete = document(EVENT + "complete.json",
                        "97db72f73ff37f85aeeab4c0bbc5403b742c358b7e6f2c3555463d0359732cbb")
    require(ledger["sealed"] and len(track["catalog"]) == 25, "Track D identity")
    require(track["data_cutoff"] == LAST and track["dates"] == sorted(complete["accepted"]),
            "different research calendars")
    require(len(complete["cutoffs"]) == 88 and complete["metrics"] == METRICS, "cutoff grid")
    require(len(track["dates"]) == 683 and track["dates"][-1] == LAST, "calendar cutoff")
    passes = {}
    for name, (start, end, size) in SPLITS.items():
        for day in track["dates"]:
            if start <= day <= end:
                passes[day] = name
        require(sum(value == name for value in passes.values()) == size, f"{name} calendar")
    return track, ledger, complete, passes


def minute_sources():
    out = {}
    for run, digest in SOURCES.items():
        prefix = MINUTES + run + "/"
        info = document(prefix + "manifest.json", digest)
        require(info["complete"] and info["adjust_type"] == "none", run)
        out[run] = {row["path"]: row for row in info["files"]}
    primary = next(iter(SOURCES))
    row = out[primary]["coverage_index.json"]
    coverage = document(MINUTES + primary + "/" + row["path"], row["sha256"])
    index = {Path(row["path"]).stem: row for row in coverage["files"]}
    require(len(index) == 683 and max(index) == LAST, "minute calendar")
    return primary, out, index


def build_controls(calendar, passes):
    refs = document(DAILY + "manifest.json",
                    "ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a")
    first = calendar[calendar.index(min(passes)) - 21]
    fields = ["code", "date", "market", "close", "prev_close", "volume",
              "circulation_a", "total_turnover", "limit_up", "limit_down"]
    daily = []
    for row in refs["files"]:
        if not first[:7] <= row["month"] <= LAST[:7]:
            continue
        frame = signed_table("", row, fields).to_pandas()
        daily.append(frame.loc[frame.market.eq("szse") & frame.date.between(first, LAST)])
    tape = pd.concat(daily, ignore_index=True).set_index(["date", "code"], verify_integrity=True)
    days = [day for day in calendar if first <= day <= LAST]
    turnover = tape.total_turnover.unstack().reindex(days)
    valid_price = (tape.close > 0) & (tape.prev_close > 0) & (tape.volume > 0)
    returns = (tape.close / tape.prev_close - 1).where(valid_price).unstack().reindex(days)
    adv = turnover.where(turnover >= 0).rolling(20, min_periods=20).median().shift()
    vol = returns.rolling(20, min_periods=15).std().shift()
    cap = (tape.close * tape.circulation_a).where(valid_price & (tape.circulation_a > 0))
    cap = cap.unstack().reindex(days).shift()
    imf = document(INDUSTRY + "manifest.json",
                   "1abaae96ad2a2d604b84801a0468b77ceade80d0e4df2ce559534137ebdcc0db")
    snapshots = {row["snapshot_date"]: row for row in imf["files"]
                 if row["kind"] == "industry" and row["snapshot_date"] <= LAST}
    asof = {}
    for day, row in sorted(snapshots.items()):
        if day < first[:7] and day < "2024-05-01":
            continue
        f = signed_table(INDUSTRY, row, ["code", "industry_name", "mode", "classification_date"]).to_pandas()
        f["code"] = f.code.str[:6]
        f = f.loc[f.code.isin(turnover.columns) & f["mode"].eq("historical")
                  & f.classification_date.le(day)]
        asof[day] = f.set_index("code", verify_integrity=True).industry_name.dropna()
    all_names = sorted(set().union(*(set(row) for row in asof.values())))
    require(10 <= len(all_names) < 128, "unusable SW industry mapping")
    names = {name: i for i, name in enumerate(all_names, 1)}
    stamps = sorted(asof)
    controls = {}
    for day in passes:
        previous = days[days.index(day) - 1]
        stamp = stamps[bisect_right(stamps, previous) - 1]
        limits = tape.loc[day, ["limit_up", "limit_down"]]
        groups = asof[stamp].map(names).rename("industry")
        table = pd.concat([adv.loc[day].rename("adv"), vol.loc[day].rename("vol"),
                           cap.loc[day].rename("cap"), groups, limits], axis=1)
        controls[day] = (table, previous, stamp)
    return controls, names


def read_event(day, complete):
    signed = complete["accepted"][day]
    root = signed["root"].removeprefix("/home/wangly/hdd-store/") + "/"
    accepted = document(root + "accepted/" + day + ".json")
    for key in ("result_sha256", "science_sha256", "rows", "missing_with_l1"):
        require(accepted[key] == signed[key], f"{day} acceptance record {key}")
    raw = get(root + "daily/" + day + ".jsonl.zst", signed["result_sha256"])
    require(len(raw) == accepted["result_bytes"], f"{day} event length")
    unpacked = subprocess.check_output(["zstd", "-qdc"], input=raw, timeout=40)
    header, value = map(json.loads, unpacked.splitlines())
    require(header["cutoffs"] == complete["cutoffs"] and header["metrics"] == METRICS,
            f"{day} stock grid")
    require(day == value["date"] and len(value["stocks"]) == accepted["stocks"], f"{day} event rows")
    stocks = [r for r in value["stocks"] if r["status"] == "observed"]
    codes = [r["code"] for r in stocks]
    require(len(codes) == len(set(codes)) and len(codes) + accepted["missing"] == accepted["stocks"],
            f"{day} stock status")
    points = sorted({complete["cutoffs"].index(t) for pair in WINDOWS.values() for t in pair})
    counts = np.array([[r["counts"][i] for i in points] for r in stocks], dtype=np.int64)
    require(np.array_equal(counts.sum(axis=0), np.array(accepted["curve"])[points]),
            f"{day} stock sum and signed day curve differ")
    require(np.all(np.diff(counts, axis=1) >= 0), f"{day} nonmonotone count")
    result = {}
    for name, (a, b) in WINDOWS.items():
        i, j = (points.index(complete["cutoffs"].index(t)) for t in (a, b))
        result.update({f"{name}_{field}": (counts[:, j, k] - counts[:, i, k])
                       for k, field in enumerate(METRICS)})
    audit = {"stock_rows": accepted["stocks"], "observed": len(stocks),
             "missing_all_tables": accepted["missing"], "positive_l1_missing": len(accepted["missing_with_l1"]),
             "sha256": signed["result_sha256"], "compressed_bytes": len(raw),
             "windows_market_counts": {k: int(v.sum()) for k, v in result.items()}}
    if day == "2024-07-01":
        audit.update(stock_keys=sorted(stocks[0]), phase_keys=sorted(stocks[0].get("phases", {})),
                     table_rows_keys=sorted(stocks[0]["table_rows"]), header_keys=sorted(header))
    return pd.DataFrame(result, index=pd.Index(codes, name="code")), audit


def read_minute(day, source):
    primary, manifests, coverage = source
    path = MINUTES + primary + "/"
    rows = coverage[day]
    register = signed_table(path, rows, ["rq_code", "run_id", "path", "rows", "status"]).to_pandas()
    register = register[register.rq_code.str.endswith("XSHE")]
    require(len(register) == register.rq_code.nunique(), f"{day} duplicate minute keys")
    serve = register[register.status.isin(["returned", "prior"])]
    base = np.datetime64(day, "ns")
    wanted = pa.array(base + np.array(TIMES, dtype="timedelta64[m]"), type=pa.timestamp("ns"))
    reference = []
    nfiles = nbytes = 0
    for (run, key), group in serve.groupby(["run_id", "path"], sort=True):
        record = manifests[run][key]
        tab = signed_table(MINUTES + run + "/", record,
                           ["rq_code", "timestamp", "open", "high", "low", "close", "volume", "total_turnover"])
        tab = tab.filter(pc.and_(pc.is_in(tab["timestamp"], value_set=wanted),
                                 pc.is_in(tab["rq_code"], value_set=pa.array(group.rq_code.tolist()))))
        f = tab.to_pandas()
        f["t"] = ((f.timestamp - pd.Timestamp(day)).dt.total_seconds() // 60).astype(int)
        f["code"] = f.rq_code.str[:6]
        pivot = f.pivot(index="code", columns="t",
                        values=["open", "high", "low", "close", "volume", "total_turnover"])
        reference.append(pivot)
        nfiles += 1
        nbytes += record["bytes"]
    f = pd.concat(reference, verify_integrity=True)
    f = f.reindex(columns=pd.MultiIndex.from_product(
        (["open", "high", "low", "close", "volume", "total_turnover"], TIMES)))
    volume = f["volume"]
    amount = f["total_turnover"]
    vwap = amount / volume.where(volume > 0)
    tol = vwap.abs() * 1e-4 + 1e-8
    vwap = vwap.where((vwap > 0) & (vwap <= f["high"] + tol) & (vwap >= f["low"] - tol))
    close = f["close"].where((f["close"] > 0) & (volume > 0))
    first_open = f["open"][571].where((f["open"][571] > 0) & (volume[571] > 0))
    midday_first = f["open"][781].where((f["open"][781] > 0) & (volume[781] > 0))
    afternoon = list(range(781, 786))
    early = [576, 577]
    out = pd.DataFrame({
        "morning": close[690] / first_open - 1,
        "morning_cont_proxy": close[690] / f["open"][572].where(volume[572] > 0) - 1,
        "noon_return": close[785] / midday_first - 1,
        "noon_amount": amount[afternoon].sum(axis=1, min_count=len(afternoon)),
        "early_amount": amount[early].sum(axis=1, min_count=len(early)),
        "entry": vwap[786], "entry_delay": vwap[787],
        "exit_1330": vwap[810], "exit_1400": vwap[840], "exit_1457": vwap[897],
        "exit_close": close[900],
        "entry_low": f["low"][786], "entry_delay_low": f["low"][787],
        "exit_1330_high": f["high"][810], "exit_1400_high": f["high"][840],
        "exit_1457_high": f["high"][897], "exit_close_high": f["high"][900],
    })
    audit = {"minute_stock_rows": len(f), "minute_registered": len(register),
             "minute_keys": nfiles, "minute_source_bytes": nbytes,
             "minute_status": {k: int(v) for k, v in register.status.value_counts().items()}}
    return out, audit


def stage_day(day, complete, source, control, output, replay):
    style, previous, stamp = control
    if replay is None:
        f, event = read_event(day, complete)
        minute_data, mins = read_minute(day, source)
        frame = f.join(minute_data).join(style)
        audit = event | mins
    else:
        root, rows = replay
        audit = rows[day].copy()
        raw = (root / (day + ".parquet")).read_bytes()
        require(sha256(raw).hexdigest() == audit["projection_sha256"]
                and complete["accepted"][day]["result_sha256"] == audit["sha256"],
                f"{day} raw checkpoint identity")
        base = pd.read_parquet(BytesIO(raw))
        frame = base.drop(columns=style.columns).join(style)
    coverage = int(frame.industry.notna().sum())
    require(coverage > len(frame) // 2, f"{day} insufficient signed industry coverage")
    file = output / (day + ".parquet")
    temp = file.with_suffix(".part")
    frame.to_parquet(temp, engine="pyarrow", compression="zstd")
    temp.replace(file)
    return audit | {"prev_session": previous, "industry_snapshot": stamp,
                    "industry_classified": coverage,
                    "projection_sha256": sha256(file.read_bytes()).hexdigest()}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--sample", action="store_true")
    p.add_argument("--reuse-raw", type=Path)
    p.add_argument("--workers", type=int, choices=(1, 2, 3, 4), default=3)
    args = p.parse_args()
    out = args.output
    out.mkdir(parents=True, exist_ok=True)
    t = time.monotonic()
    pa.set_cpu_count(1)
    pa.set_io_thread_count(2)
    track, ledger, complete, passes = metadata()
    source = minute_sources() if args.reuse_raw is None else None
    controls, names = build_controls(track["dates"], passes)
    work = sorted(passes)
    if args.sample:
        work = ["2024-07-01", "2025-04-07", "2025-09-29"]
    replay = None
    if args.reuse_raw is not None:
        raw_path = args.reuse_raw
        require(raw_path.resolve() != out.resolve(), "replay needs a separate output")
        old = json.loads((raw_path / "complete.json").read_bytes())
        require(old["split_by_day"] == passes, "raw checkpoint calendar differs")
        replay = raw_path, old["days"]
    schema = {
        "track_d": {"ledger": ledger, "schema": track["schema_version"],
                    "metrics": sorted(track["catalog"]), "dates": len(track["dates"]),
                    "stock_codes": len(track["stock_metadata_history"]),
                    "stock_metadata_keys": sorted(next(iter(track["stock_metadata_history"].values()))[0]),
                    "catalog_day_fields": ["compressed_offset", "compressed_bytes", "support_count",
                                           "observation_count", "stocks_or_null", "archive_estimate", "native_estimate"]},
        "event": {k: complete[k] for k in ("stock_days", "missing", "metrics", "cutoffs", "dates")},
        "minute_manifest_sha256": SOURCES, "splits": SPLITS, "industry_ids": names,
    }
    atomic_json(out / "source.json", schema)
    receipts = {}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for start in range(0, len(work), args.workers * 2):
            chunk = work[start:start + args.workers * 2]
            waiting = []
            for day in chunk:
                receipt = out / (day + ".json")
                file = out / (day + ".parquet")
                if receipt.is_file() and file.is_file():
                    record = json.loads(receipt.read_bytes())
                    require(sha256(file.read_bytes()).hexdigest() == record["projection_sha256"]
                            and complete["accepted"][day]["result_sha256"] == record["sha256"],
                            f"{day} projection identity")
                    receipts[day] = record
                else:
                    waiting.append((day, pool.submit(stage_day, day, complete, source, controls[day], out, replay)))
            for day, future in waiting:
                receipts[day] = future.result()
                atomic_json(out / (day + ".json"), receipts[day])
            print(f"projection: {len(receipts)}/{len(work)} {chunk[-1]} {time.monotonic()-t:.1f}s", flush=True)
    atomic_json(out / ("smoke.json" if args.sample else "complete.json"),
                {"days": {day: receipts[day] for day in work},
                 "split_by_day": {day: passes[day] for day in work}, "seconds": time.monotonic() - t})


if __name__ == "__main__":
    main()
