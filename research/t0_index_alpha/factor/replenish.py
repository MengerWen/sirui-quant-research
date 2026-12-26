"""事前净压力衰减与两侧十档股数恢复。未来数据只供独立的标签接口消费。"""
import argparse
from collections import Counter
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from . import accounting, adapter, day_intents as daily, decay, prior_probes, sources
from . import standalone, window_signal as ws
from .run_window import _require as check, _sha, digest, file_sha256, sign

NAME = "pressure_fade_net_recovery_15s_v1"
STEP = ws.SPAN//2
BIND = sources.KEY + ["rule", "intent_id", "evidence_sha256"]
HISTORY = "6e62d192995552bfa6f63a73f624dbe19826b3fdac9648391bac8bf7b32d0360"


def registration():
    base = daily.contracts()
    source = digest([base["source"], sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()])
    attempts = []
    for side in ("buy", "sell"):
        for hold in daily.HOLDS:
            attempt = dict(source_sha=source, sample="dev425/full_market/"+daily.VERSION,
                           feature=NAME, model="fixed", basket="unallocated",
                           label="net_and_upper_lock_D_minus" if side == "sell" else "net_and_lower_lock_D_plus",
                           parameters=dict(hold_s=hold, side=side, step_ns=STEP),
                           execution="first_fresh_10_levels_3s_to_6s_ack50ms",
                           attempt_id=f"{NAME}/{side}/{hold}")
            attempts.append(dict(attempt=attempt, fingerprint=accounting.fingerprint(attempt)))
    previous = {a["fingerprint"] for a in base["pending"]}
    keys = {a["fingerprint"] for a in attempts}
    check(not keys & previous and len(keys) == len(attempts), "试验身份冲突")
    return dict(inherited=accounting.INHERITED, previous_registration=HISTORY, pending=attempts,
                lane="factor", main_delta=0, factor_delta=0, counted_in_bh=False)


def _context(root, day, pin, roster, manifest):
    folder = daily._path(root, adapter.dev(day))
    context = prior_probes._pinned(daily._path(folder, "context.json"), pin, sealed=False)
    check(set(context) == {"day", "manifest", "book", "industry", "mapping_date"}
          and context["day"] == day and context["manifest"] == manifest, "事前签收身份")
    industry = context["industry"]
    if industry:
        prior = date.fromisoformat(context["mapping_date"])
        check(prior.isoformat() < day and prior.weekday() < 5 and type(industry) is dict
              and set(industry) <= set(roster["sigma_bp"])
              and all(isinstance(v, str) and v.strip() for v in industry.values()), "行业映射越界")
    else:
        check(industry == {} and context["mapping_date"] is None, "行业缺证")
    if context["book"] is None:
        return None, industry
    path = daily._path(folder, "book.parquet")
    with pq.ParquetFile(path) as pf:
        schema = pf.schema_arrow
        check(schema.names == sources.COLUMNS["book"]
              and all(pa.types.is_int64(schema.field(k).type) for k in (*sources.CLOCKS, "bid10", "ask10"))
              and all(pa.types.is_boolean(schema.field(k).type) for k in ("independent_r", "covered"))
              and all(pa.types.is_string(schema.field(k).type) for k in ("date", "code", "exchange")),
              "十档股数契约")
        for i in range(pf.num_row_groups):
            group = pf.metadata.row_group(i)
            stat = group.column(0).statistics
            check(group.num_rows and stat and stat.null_count == 0
                  and stat.min == stat.max == day, "十档单日边界")
    check(file_sha256(path) == _sha(context["book"]), "十档签收摘要")
    frame = sources.read_day(root, day, "book")
    check(file_sha256(path) == context["book"] and frame.date.eq(day).all()
          and frame.code.isin(roster["sigma_bp"]).all()
          and frame.exchange.eq(np.where(frame.code.str.startswith("6"), "XSHG", "XSHE")).all(),
          "十档分区或市场")
    keys = ["code", "source_received_ns"]
    frame = frame.loc[~frame.duplicated(keys, keep=False)].dropna()
    return frame.set_index(keys), industry


