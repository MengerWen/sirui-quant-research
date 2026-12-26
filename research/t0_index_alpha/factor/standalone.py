"""从已签收的逐帧日片独立冻结双向候选，不需要拟合或成交信息。"""
import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import adapter, run_window as run, window_join, window_signal as ws
from .adapter import KEY, dev
from .run_window import _require

RULE = "standalone_" + ws.NAME
POOL = ["date", "decision_ns", "exchange", "board", "side"]
CLOCK = ["pre_event_ns", "source_received_ns", "feature_available_ns"]
PROOF = ["evidence_sha256", "window_sha256"]
FIELDS = KEY + ["board", "trigger", "signal_name", "group", "path_verified", "proof_reason",
                "reason", "timely_proven", "depth_bias", "flow_15s", "alignment", "strength",
                *CLOCK, *PROOF]
SLOTS = {int(d): ("grid", "0", "open" if i == 1 else f"v4_{i}_0")
         for i, d in enumerate(adapter.GRID)}
SLOTS[ws.abi.OPEN5M_TIMELY_CUTOFF_NS] = ("anchor", "-1", "open_093505")


@dataclass(frozen=True)
class Tables:
    events: pd.DataFrame
    candidates: pd.DataFrame
    diagnostics: pd.DataFrame


def _check(x, day, slots, measured):
    _require(len(x) and x.date.eq(day).all() and x.signal_name.eq(ws.NAME).all()
             and x.side.isin(["buy", "sell"]).all() and x.code.str.fullmatch("[0-9]{6}").all()
             and x.exchange.isin(run.PREFIX).all()
             and all(pd.api.types.is_integer_dtype(x[c]) for c in ["decision_ns", "board", *CLOCK])
             and not x[KEY+["board", "reason", "timely_proven", "path_verified"]].isna().any().any()
             and all(pd.api.types.is_bool_dtype(x[c]) for c in ["timely_proven", "path_verified"]),
             "独立信号身份或时钟类型")
    for i, prefix in enumerate(adapter.PREFIXES):
        part = x[x.board.eq(i)]
        _require(part.code.str.startswith(prefix).all()
                 and part.exchange.eq("XSHG" if i < 2 else "XSHE").all(), "板块错配")
    _require(x.board.isin(range(4)).all() and not x.duplicated(KEY).any(), "冲突键")
    # 同一窗口应且仅应有一对买卖方向，除方向和强度外证据完全一致。
    common = [c for c in FIELDS if c not in ("side", "strength")]
    pairs = x.drop_duplicates(common)
    _require(len(pairs)*2 == len(x) and not pairs.duplicated(["exchange", "code", "decision_ns"]).any(),
             "双向键或证据不完整")
    valid = x.timely_proven
    _require(valid.eq(x.reason.eq("ok")).all(), "资格错配")
    y = x[valid]
    if y.empty:
        return
    d = y.decision_ns
    e, r, a = (y[c] for c in CLOCK)
    _require(y.path_verified.all() and y.proof_reason.eq("ok").all()
             and all(y[k].eq(d.map({t: v[i] for t, v in slots.items()})).all()
                     for i, k in enumerate(["group", "trigger", "event_id"]))
             and not y[CLOCK+PROOF].isna().any().any()
             and all(y[c].str.fullmatch("[0-9a-f]{64}").all() for c in PROOF)
             and ((e > 0) & (e < r) & (r <= a) & (a <= d if measured else a == d)).all(),
             "决策或时点证据错误")
    expected = adapter._concordance(y.depth_bias, y.flow_15s)
    _require(not y[["flow_15s", "depth_bias", "strength", "alignment"]].isna().any().any()
             and y[["flow_15s", "depth_bias"]].abs().le(1).all().all()
             and y.alignment.eq(expected).all()
             and y.strength.eq(np.where(y.side.eq("buy"), expected, -expected)).all(), "强度错配")


def _priority(x):
    return x.sort_values(POOL+["strength", "code", "event_id"],
                         ascending=[True]*len(POOL)+[False, True, True])


def _intent_ids(x):
    return (RULE+"."+x.date+"."+x.exchange+"."+x.code+"."
            +x.decision_ns.astype(str)+"."+x.event_id+"."+x.side)


