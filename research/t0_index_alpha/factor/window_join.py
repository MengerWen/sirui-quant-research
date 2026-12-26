"""将签收日片作为同一 T 模型的选择条件，沿用 join 的 Signal 和排序规则。"""
from dataclasses import replace
from hashlib import sha256
import json
import math
from pathlib import Path

import pandas as pd

from . import run_window as run
from . import window_signal as ws
from .adapter import KEY, dev


def read(root, day, summary_sha256):
    """调用方从独立验收记录传入 factor 总回执摘要。先核身份再读当日两片。"""
    day = dev(day)
    root = Path(root)
    raw = (root/"summary.json").read_bytes()
    run._require(sha256(raw).hexdigest() == run._sha(summary_sha256), "因子总回执")
    summary = json.loads(raw)
    run._require(summary["signal"] == ws.NAME and day in run.GATE
                 and summary["engineering_only"] is True, "工程分区")
    parts = []
    for market in run.PREFIX:
        name = f"{day}-{market}"
        record = json.loads((root/(name+".json")).read_bytes())
        seal = record.pop("seal")
        identity = record["identity"]
        i = identity["source"]
        run._require(run.digest(record) == seal == summary["receipts"][name]
                     and identity["exec_summary"] == summary["source"]
                     and identity["signal"] == ws.NAME and identity["window_ns"] == ws.SPAN
                     and i["day"] == day and i["market"] == market and i["spec"] == run.SPEC
                     and i["proof_version"] == 1 and i.get("sequence_version", "none")
                     == summary["sequence_version"], "因子分片身份")
        path = root/(name+".parquet")
        run._require(not path.is_symlink() and run.file_sha256(path) == record["sha256"], "因子分片")
        x = pd.read_parquet(path, use_threads=False)
        run._require(run.file_sha256(path) == record["sha256"] and x.date.eq(day).all()
                     and x.exchange.eq(market).all() and x.signal_name.eq(ws.NAME).all()
                     and run._counts(x) == record["counts"], "读回错配")
        parts.append(x)
    return pd.concat(parts, ignore_index=True)


def attach(signals, root, day, summary_sha256):
    """输入 prepare_fold 未加载其他因子的单日完整信号列表。"""
    return _attach(signals, read(root, day, summary_sha256))


def _attach(signals, frame):
    day = dev(frame.date.iloc[0])
    run._require(frame.date.eq(day).all() and not frame.duplicated(KEY).any()
                 and frame.signal_name.eq(ws.NAME).all(), "因子键")
    trees = {s.key: s for s in signals if s.arm == "T"}
    slots = [s for s in signals if s.arm == "F"]
    run._require(all(s.date == day for s in signals)
                 and len(trees) == sum(s.arm == "T" for s in signals) == len(slots)
                 and set(trees) == {s.key for s in slots}
                 and all(s.status == "missing_factor" for s in slots), "需要同键 T 与空 F")
    fields = KEY + ["board", "timely_proven", "reason", "pre_event_ns", "source_received_ns",
                    "feature_available_ns", "strength", "window_sha256", "evidence_sha256"]
    block = frame[fields].merge(pd.DataFrame(list(trees), columns=KEY), on=KEY,
                                how="inner", validate="one_to_one")
    lookup = {tuple(row[:len(KEY)]): row for row in block.itertuples(index=False)}
    result = []
    for s in signals:
        if s.arm != "F":
            result.append(s)
            continue
        t = trees[s.key]
        row = lookup.get(s.key)
        if row and row.board != t.board:
            raise ValueError("同键板块不一致")
        f = replace(t, arm="F", status="missing_factor", score=None, residual=None,
                    source_received_ns=None, feature_available_ns=None, source_sha256=None,
                    feature_sha256=None, window_sha256=None)
        if t.status != "ok":
            f = replace(f, status="missing_tree")
        elif row and not row.timely_proven:
            f = replace(f, status=row.reason)
        elif row:
            t.require_visible(t.decision_ns)
            e, r, a = row.pre_event_ns, row.source_received_ns, row.feature_available_ns
            run._require(0 < e < r <= a == t.decision_ns and math.isfinite(t.score)
                         and -1 <= row.strength <= 1 and row.reason == "ok"
                         and dev(t.mature_max) < dev(t.test_start) <= day, "时点或成熟度")
            if row.strength > 0:
                f = replace(f, status="ok", score=t.score, residual=row.strength,
                            source_received_ns=max(int(r), t.source_received_ns),
                            feature_available_ns=int(a), window_sha256=run._sha(row.window_sha256),
                            source_sha256=run.digest([run._sha(row.evidence_sha256), t.side,
                                                      run._sha(t.source_sha256)]),
                            feature_sha256=run.digest([ws.NAME, run._sha(t.feature_sha256)]))
            else:
                f = replace(f, status="no_concordance")
        result.append(f)
    return result


def selection_delta(base, filtered):
    """比较 join.selector.rank 结果。仅统计排序名单，不取额度与成交。"""
    run._require(base.policy == filtered.policy and base.audit.keys() == filtered.audit.keys(),
                 "选择范围或规则不同")
    a, b = ({key for key, row in ranking.audit.items() if not row["reason"]}
            for ranking in (base, filtered))
    return {name: [list(k) for k in sorted(keys)] for name, keys in
            (("kept", a & b), ("added", b-a), ("displaced", a-b))}
