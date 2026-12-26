"""本地只读执行线签收，按日和市场复算独立盘口方向。"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import time

import pandas as pd
import pyarrow as pa
import pyarrow.csv as csv

from . import adapter, run_adapter, window_signal as ws
from .run_adapter import GATE, PREFIX, SPEC, atomic_write_bytes, encode, file_sha256, sign


def digest(doc):
    return sha256(encode(doc)).hexdigest()


def _require(ok, field):
    if not ok:
        raise ValueError(field)


def _sha(value):
    _require(isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value), "来源摘要")
    return value


def _index(args):
    raw = (args.input/"summary.json").read_bytes()
    _require(sha256(raw).hexdigest() == _sha(args.summary_sha256), "执行清单摘要")
    _require(re.fullmatch("[a-f0-9]{40}", args.exec_git), "执行提交")
    result = {}
    binaries = set()
    for doc in json.loads(raw):
        i, report = doc["identity"], doc["report"]
        day, market = adapter.dev(i["day"]), i["market"]
        _require(day in GATE and market in PREFIX and (day, market) not in result, "三日双市")
        _require(i["scope"] == "engineering" and i["spec"] == SPEC and i["git"] == args.exec_git
                 and type(i.get("proof_version")) is int and i["proof_version"] == 1
                 and i.get("sequence_version", "none") == args.sequence_version, "执行版本")
        binaries.add(_sha(i["binary"]))
        _sha(i["request_sha"])
        _sha(doc["sha256"])
        _require(report["date"] == day and report["market"] == market and report["mode"] == "fixture"
                 and report["snapshot"]["queries"] > 0 and report["snapshot"]["rows"] > 0
                 and i["events"] > 0 and doc["bytes"] > 0, "原始快照来源")
        _sha(report["snapshot"]["sha256"])
        _require(set(i["sources"]) == {"snap-v4", "l2-v3"}, "事件来源")
        for family, prefix in zip(("snap-v4", "l2-v3"), PREFIX[market], strict=True):
            source = i["sources"][family]
            _require(source["key"] == prefix+day+".parquet" and source["etag"]
                     and source["bytes"] > 0, "事件分区")
            _sha(source["sha256"])
            _sha(source["footer_sha256"])
        _require(doc["seal"] == digest({k: v for k, v in doc.items() if k != "seal"}), "执行签收")
        result[day, market] = doc
    _require(len(result) == len(GATE)*len(PREFIX) and len(binaries) == 1, "执行覆盖或版本")
    return result


def _checked_csv(root, doc):
    i = doc["identity"]
    path = root/f"{i['day']}-{i['market']}.csv"
    receipt = path.with_suffix(".json")
    _require(not path.is_symlink() and not receipt.is_symlink()
             and json.loads(receipt.read_bytes()) == doc and path.stat().st_size == doc["bytes"]
             and file_sha256(path) == doc["sha256"], "执行分片身份")
    return path


def _project(path, doc):
    i = doc["identity"]
    cols = ws.COLUMNS + (ws.SEQUENCE if i.get("sequence_version") == "raw-r-v1" else [])
    origin = digest(dict(spec=i["spec"], producer=i["git"], binary=i["binary"],
                         proof=i["proof_version"], sequence=i.get("sequence_version", "none"),
                         feed="snapshot", partitions=[i["sources"][k]["key"] for k in sorted(i["sources"])]))
    with path.open("rb") as stream:
        fields = stream.readline(16384).decode("ascii").strip().split(",")
        _require(len(set(fields)) == len(fields) and set(cols).issubset(fields), "逐帧契约")
        stream.seek(0)
        reader = csv.open_csv(
            stream, read_options=csv.ReadOptions(use_threads=False, block_size=16 << 20),
            convert_options=csv.ConvertOptions(include_columns=cols, strings_can_be_null=False,
                                               column_types={c: pa.string() for c in cols}))
        parts = [ws.verify(batch.to_pandas(use_threads=False), i["day"], i["market"], origin=origin)
                 for batch in reader if len(batch)]
    _require(parts and file_sha256(path) == doc["sha256"], "执行分片发生变化")
    frame = pd.concat(parts, ignore_index=True)
    left = frame[frame.side.eq("buy")]
    _require(not left.duplicated(["code", "decision_ns"]).any()
             and int(left.trigger.str.fullmatch("[0-9]+").sum()) == i["events"], "重复或缺失事件")
    boards = doc["report"]["boards"]
    expected = {"XSHE": {"00", "30"}, "XSHG": {"60", "68"}}[i["market"]]
    _require(set(boards) == expected, "板块来源")
    for board, counts in boards.items():
        block = left[left.code.str.startswith(board)]
        _require(len(block) == counts["intents"] and block.code.nunique() == counts["stocks"] > 0
                 and block.group.eq("grid").groupby(block.code).sum().eq(len(adapter.GRID)).all()
                 and block.group.eq("anchor").groupby(block.code).sum().eq(1).all(), "板块事件覆盖")
    return frame


def _counts(x):
    result = {c: int(x[c].sum()) for c in ("path_verified", "timely_proven", "candidate",
                                          "request", "depth_only", "flow_only")}
    result.update(rows=len(x), missing=int((~x.timely_proven).sum()),
                  withheld=int((x.candidate & ~x.request).sum()),
                  opposite=int(x.strength.lt(0).sum()), neutral=int(x.strength.eq(0).sum()),
                  reasons=x.reason.value_counts().to_dict(),
                  source_reasons=x.proof_reason.value_counts().to_dict())
    return result


def shard(args, doc):
    start = time.monotonic()
    path = _checked_csv(args.input, doc)
    i = doc["identity"]
    identity = dict(signal=ws.NAME, window_ns=ws.SPAN, exec_summary=args.summary_sha256,
                    source=i, csv_sha256=doc["sha256"], snapshot=doc["report"]["snapshot"]["sha256"],
                    kernel=[file_sha256(Path(p)) for p in
                            (__file__, ws.__file__, adapter.__file__, run_adapter.__file__)])
    out = args.out/(path.stem+".parquet")
    marker = out.with_suffix(".json")
    _require(not marker.is_symlink() and not out.is_symlink(), "输出路径")
    if marker.exists():
        prior = json.loads(marker.read_bytes())
        seal = prior.pop("seal")
        _require(seal == digest(prior) and prior["identity"] == identity and out.is_file()
                 and prior["sha256"] == file_sha256(out), "签收漂移")
        return dict(prior, seal=seal)
    frame = _project(path, doc)
    data = frame.to_parquet(index=False, compression="zstd")
    atomic_write_bytes(out, data)
    _require(file_sha256(out) == sha256(data).hexdigest(), "落盘回读")
    groups = {"-".join(map(str, key)): _counts(x)
              for key, x in frame.groupby(["board", "session", "group", "side"])}
    record = dict(identity=identity, counts=_counts(frame), groups=groups,
                  sha256=sha256(data).hexdigest(), bytes=len(data), wall_s=time.monotonic()-start)
    record["seal"] = digest(record)
    sign(marker, record)
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--exec-git", required=True)
    parser.add_argument("--summary-sha256", required=True)
    parser.add_argument("--sequence-version", choices=["none", "raw-r-v1"], default="none")
    args = parser.parse_args(argv)
    _require(not args.out.resolve().is_relative_to(args.input.resolve()), "输出须独立")
    bundle = _index(args)
    records = {}
    for day in GATE:
        for market in PREFIX:
            record = shard(args, bundle[day, market])
            records[f"{day}-{market}"] = record["seal"]
            print(day, market, record["counts"], flush=True)
    summary = dict(engineering_only=True, signal=ws.NAME, receipts=records,
                   source=args.summary_sha256, sequence_version=args.sequence_version)
    index = args.out/"summary.json"
    if index.exists():
        _require(json.loads(index.read_bytes()) == summary, "总回执漂移")
    else:
        sign(index, summary)
    return summary


if __name__ == "__main__":
    main()