def freeze(frame, day, *, receipt_tail=False):
    """只接收 window_signal.verify 的双向结果。按时刻独立排序，不裁剪尾部。"""
    day = dev(day)
    x = frame[FIELDS].drop_duplicates().reset_index(drop=True)
    slots = SLOTS.copy()
    if receipt_tail:
        for t in x.loc[x.group.eq("tail_frame"), "decision_ns"].unique():
            if 52500*ws.abi.SECOND_NS <= t < ws.abi.PM_AUCTION_NS and t not in slots:
                slot = np.searchsorted(adapter.GRID, t, side="right")-1
                slots[t] = ("tail_frame", "-2", f"v4_{slot}_-2")
    _check(x, day, slots, receipt_tail)
    x = x.sort_values(POOL+["code", "event_id"], ignore_index=True)
    diag = x.loc[~x.timely_proven, KEY+["board", "group", "reason", "proof_reason",
                                      "path_verified", "strength", *PROOF]].reset_index(drop=True)
    events = x[KEY+["board", "signal_name", "group", "trigger", "timely_proven", "alignment",
                    "strength", *CLOCK, *PROOF, "reason"]].copy()
    events["rule_id"] = RULE
    events["direction"] = np.where(x.side.eq("buy"), 1, -1)
    events.loc[~x.timely_proven, ["strength", "alignment", *CLOCK, *PROOF]] = pd.NA
    events["eligible"] = x.timely_proven & x.strength.gt(0)
    events.loc[x.timely_proven & x.strength.lt(0), "reason"] = "opposite"
    events.loc[x.timely_proven & x.strength.eq(0), "reason"] = "neutral"
    take = _priority(events[events.eligible])
    events["rank"] = (take.groupby(POOL).cumcount()+1).astype("Int64").reindex(events.index)
    # 唯一意图标识不依赖分片摘要、批次行号或同日后续事件。
    events["intent_id"] = _intent_ids(x)
    return Tables(events, events.loc[take.index].reset_index(drop=True), diag)


@dataclass(frozen=True)
class Opportunity:
    """供独立的 selector.rank 和 allocate 使用，分期证据由分配方提供。"""
    date: str
    exchange: str
    code: str
    decision_ns: int
    event_id: str
    side: str
    board: int
    rank: int
    intent_id: str
    strength: float
    pre_event_ns: int
    source_received_ns: int
    feature_available_ns: int
    source_sha256: str
    window_sha256: str
    fold: str
    mature_max: str
    test_start: str

    arm = "standalone"
    model_id = RULE
    status = "ok"

    @property
    def key(self):
        return tuple(getattr(self, k) for k in KEY)

    @property
    def score(self):
        return self.strength

    def require_visible(self, ns):
        _require(0 < self.pre_event_ns < self.source_received_ns <= self.feature_available_ns
                 == self.decision_ns == ns and 0 < self.strength <= 1
                 and self.rank > 0 and dev(self.mature_max) < dev(self.test_start) <= dev(self.date),
                 "分配时点或成熟度错误")
        run._sha(self.source_sha256)
        run._sha(self.window_sha256)


def allocation_batch(candidates, decision_ns, *, fold, mature_max, test_start):
    """仅转换已验签的当日候选。无账户上下文时保留冻结表，不构造折次。"""
    _require(decision_ns in SLOTS and candidates.date.nunique() <= 1
             and isinstance(fold, str) and fold.strip(), "分期或决策错误")
    selected = _priority(candidates[candidates.decision_ns.eq(decision_ns)])
    if selected.empty:
        return ()
    group, trigger, event = SLOTS[decision_ns]
    direction = selected.side.map({"buy": 1, "sell": -1})
    _require(not selected.isna().any().any() and selected.rule_id.eq(RULE).all()
             and selected.signal_name.eq(ws.NAME).all() and selected.eligible.all()
             and selected.timely_proven.all() and selected.reason.eq("ok").all()
             and selected.group.eq(group).all() and selected.trigger.eq(trigger).all()
             and selected.event_id.eq(event).all() and selected.direction.eq(direction).all()
             and selected.strength.eq(direction*selected.alignment).all()
             and selected.intent_id.eq(_intent_ids(selected)).all()
             and selected["rank"].eq(selected.groupby(POOL).cumcount()+1).all()
             and not selected.duplicated(["exchange", "code"]).any(), "资格、顺位或重复键")
    result = []
    for row in selected.to_dict("records"):
        item = Opportunity(*(row[k] for k in KEY), row["board"], int(row["rank"]),
                           row["intent_id"], row["strength"], *(int(row[k]) for k in CLOCK),
                           row["evidence_sha256"], row["window_sha256"], fold, mature_max, test_start)
        item.require_visible(decision_ns)
        result.append(item)
    return tuple(result)