def _flow(raw):
    """在已验证的连续窗口上按接收时间分半，保留两个分段的原始金额。"""
    (e, r, t, v, b, a), pos, size = ws._parse(raw.window_path, 6)
    end = pos+size-1
    d = raw.decision_ns.to_numpy(np.int64)
    early = r <= np.repeat(d-STEP, size)
    mid = pos+np.add.reduceat(early.astype(np.int64), pos)-1
    dt, dv = np.diff(t, prepend=0), np.diff(v, prepend=0)
    dt[pos] = dv[pos] = 0
    bid, ask = np.roll(b, 1)/100, np.roll(a, 1)/100
    price = dt/np.maximum(dv, 1)
    weight = np.clip((price-(ask+bid)/2)/((ask-bid)/2), -1, 1)
    signed = dt/1e6*weight
    x = np.add.reduceat(signed*early, pos)
    y = np.add.reduceat(signed*~early, pos)
    total = np.add.reduceat(dt/1e6, pos)
    direction = -np.sign(x)
    drop = np.maximum(0, abs(x)-np.maximum(0, -direction*y))
    fade = np.divide(direction*drop, total, out=np.zeros_like(x), where=total > 0)
    select = np.column_stack((pos, mid, end))
    anchors = d[:, None]-STEP*np.array([2, 1, 0])
    (available,), _, _ = ws._parse(raw.window_available_ns, 1)
    complete = ((mid > pos) & (mid < end) & (available[select] <= anchors).all(axis=1)
                & ((anchors-e[select]) < STEP).all(axis=1))
    return x, y, fade, complete, e[select], r[select], anchors


