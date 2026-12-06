"""Arrow adapter for signed T5 inputs. Trading and statistics run in the native ledger."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
import json
from pathlib import Path, PurePosixPath
import re
import struct
import sys

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq


def digest(path):
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def require(ok, context):
    if not ok:
        raise ValueError(str(context))


def signed_json(path, sha):
    require(digest(path) == sha, path)
    return json.loads(path.read_bytes())


def signed_table(path, record, columns):
    require(path.stat().st_size == record["bytes"] and digest(path) == record["sha256"], path)
    return pq.ParquetFile(path).read(columns=columns, use_threads=False)


def prepare(work, root, *, max_date=None, require_warmup=False):
    full, prior = "rq1m-full-20261031-r01", "rq1m-szse-signal-20261029-r01"
    pins = {
        full: "213a273157b8a35dbc218afc474958fb69e532d6d80a2c1536a8faf8509902ed",
        prior: "8db32c822a5b34dc7155fce94ed8ebda40eee6298bc83fe6b2d48debf8134d6f",
    }
    phase = root / "master-plan-ops/phase2-axis1-plateau"
    core = root / "master-plan-ops/n04-arena-phase1"
    quote_sha = "75d55670c8f2feaea7e0a1f9a8b3b3df6deb96c7beb6b200bba9bc58e39941e5"
    dates = (phase / "runs/axis1.dates").read_text(encoding="ascii").split()
    if max_date is not None:
        require(max_date == "2025-09-30", "unsupported bounded calendar")
        dates = [d for d in dates if d <= max_date]
        require(len(dates) == 308 and dates[-1] == max_date and dates[0] == "2024-07-01"
                and dates == sorted(set(dates)), "signed Dev calendar")
    else:
        require(len(dates) == 566 and dates == sorted(set(dates)) and
                [dates[i] for i in (0, 307, 308, 483, 484, 565)] ==
                ["2024-07-01", "2025-09-30", "2025-10-09", "2026-06-30", "2026-07-01", "2026-10-30"],
                "signed calendar")
    codes = np.array(json.loads((phase / "daily-projections/codes.json").read_bytes()))
    require(list(codes) == sorted(set(codes)) and all(re.fullmatch(r"[0-9]{6}", x) for x in codes),
            "signed stock keys")
    (work / "codes.txt").write_bytes(("\n".join(codes) + "\n").encode("ascii"))
    (work / "calendar.txt").write_bytes(("\n".join(dates) + "\n").encode("ascii"))
    for sub in ("aligned", "support"):
        (work / sub).mkdir(exist_ok=True)
    if max_date is not None:
        (work / "prequote").mkdir(exist_ok=True)
    quote_manifest = signed_json(core / "source-receipts/quotes.json", quote_sha)
    warmup_dates = [r["date"] for r in quote_manifest["days"]
                    if "2024-06-01" <= r["date"] < dates[0]]
    require(warmup_dates == sorted(set(warmup_dates)) and len(warmup_dates) == 19,
            "signed June trading calendar")
    quote_records = {r["date"]: r["artifacts"]["windows"] for r in quote_manifest["days"]
                     if r["date"] in dates or r["date"] in warmup_dates}
    records = {}
    for run, sha in pins.items():
        manifest = signed_json(phase / "receipts" / (run + "-manifest.json"), sha)
        require(manifest["complete"] and manifest["adjust_type"] == "none", run)
        records[run] = {r["path"]: r for r in manifest["files"]}

    def day_inputs(day, warmup=False):
        if warmup:
            ids = np.arange(len(codes), dtype="<u4")
            count = len(codes)
        else:
            projection = phase / "daily-projections" / (day + ".bin")
            identity = json.loads(projection.with_suffix(".json").read_bytes())
            require(digest(projection) == identity["projection_sha256"], projection)
            with projection.open("rb") as f:
                stamp, count, fields = struct.unpack("<10sII", f.read(18))
                require(stamp.decode() == day and fields == 52, projection)
                f.seek(74)
                ids = np.frombuffer(f.read(count * 4), dtype="<u4")
        coverage_key = f"coverage/{day}.parquet"
        coverage = signed_table(phase / "cache/coverage" / full / coverage_key,
                                records[full][coverage_key],
                                ["rq_code", "status", "run_id", "path", "rows"]).to_pandas()
        require(coverage.rq_code.is_unique, (day, "coverage keys"))
        members = coverage[coverage.rq_code.str.endswith(".XSHE") & coverage.status.isin(["prior", "returned"])]
        exits = np.full((len(codes), 4), np.nan)
        support = np.full((len(codes), 12), np.nan)
        legacy_entry = np.full(len(codes), np.nan)
        for (run, key), group in members.groupby(["run_id", "path"]):
            member_path = PurePosixPath(key)
            require(run in pins and member_path.name == f"{day}.parquet" and
                    not member_path.is_absolute() and ".." not in member_path.parts, (day, run, key))
            bars = signed_table(phase / "cache/minutes" / run / key, records[run][key],
                                ["rq_code", "timestamp", "total_turnover", "low", "high"])
            stamp = bars["timestamp"].to_numpy().astype("datetime64[m]")
            session = stamp.astype("datetime64[D]")
            require((session == np.datetime64(day)).all(), (day, "minute date"))
            minute = (stamp-session).astype("timedelta64[m]").astype(int)
            idx = pc.index_in(bars["rq_code"], value_set=pa.array(group.rq_code.tolist())).to_numpy()
            amount, low, high = (bars[k].to_numpy() for k in ("total_turnover", "low", "high"))
            code_index = pd.Index(codes).get_indexer(group.rq_code.str[:6])
            if warmup:
                # Exact legacy projected entry window (09:36,37,38).
                mask = np.isfinite(idx) & (minute > 575) & (minute <= 578)
                row, slot = idx[mask].astype(int), minute[mask]-576
                require(len(np.unique(row*3+slot)) == len(row), (day, "legacy minute keys"))
                grid = np.full((len(group), 3), np.nan)
                grid[row, slot] = amount[mask]
                valid = (np.isfinite(grid) & (grid >= 0)).all(axis=1) & (code_index >= 0)
                legacy_entry[code_index[valid]] = grid[valid].sum(axis=1)
            for w, (start, length) in enumerate(((575, 1), (660, 30), (867, 30))):
                mask = np.isfinite(idx) & (minute > start) & (minute <= start + length)
                row, slot = idx[mask].astype(int), minute[mask] - start - 1
                require(len(np.unique(row * length + slot)) == len(row), (day, "minute keys"))
                grid = np.full((len(group), length), np.nan)
                highs = grid.copy()
                grid[row, slot], highs[row, slot] = amount[mask], high[mask]
                complete = ((np.isfinite(grid) & (grid >= 0)) & (np.isfinite(highs) & (highs > 0))).all(axis=1)
                usable = complete & (code_index >= 0)
                if w == 0:
                    lows = grid.copy()
                    lows[row, slot] = low[mask]
                    usable &= np.isfinite(lows[:, 0]) & (lows[:, 0] > 0)
                    support[code_index[usable], :3] = np.column_stack((grid[usable, 0], lows[usable, 0], highs[usable, 0]))
                else:
                    exits[code_index[usable], (w - 1)*2:w*2] = np.column_stack(
                        (grid[usable].sum(axis=1), highs[usable].max(axis=1)))
        fields = ["date", "code", "window", "window_seconds", "both_missing_seconds", "bid_qty_mean", "ask_qty_mean"]
        if max_date is not None:
            fields += ["start_quote_present", "start_quote_time"]
        quote_path = phase / "cache/quotes" / (day + ".parquet")
        quote = signed_table(quote_path, quote_records[day], fields).to_pandas()
        require(quote.date.eq(day).all() and not quote.duplicated(["code", "window"]).any(), quote_path)
        if warmup:
            # No projection or score is constructed for these historical days.
            # Read the signed quote shard to audit identity; the capacity itself
            # has the same minute-turnover definition as the live T5 kernel.
            return np.column_stack((legacy_entry, exits[:,0], exits[:,2], support[:,0]))
        if max_date is not None:
            pre = quote.loc[quote.window.eq("entry")].set_index("code").reindex(codes)
            stamp = pd.to_datetime(pre.start_quote_time, errors="coerce")
            observed = pre.start_quote_present.eq(True) & stamp.notna()
            require((stamp[observed] <= pd.Timestamp(day + " 09:35:00")).all(), (day, "start quote clock"))
            # Presence only; aggregates neither identify the starting side nor its price.
            (work / "prequote" / (day + ".bin")).write_bytes(observed.to_numpy(dtype=np.uint8).tobytes())
        for w, window in enumerate(("entry", "morning", "close")):
            selection = quote.loc[quote.window.eq(window)].set_index("code")
            require(selection.window_seconds.eq(60 if w == 0 else 1800).all(), (day, window))
            fields = ["both_missing_seconds", "bid_qty_mean", "ask_qty_mean"]
            support[:, 3 + 3*w:6 + 3*w] = selection[fields].reindex(codes).to_numpy()
        with (work / "aligned" / (day + ".bin")).open("wb") as f:
            f.write(struct.pack("<10sI4H", day.encode("ascii"), count, 661, 690, 868, 897))
            f.write(ids.tobytes())
            f.write(exits[ids].astype("<f8").tobytes())
        with (work / "support" / (day + ".bin")).open("wb") as f:
            f.write(struct.pack("<10sI", day.encode("ascii"), count))
            f.write(ids.tobytes())
            f.write(support[ids].astype("<f8").tobytes())
        return [day, identity["projection_sha256"], *np.isfinite(exits[ids, ::2]).sum(axis=0).tolist(),
                int(np.isfinite(support[ids, 0]).sum())]

    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    # Receipt existence is not payload existence. Never synthesize unavailable
    # prehistory from future observations or from daily ADV.
    missing = []
    for day in warmup_dates:
        key = f"coverage/{day}.parquet"
        cov = phase / "cache/coverage" / full / key
        quote = phase / "cache/quotes" / (day + ".parquet")
        for path in (cov, quote):
            if not path.is_file():
                missing.append(str(path))
        if cov.is_file():
            coverage = signed_table(cov, records[full][key], ["rq_code", "status", "run_id", "path"]).to_pandas()
            sel = coverage[coverage.rq_code.str.endswith(".XSHE") & coverage.status.isin(["prior", "returned"])]
            for run, key in sel[["run_id", "path"]].drop_duplicates().itertuples(index=False, name=None):
                member = PurePosixPath(key)
                require(run in pins and member.name == f"{day}.parquet" and not member.is_absolute() and ".." not in member.parts, (day, run, key))
                path = phase / "cache/minutes" / run / key
                if not path.is_file(): missing.append(str(path))
    require(not missing or not require_warmup, ("Missing signed warmup payload", missing))
    require(not (work / "capacity-warmup.bin").exists(), "fresh capacity warmup required")
    with ThreadPoolExecutor(max_workers=4) as pool:
        if not missing:
            history = list(pool.map(lambda day: day_inputs(day, warmup=True), warmup_dates))
            with (work / "capacity-warmup.bin").open("xb") as f:
                f.write(struct.pack("<II", len(warmup_dates), len(codes)))
                for day, rows in zip(warmup_dates, history):
                    f.write(day.encode("ascii")); f.write(rows.astype("<f8").tobytes())
        audits = list(pool.map(day_inputs, dates))
    (work / "sources.json").write_text(json.dumps({"minute_manifests": pins, "quotes": quote_sha,
                                                   "daily_projection_and_support": audits,
                                                   "capacity_warmup": {"dates": warmup_dates,
                                                       "available": not missing, "missing_paths": missing,
                                                       "sha256": digest(work / "capacity-warmup.bin") if not missing else None}}, indent=2), encoding="utf-8")


def parquet_scores(work, morning, close, dest):
    """Convert two signed, date-bounded vendor Parquets to the native keyed CLI format."""
    calendar = (work / "calendar.txt").read_text(encoding="ascii").split()
    fields = ["date", "code", "score"]
    outputs = []
    for channel, path in (("morning", morning), ("close", close)):
        f = pq.ParquetFile(path)
        col = f.schema.names.index("date")
        allowed = set(calendar)
        for i in range(f.num_row_groups):
            stat = f.metadata.row_group(i).column(col).statistics
            require(stat is not None and str(stat.min) in allowed and str(stat.max) in allowed, path)
        data = f.read(columns=fields, use_threads=False).to_pandas()
        data["date"] = data["date"].astype(str)
        require(set(data.date) == allowed and not data.duplicated(fields[:2]).any(), path)
        require(data.code.str.fullmatch(r"[0-9]{6}").all() and np.isfinite(data.score.dropna()).all(), path)
        data = data.loc[data.score.notna()]
        require(set(data.date) == allowed, (path, "a session has no finite scores"))
        outputs.append(data.assign(channel=channel)[["date", "code", "channel", "score"]])
    pd.concat(outputs, ignore_index=True).to_csv(dest, index=False, header=False, sep=" ", float_format="%.17g")


if __name__ == "__main__":
    if sys.argv[1] == "scores":
        parquet_scores(*map(Path, sys.argv[2:]))
    else:
        prepare(*map(Path, sys.argv[1:]))