OUTPUTS = ("events", "candidates", "diagnostics")


def _identity(day, pin):
    return dict(day=dev(day), rule=RULE, input_sha256=run._sha(pin), spec=run.SPEC,
                engineering_only=True, kernel=[run.file_sha256(Path(p)) for p in
                                              (__file__, window_join.__file__, run.__file__,
                                               ws.__file__, adapter.__file__)])


def _checked(root, identity, seal=None):
    day = identity["day"]
    marker = root/f"{day}.json"
    _require(not marker.is_symlink(), "非法签收路径")
    doc = json.loads(marker.read_bytes())
    actual = doc.pop("seal")
    _require(actual == run.digest(doc) and (seal is None or actual == seal)
             and doc["identity"] == identity and set(doc["files"]) == set(OUTPUTS), "签收漂移")
    for name in OUTPUTS:
        path = root/f"{day}-{name}.parquet"
        _require(not path.is_symlink() and path.is_file()
                 and run.file_sha256(path) == doc["files"][name]["sha256"], "日片漂移")
    return dict(doc, seal=actual)


def read_candidates(root, day, summary_sha256):
    day = dev(day)
    root = Path(root)
    raw = (root/"summary.json").read_bytes()
    _require(sha256(raw).hexdigest() == run._sha(summary_sha256), "独立入口摘要")
    summary = json.loads(raw)
    _require(day in run.GATE and summary["rule"] == RULE and summary["engineering_only"] is True,
             "非工程日片")
    doc = _checked(root, _identity(day, summary["input_sha256"]), summary["receipts"][day])
    path = root/f"{day}-candidates.parquet"
    x = pd.read_parquet(path, use_threads=False)
    info = doc["files"]["candidates"]
    _require(len(x) == info["rows"] and x.date.eq(day).all()
             and run.file_sha256(path) == info["sha256"], "独立候选回读")
    return x


def _day(args, day):
    identity = _identity(day, args.summary_sha256)
    # 重入同样核对原始签收。没有分片标记时，半写出的数据文件不构成交付。
    x = window_join.read(args.input, day, args.summary_sha256)
    marker = args.out/f"{day}.json"
    if marker.exists():
        return _checked(args.out, identity)
    tables = freeze(x, day)
    files = {}
    for name in OUTPUTS:
        path = args.out/f"{day}-{name}.parquet"
        _require(not path.is_symlink(), "非法分片路径")
        frame = getattr(tables, name)
        raw = frame.to_parquet(index=False, compression="zstd")
        run.atomic_write_bytes(path, raw)
        files[name] = dict(sha256=sha256(raw).hexdigest(), rows=len(frame))
        _require(run.file_sha256(path) == files[name]["sha256"], "分片回读")
    groups = {"-".join(map(str, key)): dict(rows=len(part), eligible=int(part.eligible.sum()),
                                           reasons=part.reason.value_counts().to_dict())
              for key, part in tables.events.groupby(["exchange", "board", "group", "side"])}
    doc = dict(identity=identity, files=files, groups=groups)
    run.sign(marker, dict(doc, seal=run.digest(doc)))
    return _checked(args.out, identity)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--summary-sha256", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    _require(not args.out.resolve().is_relative_to(args.input.resolve()), "输出路径须独立")
    records = {d: _day(args, d) for d in run.GATE}
    totals = {k: sum(doc["files"][k]["rows"] for doc in records.values()) for k in OUTPUTS}
    summary = dict(rule=RULE, engineering_only=True, input_sha256=args.summary_sha256,
                   receipts={d: doc["seal"] for d, doc in records.items()}, **totals)
    path = args.out/"summary.json"
    if path.exists():
        _require(json.loads(path.read_bytes()) == summary, "独立总回执漂移")
    else:
        run.sign(path, summary)
    print(json.dumps(summary, sort_keys=True))
    return summary


if __name__ == "__main__":
    main()
