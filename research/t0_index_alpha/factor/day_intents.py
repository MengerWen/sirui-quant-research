"""单日实收短窗。只读事前全市场分区，按完整决策时点冻结。"""
import argparse
from collections import Counter, defaultdict
from datetime import date
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
import json
from math import isfinite
from pathlib import Path
import re

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from . import accounting, adapter, pair_mark, prior_probes, probe_costs, sources, standalone
from . import structure, structure_feed
from . import window_signal as ws
from .run_window import _require as check, _sha, atomic_write_bytes, digest, file_sha256, sign

SPEC = "8c55b159ba8465c13e8c036a90cf607fa135e1a046ac6afba76a08220d5d8ab1"
VERSION = "raw-r-completed-v1"
MARKETS = ("XSHE", "XSHG")
FIELDS = ws.COLUMNS + ws.SEQUENCE + ["feature_complete_ns"]
HOLDS = (15, 30, 60, 120)
RULES = (ws.NAME, *(f"{structure.NAME}/{pct}" for pct in structure.CUTS))
SEC = 10**9
BATCH = 16384
TAIL = 52500*SEC
CLOSE = ws.abi.PM_AUCTION_NS


def contracts():
    """按实现及试验定义去重。每日输入摘要另行签收。"""
    from capacity import usable_codes
    from inspect import getfile

    modules = (__file__, ws.__file__, standalone.__file__, structure.__file__,
               structure_feed.__file__, adapter.__file__, sources.__file__, pair_mark.__file__,
               probe_costs.__file__, accounting.__file__, getfile(usable_codes),
               Path(__file__).with_name("decay.py"))
    source = digest({Path(p).name: sha256(Path(p).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
                     for p in modules})
    trials = []
    for name in RULES:
        for hold in HOLDS:
            attempt = dict(source_sha=source, sample="dev425/full_market/"+VERSION, feature=name,
                           label="inner_executable_decay", model="fixed", basket="unallocated",
                           execution="first_fresh_10_levels_3s_to_6s_ack50ms",
                           parameters=dict(hold_s=hold, span_ns=ws.SPAN, cuts=list(structure.CUTS)),
                           attempt_id=f"{VERSION}/{name}/{hold}")
            trials.append(dict(attempt=attempt, fingerprint=accounting.fingerprint(attempt)))
    return dict(source=source, inherited=accounting.INHERITED, lane="factor", pending=trials,
                main_delta=0, counted_in_bh=False, separate_sources=list(sources.FACTORS))


def _path(root, name):
    path = root/name
    check(path.resolve() == path.absolute(), "路径重定向")
    return path


def _metadata(path, day, market):
    # 所有行组先验边界，禁止为计算散列先整读一个未证明单日的文件。
    with pq.ParquetFile(path) as pf:
        schema = pf.schema_arrow
        check(schema.names == FIELDS and all(pa.types.is_string(x.type) for x in schema)
              and pf.num_row_groups > 0 and pf.metadata.num_rows > 0, "事前列契约")
        for i in range(pf.num_row_groups):
            group = pf.metadata.row_group(i)
            for key, value in (("date", day), ("exchange", market)):
                stat = group.column(FIELDS.index(key)).statistics
                check(group.num_rows > 0 and stat and stat.has_min_max and stat.null_count == 0
                      and stat.min == stat.max == value, "单日市场边界")
        return pf.metadata.num_rows


def inputs(root, day, pin):
    folder = _path(root, adapter.dev(day))
    spec = prior_probes._pinned(_path(folder, "manifest.json"), pin, sealed=False)
    check(set(spec) == {"date", "version", "spec", "producer", "roster", "markets"}
          and spec["date"] == day and spec["spec"] == SPEC and spec["version"] == VERSION
          and re.fullmatch("[a-f0-9]{40}", spec["producer"])
          and set(spec["markets"]) == set(MARKETS), "日期、版本或市场")
    roster = prior_probes._pinned(_path(folder, "roster.json"), spec["roster"], sealed=False,
                                  limit=4*2**20)
    check(set(roster) == {"date", "scope", "source_sha256", "available_ns", "sigma_bp"}
          and roster["date"] == day and roster["scope"] == "all_date_valid"
          and type(roster["available_ns"]) is int and 0 < roster["available_ns"] <= ws.abi.AM_OPEN_NS
          and _sha(roster["source_sha256"]), "全市场日期有效名册")
    sigma = roster["sigma_bp"]
    check(type(sigma) is dict and all(re.fullmatch("[0-9]{6}", c)
          and any(c.startswith(b) for b in adapter.PREFIXES)
          and (v is None or type(v) in (int, float) and isfinite(v) and v > 0)
          for c, v in sigma.items()) and all(any(c.startswith(p) for c in sigma)
          for p in adapter.PREFIXES), "四板名册或事前波动率")
    from capacity import usable_codes
    codes = sorted(sigma)
    check(tuple(codes) == usable_codes(date.fromisoformat(day), codes), "名册包含异期代码")
    paths = {}
    for market, info in spec["markets"].items():
        path = _path(folder, market+".pre.parquet")
        check(set(info) == {"sha256", "rows", "independent_r", "covered", "timezone", "source"}
              and _sha(info["source"]) and _sha(info["sha256"])
              and type(info["independent_r"]) is type(info["covered"]) is bool
              and type(info["rows"]) is int and _metadata(path, day, market) == info["rows"],
              "来源与行数")
        paths[market] = path
    for market, path in paths.items():
        check(file_sha256(path) == spec["markets"][market]["sha256"], "事前分区摘要")
    return spec, roster, paths


def _batches(path):
    # 同时点的所有股票必须进入同一排序批次。
    last = 0
    rest = None
    with pq.ParquetFile(path) as pf:
        for block in pf.iter_batches(batch_size=BATCH, use_threads=False):
            frame = block.to_pandas(use_threads=False, ignore_metadata=True)
            check(frame.decision_ns.str.fullmatch("[1-9][0-9]{0,13}").fillna(False).all(), "时刻")
            d = frame.decision_ns.astype("int64")
            check(d.is_monotonic_increasing and d.iloc[0] >= last, "时点乱序")
            last = d.iloc[-1]
            if rest is not None:
                frame = pd.concat([rest, frame], ignore_index=True)
            tail = frame.decision_ns.eq(str(last))
            rest = frame[tail].copy()
            check(len(rest) <= BATCH, "单时点键过多")
            if not tail.all():
                yield frame[~tail].reset_index(drop=True)
    if rest is not None:
        yield rest.reset_index(drop=True)


def _pressure(levels):
    parts = []
    for i, side in enumerate(levels.split("/")):
        levels10 = [list(map(int, pair.split(":"))) for pair in side[:-1].split("|")]
        levels10.extend([[0, 0]]*(10-len(levels10)))
        parts.append(structure_feed._ladder(levels10, sum(n for _, n in levels10), bool(i)))
    (b, db), (a, da) = parts
    if db and da:
        return Fraction(b-a, b+a)-Fraction(db-da, db+da)
    return None


def _ranks(raw, events):
    levels = dict(zip(zip(raw.code, raw.decision_ns.astype("int64")), raw.window_levels, strict=True))
    scores = {}
    for row in events[events.timely_proven & events.side.eq("buy")].itertuples():
        scores[row.code, row.decision_ns] = _pressure(levels[row.code, row.decision_ns])
    values = [scores.get(k) for k in zip(events.code, events.decision_ns)]
    events["pressure"] = pd.Series(values, dtype="float64")
    # 逐帧尾盘经常只有一只股票处在同一纳秒，避免为每个小组建 DataFrame。
    groups = defaultdict(dict)
    for i, (t, board, side, c) in enumerate(events[["decision_ns", "board", "side", "code"]]
                                            .itertuples(index=False, name=None)):
        if values[i] is not None:
            groups[t, board, side][c] = i
    ranks = [None]*len(events)
    flags = {pct: [False]*len(events) for pct in structure.CUTS}
    for (d, _, side), positions in groups.items():
        order = structure._order({c: scores[c, d] for c in positions}, side)
        for rank, code in enumerate(order, 1):
            ranks[positions[code]] = rank
        for pct in structure.CUTS:
            for code in structure._head(order, pct):
                flags[pct][positions[code]] = True
    events["pressure_rank"] = pd.array(ranks, dtype="Int64")
    for pct, values in flags.items():
        events[f"pressure_top_{pct}"] = values


def freeze_batch(raw, spec, roster, market):
    info = spec["markets"][market]
    day = spec["date"]
    origin = digest([VERSION, spec["producer"], market])
    both = ws.verify(raw, day, market, origin=origin, receipt_tail=True)
    if not (info["independent_r"] and info["covered"] and info["timezone"] == "Asia/Shanghai"):
        both.loc[both.timely_proven, "reason"] = "source_unproved"
        both["timely_proven"] = False
    events = standalone.freeze(both, day, receipt_tail=True).events
    events["session"] = "AM"
    events.loc[events.decision_ns >= ws.abi.PM_OPEN_NS, "session"] = "PM"
    events.loc[events.decision_ns >= TAIL, "session"] = "tail"
    events["sigma_bp"] = events.code.map(roster["sigma_bp"]).astype(float)
    events["sigma_available_ns"] = pd.Series(roster["available_ns"], index=events.index,
                                              dtype="Int64").where(events.sigma_bp.notna())
    events["amplitude_bp"] = events.alignment * events.sigma_bp
    _ranks(raw, events)
    events["pressure_reason"] = events.reason.where(~events.timely_proven, "ok")
    events.loc[events.timely_proven & events.pressure.isna(), "pressure_reason"] = "missing_deep"
    events["pressure_id"] = structure.NAME+"."+events.intent_id.str.slice(len(standalone.RULE)+1)
    events["arrival_ns"] = events.decision_ns + 3*SEC
    end = events.session.map({"AM": ws.abi.AM_CLOSE_NS, "PM": CLOSE, "tail": CLOSE})
    events["deadline_ns"] = (events.decision_ns + 6*SEC).clip(upper=end-1)
    return events


def _market(path, market, spec, roster):
    expected = {c for c in roster["sigma_bp"] if c.startswith("6") == (market == "XSHG")}
    fixed, last = set(), {}
    for frame in _batches(path):
        check(set(frame.code) <= expected, "名册外代码")
        d = frame.decision_ns.astype("int64")
        scheduled = d.isin(standalone.SLOTS)
        check((scheduled | (d.between(TAIL, CLOSE-1) & frame.trigger.eq("-2"))).all(),
              "仅固定时点和尾盘逐帧")
        for t, part in frame[scheduled].groupby("decision_ns"):
            check(set(part.code) == expected and len(part) == len(expected), "固定时点全键")
            fixed.add(int(t))
        events = freeze_batch(frame, spec, roster, market)
        for row in events[events.timely_proven & events.group.eq("tail_frame")
                          & events.side.eq("buy")].itertuples():
            check(row.source_received_ns > last.get(row.code, 0), "尾盘重复帧或倒退")
            last[row.code] = row.source_received_ns
        yield events
    check(fixed == set(standalone.SLOTS), "缺固定时点")


def _write(path, events):
    stream = BytesIO()
    table = pa.Table.from_pandas(events, preserve_index=False)
    pq.write_table(table, stream, compression="zstd")
    raw = stream.getvalue()
    pin = sha256(raw).hexdigest()
    if not path.exists():
        atomic_write_bytes(path, raw)
    check(file_sha256(path) == pin, "中断分片漂移")
    return dict(file=path.name, rows=len(events), sha256=pin)


def freeze_day(root, out, day, pin):
    day = adapter.dev(day)
    check(not out.resolve().is_relative_to(root.resolve()), "签收目录隔离")
    spec, roster, paths = inputs(root, day, pin)
    contract = contracts()
    folder = _path(out, day)
    folder.mkdir(parents=True, exist_ok=True)
    identity = dict(day=day, manifest_sha256=pin, spec=SPEC, kernel=contract["source"],
                    batch=BATCH, version=VERSION)
    prior_probes._publish(_path(folder, "identity.json"), identity)
    marker = _path(folder, "receipt.json")
    if marker.exists():
        return read_receipt(out, day, file_sha256(marker), identity)
    shards, counts, selected = [], Counter(), Counter()
    for market in MARKETS:
        for i, events in enumerate(_market(paths[market], market, spec, roster)):
            for name, field in zip(RULES, ["eligible", *[f"pressure_top_{p}" for p in structure.CUTS]],
                                   strict=True):
                selected[name] += int(events[field].sum())
            for rule, field in ((ws.NAME, "reason"), (structure.NAME, "pressure_reason")):
                keys = ["exchange", "board", "session", "side", field]
                for key, n in events.groupby(keys, dropna=False).size().items():
                    counts["/".join([rule, *map(str, key)])] += int(n)
            name = f"{market}-{i:05d}.parquet"
            shards.append(_write(_path(folder, name), events))
        check(file_sha256(paths[market]) == spec["markets"][market]["sha256"], "输入漂移")
    doc = dict(identity=identity, contracts=contract, files=shards, reasons=dict(counts),
               holds_s=list(HOLDS), calendar_scope="dev_only", trading_eligible=False,
               roster=len(roster["sigma_bp"]), events=sum(s["rows"] for s in shards),
               selected=dict(selected))
    sign(marker, dict(doc, seal=digest(doc)))
    return read_receipt(out, day, file_sha256(marker), identity)


def read_receipt(out, day, pin, identity=None):
    folder = _path(out, adapter.dev(day))
    doc = prior_probes._pinned(_path(folder, "receipt.json"), pin, limit=8*2**20)
    check(doc["identity"]["day"] == day and doc["contracts"] == contracts()
          and (identity is None or doc["identity"] == identity), "日片签收身份")
    for shard in doc["files"]:
        name = shard["file"]
        check(re.fullmatch(r"(?:XSHE|XSHG)-[0-9]{5}\.parquet", name)
              and file_sha256(_path(folder, name)) == shard["sha256"], "冻结文件漂移")
    return doc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--day", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    args = parser.parse_args(argv)
    doc = freeze_day(args.input, args.out, args.day, args.manifest_sha256)
    print(json.dumps(dict(day=args.day, events=doc["events"],
                          receipt_sha256=file_sha256(args.out/args.day/"receipt.json"))))
    return doc


if __name__ == "__main__":
    main()