def _recover(raw, book, e, r, anchors):
    # 对齐逐帧 E/R，拒绝用更早的可用帧填补同键缺失。
    index = pd.MultiIndex.from_arrays([np.repeat(raw.code.to_numpy(), 3), r.ravel()])
    q = book.reindex(index)

    def matrix(key):
        return q[key].to_numpy().reshape(-1, 3)

    a = matrix("feature_available_ns")
    flags = q[["independent_r", "covered"]].eq(True).all(axis=1).to_numpy().reshape(-1, 3)
    ok = ((matrix("event_ns") == e) & (r <= a) & (a <= anchors) & flags).all(axis=1)
    ok &= a[:, 2] <= raw.feature_complete_ns.to_numpy(np.int64)
    changes, history = [], []
    for name, side in zip(("bid10", "ask10"), (0, 1), strict=True):
        qty = matrix(name)
        ladder = raw.window_levels.str.split("/", regex=False).str[side]
        (_, shares), start, _ = ws._parse(ladder, 2)
        ok &= ((qty > 0) & (qty <= (2**63-1)//10**6)).all(axis=1)
        ok &= qty[:, 2] == np.add.reduceat(shares, start)
        lost = qty[:, 0]-qty[:, 1]
        changes.append(np.divide(qty[:, 2]-qty[:, 1], lost, out=np.zeros(len(qty)),
                                 where=lost > 0).clip(0, 1))
        history.append(qty)
    return ok, changes[0]-changes[1], np.column_stack((e, r, a, *history))


def _features(raw, eligible, book):
    out = pd.DataFrame(index=raw.index)
    out["signal_reason"] = "missing_depth"
    for field in ("early_rmb", "late_rmb", "pressure_fade", "recovery", "score"):
        out[field] = np.nan
    out["depth_sha256"] = None
    if not eligible.any():
        return out
    rows = raw.loc[eligible]
    x, y, fade, complete, e, r, anchors = _flow(rows)
    out.loc[rows.index[~complete], "signal_reason"] = "missing_half"
    out.loc[rows.index[complete], ["early_rmb", "late_rmb", "pressure_fade"]] = np.column_stack(
        (x, y, fade))[complete]
    if book is None or book.empty:
        return out
    valid, recovery, history = _recover(rows, book, e, r, anchors)
    valid &= complete
    idx = rows.index[valid]
    out.loc[idx, "signal_reason"] = "ok"
    out.loc[idx, "recovery"] = recovery[valid]
    out.loc[idx, "score"] = adapter._concordance(recovery[valid], fade[valid])
    out.loc[idx, "depth_sha256"] = [digest(v.tolist()) for v in history[valid].astype(np.int64)]
    return out


def _peers(events, name, by):
    group = events.groupby(by, sort=False)["score"]
    count = group.transform("count")-events.score.notna().astype(int)
    events[name+"_n"] = count.astype("Int64")
    events[name+"_mean"] = (group.transform("sum")-events.score.fillna(0))/count.where(count > 0)


def freeze_batch(raw, spec, roster, market, book, industry):
    raw = raw.reset_index(drop=True)
    day = spec["date"]
    origin = digest([daily.VERSION, spec["producer"], market])
    pre = ws.verify(raw, day, market, origin=origin, receipt_tail=True)
    info = spec["markets"][market]
    if not (info["independent_r"] and info["covered"] and info["timezone"] == "Asia/Shanghai"):
        pre.loc[pre.timely_proven, "reason"] = "source_unproved"
        pre["timely_proven"] = False
    # 每股先算一次同步对照，再展开双侧，避免将对侧自身计作同伴。
    x = pre.loc[pre.side.eq("buy")].reset_index(drop=True)
    check(x.code.equals(raw.code) and x.decision_ns.eq(raw.decision_ns.astype("int64")).all(),
          "逐帧对齐")
    extra = _features(raw, x.timely_proven, book)
    keys = [k for k in sources.KEY if k != "side"]
    events = x[keys+["board", "session", "pre_event_ns", "source_received_ns",
                     "feature_available_ns", "window_sha256", "proof_reason"]].join(extra)
    events.loc[~x.timely_proven, "signal_reason"] = x.reason
    events.loc[events.decision_ns >= daily.TAIL, "session"] = "tail"
    events["industry"] = events.code.map(industry).astype("string")
    group = ["date", "exchange", "board", "decision_ns"]
    _peers(events, "board_sync", group)
    _peers(events, "industry_sync", group+["industry"])
    valid = events.score.notna()
    events["evidence_sha256"] = None
    events.loc[valid, "evidence_sha256"] = [
        digest([NAME, w, b]) for w, b in zip(x.evidence_sha256[valid],
                                             events.depth_sha256[valid], strict=True)]
    events.loc[~valid, [*standalone.CLOCK, "window_sha256"]] = pd.NA
    # 上游实测的是原窗口的完成时刻。新规则的组合计算没有独立完成回执。
    events.rename(columns={"feature_available_ns": "window_complete_ns"}, inplace=True)
    events["signal_completion_proven"] = False
    events["arrival_ns"] = events.decision_ns + 3*daily.SEC
    end = events.session.map({"AM": ws.abi.AM_CLOSE_NS, "PM": daily.CLOSE, "tail": daily.CLOSE})
    events["deadline_ns"] = (events.decision_ns + 6*daily.SEC).clip(upper=end-1)
    events["sigma_bp"] = events.code.map(roster["sigma_bp"]).astype(float)
    events["sigma_available_ns"] = pd.Series(roster["available_ns"], index=events.index,
                                              dtype="Int64").where(events.sigma_bp.notna())
    events["amplitude_bp"] = events.score*events.sigma_bp
    both = pd.concat([events.assign(side=side, direction=direction)
                      for side, direction in (("buy", 1), ("sell", -1))], ignore_index=True)
    both["rule"] = NAME
    both["intent_id"] = NAME+standalone._intent_ids(both).str.slice(len(standalone.RULE))
    both["strength"] = both.direction*both.score
    both["eligible"] = both.strength.gt(0)
    both["reason"] = both.signal_reason
    both.loc[both.strength.lt(0), "reason"] = "opposite"
    both.loc[both.strength.eq(0), "reason"] = "neutral"
    take = standalone._priority(both[both.eligible])
    both["rank"] = (take.groupby(standalone.POOL).cumcount()+1).astype("Int64").reindex(both.index)
    return both.sort_values(standalone.POOL+["rank", "code"], ignore_index=True)


def _market(path, market, spec, roster, book, industry):
    expected = {c for c in roster["sigma_bp"] if c.startswith("6") == (market == "XSHG")}
    fixed, last = set(), {}
    for raw in daily._batches(path):
        d = raw.decision_ns.astype("int64")
        grid = d.isin(standalone.SLOTS)
        check(set(raw.code) <= expected and (grid | (d.between(daily.TAIL, daily.CLOSE-1)
              & raw.trigger.eq("-2"))).all(), "名册或时点")
        for t, rows in raw[grid].groupby("decision_ns"):
            check(len(rows) == len(expected) and set(rows.code) == expected, "缺全市场键")
            fixed.add(int(t))
        events = freeze_batch(raw, spec, roster, market, book, industry)
        for row in events[events.side.eq("buy") & events.session.eq("tail")
                          & events.score.notna()].itertuples():
            if row.decision_ns not in standalone.SLOTS:
                check(row.source_received_ns > last.get(row.code, 0), "尾盘重复实收")
                last[row.code] = row.source_received_ns
        yield events
    check(fixed == set(standalone.SLOTS), "缺固定时点")


def _receipt(out, day, pin):
    folder = daily._path(out, adapter.dev(day))
    doc = prior_probes._pinned(daily._path(folder, "receipt.json"), pin, limit=8*2**20)
    check(doc["identity"]["day"] == day and doc["registration"] == registration(),
          "签收日期或内核")
    for item in doc["files"]:
        name = item["file"]
        check(re.fullmatch(r"(?:XSHE|XSHG)-[0-9]{5}\.parquet", name)
              and file_sha256(daily._path(folder, name)) == item["sha256"], "冻结文件漂移")
    return doc


def freeze_day(root, out, day, pin, context_pin):
    day = adapter.dev(day)
    check(not out.resolve().is_relative_to(root.resolve()), "输入输出隔离")
    spec, roster, paths = daily.inputs(root, day, pin)
    book, industry = _context(root, day, context_pin, roster, pin)
    folder = daily._path(out, day)
    folder.mkdir(parents=True, exist_ok=True)
    trials = registration()
    identity = dict(day=day, manifest=pin, context=context_pin, rule=NAME,
                    kernel=digest(trials), batch=daily.BATCH)
    prior_probes._publish(daily._path(folder, "identity.json"), identity)
    marker = daily._path(folder, "receipt.json")
    if marker.exists():
        doc = _receipt(out, day, file_sha256(marker))
        check(identity == doc["identity"], "重入身份")
        return doc
    files, counts, selected = [], Counter(), 0
    for market in daily.MARKETS:
        for i, events in enumerate(_market(paths[market], market, spec, roster, book, industry)):
            selected += int(events.eligible.sum())
            for key, n in events.groupby(["exchange", "board", "session", "side", "reason"]).size().items():
                counts["/".join(map(str, key))] += int(n)
            files.append(daily._write(daily._path(folder, f"{market}-{i:05d}.parquet"), events))
        check(file_sha256(paths[market]) == spec["markets"][market]["sha256"], "事前来源漂移")
    doc = dict(identity=identity, registration=trials, files=files, reasons=dict(counts),
               events=sum(counts.values()), selected=selected, trading_eligible=False)
    sign(marker, dict(doc, seal=digest(doc)))
    return _receipt(out, day, file_sha256(marker))


def requests(out, day, pin):
    doc = _receipt(out, day, pin)
    for part in doc["files"]:
        with pq.ParquetFile(out/day/part["file"]) as pf:
            table = pf.read(use_threads=False)
            for row in table.filter(table["eligible"]).to_pylist():
                check(row["date"] == day and row["rule"] == NAME and row["strength"] > 0
                      and 0 < row["pre_event_ns"] < row["source_received_ns"]
                      <= row["window_complete_ns"] <= row["decision_ns"], "申请身份或时点")
                yield row


def labels(intent, post):
    """按实收的实际退出帧登记锁板。无报价、缺涨跌停依据均不推断锁板。"""
    check(intent["rule"] == NAME and intent["eligible"] is True, "未冻结的申请")
    sell = intent["side"] == "sell"
    limit = post.get("upper_cents" if sell else "lower_cents")
    if limit is not None:
        check(type(limit) is int and 0 < limit <= 10**7, "原价涨跌停")
    result = decay.probe(intent, post)
    for trade in result.values():
        locked = loss = None
        leg = trade["exit"]
        if leg and leg["received"] and limit is not None:
            frame, = (b for b in post["books"] if b["received_ns"] == leg["received"])
            bid, ask = frame["bids"][0][0], frame["asks"][0][0]
            if bid or ask:
                check(max(bid, ask) <= limit if sell else min(p for p in (bid, ask) if p) >= limit,
                      "盘口超出涨跌停")
                locked = (bid == limit and not ask) if sell else (ask == limit and not bid)
                if locked:
                    n = trade["pending"]
                    check(n == trade["entry"]["shares"] > 0 and not leg["shares"], "锁板余股")
                    loss = max(0, (1 if sell else -1)*(limit*n-trade["entry"]["cash"]))
        trade.update(maturity_day=intent["date"], upper_no_repurchase=locked if sell else None,
                     lower_no_sale=locked if not sell else None,
                     D_minus_cents=loss if sell else None, D_plus_cents=loss if not sell else None)
    return result


def inner_labels(days, test_start, out, pins, read_post):
    calibration = decay.inner_days(days, test_start)
    check(set(calibration) == set(pins), "仅限完整内折校准段")
    for day in calibration:
        for intent in requests(out, day, pins[day]):
            key = {k: intent[k] for k in BIND}
            yield intent, labels(intent, read_post(key))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("input", "out"):
        parser.add_argument("--"+name, type=Path, required=True)
    for name in ("day", "manifest-sha256", "context-sha256"):
        parser.add_argument("--"+name, required=True)
    args = parser.parse_args(argv)
    doc = freeze_day(args.input, args.out, args.day, args.manifest_sha256, args.context_sha256)
    print(json.dumps(dict(day=args.day, events=doc["events"], selected=doc["selected"],
                          receipt_sha256=file_sha256(args.out/args.day/"receipt.json"))))
    return doc


if __name__ == "__main__":
    main()
