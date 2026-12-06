"""Arrow-to-native score boundary. No model or replay computations in Python."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

CUTOFF = "2025-09-30"


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def require(ok, why):
    if not ok:
        raise ValueError(str(why))


def bounded(path, fields, expected, *, legacy=False):
    require(sha(path) == expected, (path, "SHA"))
    if not legacy:
        f = pq.ParquetFile(path)
        idx = f.schema.names.index("date")
        for i in range(f.num_row_groups):
            stat = f.metadata.row_group(i).column(idx).statistics
            require(stat is not None and stat.has_min_max and str(stat.max) <= CUTOFF, (path, "Dev input fence"))
    a = pq.read_table(path, columns=fields, filters=[("date", "<=", CUTOFF)] if legacy else None).to_pandas()
    require(a.date.le(CUTOFF).all() and a.date.ge("2024-07-01").all(), (path, "Dev input fence"))
    return a


def native(a, cal, codes, *, venue, channel):
    require(a.date.isin(cal).all() and a.code.str.fullmatch(r"[0-9]{6}").all() and a.code.isin(codes).all(),
            (venue, channel, "key outside signed calendar/universe"))
    require(not a.duplicated(["date", "code"]).any() and np.isfinite(a.score.dropna()).all(), "score key/value")
    a = a.loc[a.score.notna()].copy()
    require(set(a.date) == set(cal), (venue, channel, "empty score day"))
    a["market"], a["channel"] = venue, channel
    return a[["date", "market", "code", "channel", "score"]]


def baseline(runtime, work, out):
    cal = (work / "calendar.txt").read_text().split()
    require(len(cal) == 308 and cal[-1] == CUTOFF, "Dev calendar")
    sz = (work / "codes.txt").read_text().split()
    sh = (work / "joint-codes.txt").read_text().split()[len(sz):]
    root = runtime / "active/w2-wangly-ext-factors-20261205/predictions"
    rec = json.loads((root / "schema.json").read_bytes())
    checks, frames = [], []
    for channel in ("morning", "close"):
        r = next(x for x in rec["files"] if x["channel"] == channel and x["arm"] == "E0")
        f = root / r["path"]
        b = bounded(f, ["date", "code", "score"], r["sha256"], legacy=True)
        a = native(b, cal, sz, venue="XSHE", channel=channel)
        frames.append(a); checks.append(dict(path=str(f), sha256=r["sha256"], dev_finite=len(a)))
    root = runtime / "active/n3-sse-audit-and-rqdata-probe-20261205/sse_projection"
    rec = json.loads((root / "projection_receipt.json").read_bytes())
    f = root / "stocks.parquet"
    digest = rec["outputs"]["stocks.parquet"]["sha256"]
    a = bounded(f, ["date", "code", "sseplus_morning", "sseplus_close"], digest, legacy=True)
    mapping = pd.read_csv(root / "code_contract.csv", dtype=str).set_index("projection_code")
    a["code"] = a.code.map(mapping.t5_synthetic_code)
    for ch in ("morning", "close"):
        b = native(a[["date", "code", "sseplus_" + ch]].rename(columns={"sseplus_" + ch: "score"}), cal, sh,
                   venue="XSHG", channel=ch)
        frames.append(b); checks.append(dict(path=str(f), sha256=digest, channel=ch, dev_finite=len(b)))
    scores = pd.concat(frames, ignore_index=True).sort_values(["date", "market", "code", "channel"])
    scores.to_csv(work / "buy.scores", index=False, header=False, sep=" ", float_format="%.17g")
    # Negative E0 is a mechanical placeholder proving the independent port,
    # not an untruncated selling model or recommendation.
    scores.assign(score=-scores.score).to_csv(work / "sell-smoke.scores", index=False, header=False, sep=" ", float_format="%.17g")
    start_counts = [];start_matrix=[]
    for day in cal:
        a = np.fromfile(work / "prequote" / (day + ".bin"), dtype=np.uint8)
        require(len(a) == len(sz) and np.isin(a, [0, 1]).all(), (day, "start quote flags"))
        start_counts.append(int(a.sum()));start_matrix.append(a)
    start_matrix=np.asarray(start_matrix,dtype=bool)
    overlap={}
    for ch in ("morning","close"):
        frame=scores.loc[(scores.market=="XSHE") & (scores.channel==ch)]
        mask=np.zeros_like(start_matrix)
        mask[pd.Index(cal).get_indexer(frame.date), pd.Index(sz).get_indexer(frame.code)]=True
        overlap[ch]=dict(scored_and_start_present=int((mask&start_matrix).sum()),
                         scored_without_start=int((mask&~start_matrix).sum()),
                         start_present_without_signed_score=int((start_matrix&~mask).sum()))
    (out / "score-adapter-audit.json").write_text(json.dumps(dict(checks=checks, dev_days=len(cal), max_date=cal[-1],
        start_quote_present_sz_stockdays=sum(start_counts), start_quote_daily_min=min(start_counts),
        start_quote_vs_score_mask=overlap,
        start_quote_value_available=False, sse_start_quote_present_available=False,
        native_buy_sha256=sha(work / "buy.scores"), native_sell_smoke_sha256=sha(work / "sell-smoke.scores")), indent=2)+"\n", encoding="utf-8")


def convert(work, manifest, dest):
    """Dev-only D5b inputs: explicit market and channel for each signed file."""
    cal = (work / "calendar.txt").read_text().split()
    require(len(cal) == 308 and cal[-1] == CUTOFF, "Dev calendar")
    sz = (work / "codes.txt").read_text().split()
    sh = (work / "joint-codes.txt").read_text().split()[len(sz):]
    frames, seen = [], set()
    for r in json.loads(manifest.read_bytes())["files"]:
        market, ch = r["market"], r["channel"]
        require(market in ("XSHE", "XSHG") and ch in ("morning", "close") and (market, ch) not in seen, "manifest market/channel")
        seen.add((market, ch))
        if market == "XSHG":
            require(r.get("code_namespace") == "N3_W1_W5_projection_token", "SSE must have a verified projection-token mapping")
        f = Path(r["path"])
        require(f.is_absolute(), "score path must be absolute")
        a = bounded(f, ["date", "code", "score"], r["sha256"])
        frames.append(native(a, cal, sz if market == "XSHE" else sh, venue=market, channel=ch))
    require(bool(frames), "empty input manifest")
    pd.concat(frames, ignore_index=True).sort_values(["date", "market", "code", "channel"]).to_csv(
        dest, index=False, header=False, sep=" ", float_format="%.17g")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=("baseline", "convert"))
    p.add_argument("first", type=Path); p.add_argument("second", type=Path); p.add_argument("third", type=Path)
    p.add_argument("--max-date", required=True, choices=[CUTOFF])
    a = p.parse_args()
    (baseline if a.mode == "baseline" else convert)(a.first, a.second, a.third)
