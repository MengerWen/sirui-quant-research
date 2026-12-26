"""按实收时刻重算 15 秒快照方向。输入为已核验分区的白名单字符串列。"""
from hashlib import sha256

import numpy as np
import pandas as pd

from scripts.t0_stage0_contracts import encode
from .adapter import GRID, PREFIXES, _concordance, abi, dev

NAME = "receipt_book_flow_15s_v1"
SPAN = 15 * abi.SECOND_NS
VALUES = ("bid10_rmb", "ask10_rmb", "depth5_rmb", "signed_rmb", "unsigned_rmb",
          "depth_bias", "flow_15s", "alignment")
COLUMNS = """date exchange code decision_ns trigger event_id pre_event_ns pre_ask_cents
pre_bid_cents proof_group proof_session proof_reason same_r_conflicts excluded_frames
input_frames first_e_ns first_r_ns last_e_ns last_r_ns max_spacing_ns window_proven
window_source_received_ns window_asof_ns window_path window_levels window_sha256""".split()
COLUMNS += ["window_"+k for k in VALUES]
SEQUENCE = ["window_sequences", "window_r_counts", "window_through_ns", "window_available_ns"]
NUM = r"(?:0|[1-9][0-9]{0,18})"
FRAME = rf"(?:{NUM}(?::{NUM}){{5}}\|)"
LEVEL = rf"(?:{NUM}:{NUM}\|){{1,10}}"
MAX_INT = "9223372036854775807"


def _bounded(text, pattern):
    ok = text.str.fullmatch(pattern)
    # fromstring 会把溢出的整数截断到 int64 上界。
    long = text.str.contains(r"[0-9]{19}")
    if long.any():
        ok.loc[long] &= text[long].str.findall(r"[0-9]{19}").map(lambda a: max(a) <= MAX_INT)
    return ok


def _parse(text, width):
    size = text.str.count(r"\|").to_numpy(dtype=np.int64)
    starts = size.cumsum()-size
    raw = "".join(text).translate(str.maketrans(":|", "  "))
    data = np.fromstring(raw, dtype=np.int64, sep=" ").reshape(-1, width)
    return data.T, starts, size


def _book(text, direction, top):
    (p, n), pos, size = _parse(text, 2)
    order = np.diff(p, prepend=0)*direction > 0
    order[pos] = True
    valid = np.logical_and.reduceat(order & (p > 0) & (p <= 10**7) & (n > 0)
                                    & (n <= (2**63-1)//10**6), pos) & (p[pos] == top)
    amount = p.astype(float)*n/100
    first_five = np.arange(len(p))-np.repeat(pos, size) < 5
    return valid, np.add.reduceat(amount, pos), np.add.reduceat(amount*first_five, pos)


def _derive(x, d, start, *, receipt_tail=False):
    (e, r, t, v, b, a), pos, size = _parse(x.window_path, 6)
    end = pos+size-1
    events = np.repeat(np.arange(len(x)), size)
    good = np.full(len(x), "ok", dtype=object)

    def check(ok, why):
        good[(good == "ok") & ~np.asarray(ok)] = why

    def every(ok):
        return np.logical_and.reduceat(ok, pos)

    def matches(col, val):
        return x[col].to_numpy() == val.astype(str)

    check(every((start[events] <= e) & (e < r) & (r <= d[events])), "clock")
    check((r[pos] <= d-SPAN) & (d-SPAN < r[pos+1]), "baseline")
    de, dr, dt, dv = [np.diff(z, prepend=0) for z in (e, r, t, v)]
    de[pos] = dr[pos] = dt[pos] = dv[pos] = 0
    first = np.arange(len(e)) == pos[events]
    check(every(first | (dr != 0)), "same_r")
    check(every(first | ((de > 0) & (dr > 0))), "order")
    for key, value in dict(input_frames=size, first_e_ns=e[pos], first_r_ns=r[pos],
                           last_e_ns=e[end], last_r_ns=r[end], pre_event_ns=e[end],
                           pre_bid_cents=b[end], pre_ask_cents=a[end],
                           max_spacing_ns=np.maximum.reduceat(dr, pos)).items():
        check(matches(key, value), key)
    check(every((b > 0) & (a > b) & (a <= 10**7)), "bbo")
    check(every((dt >= 0) & (dv >= 0) & ((dt == 0) == (dv == 0))
                & (v % 10**6 == 0) & (t % 10**4 == 0) & ((t == 0) == (v == 0))), "counter")
    # 相邻两帧之间可以扫穿一档。仅检查粗量纲，不能把越过买卖一档判为无效。
    pb, pa = np.roll(b, 1)/100, np.roll(a, 1)/100
    price = dt/np.maximum(dv, 1)
    check(every((dv == 0) | ((price >= pb/2) & (price <= pa*2))), "units")
    weight = np.clip((price-0.5*(pb+pa))/np.where(pa > pb, 0.5*(pa-pb), 1.), -1, 1)
    total = np.add.reduceat(dt/1e6, pos)
    signed = np.add.reduceat(dt/1e6*weight, pos)
    bids, asks = x.window_levels.str.split("/", expand=True, regex=False).to_numpy().T
    left, bid, b5 = _book(pd.Series(bids), -1, b[end])
    right, ask, a5 = _book(pd.Series(asks), 1, a[end])
    check(left & right, "ladder")
    depth = (bid-ask)/np.maximum(bid+ask, 0.01)
    flow = signed/np.maximum(total+(b5+a5)/2+10000, 1)
    outputs = dict(zip(VALUES, (bid, ask, b5+a5, signed, total, depth, flow,
                                _concordance(depth, flow)), strict=True))
    for field, val in outputs.items():
        asserted = pd.to_numeric(x["window_"+field], errors="coerce").to_numpy(float)
        check(np.isclose(val, asserted, rtol=1e-12, atol=1e-9 if field.endswith("rmb") else 1e-14),
              field)
    fixed = x.proof_group.isin(["grid", "anchor"]).to_numpy()
    if receipt_tail:
        fixed |= x.proof_group.eq("tail_frame").to_numpy()
    check(np.where(fixed, matches("window_source_received_ns", r[end]) & matches("window_asof_ns", d)
                   & x.window_proven.eq("1"), x.window_proven.eq("0")
                   & x.window_source_received_ns.eq("") & x.window_asof_ns.eq("")), "asof")
    return good, outputs, r[end], e[end], size


def _sequence(x, size, *, measured=False):
    if not set(SEQUENCE).issubset(x):
        return np.full(len(x), "missing_sequence", dtype=object)
    seq, counts = x.window_sequences, x.window_r_counts
    available = x.window_available_ns
    ok = (_bounded(seq, rf"(?:{NUM}\|)+") & seq.str.count(r"\|").eq(size)
          & counts.eq(pd.Series("1|", index=x.index).str.repeat(size)))
    result = np.full(len(x), "sequence_or_collision", dtype=object)
    result[(seq.eq("") | counts.eq("")).to_numpy()] = "missing_sequence"
    clocks = (x.window_through_ns.eq(x.decision_ns) & _bounded(available, rf"(?:{NUM}\|)+")
              & available.str.count(r"\|").eq(size))
    result[(ok & ~clocks).to_numpy()] = "coverage_clock"
    ok &= clocks
    if ok.any():
        (n,), pos, _ = _parse(seq[ok], 1)
        step = np.diff(n, prepend=0) == 1
        step[pos] = n[pos] > 0
        (_, r, *_), _, _ = _parse(x.window_path[ok], 6)
        (a,), _, _ = _parse(available[ok], 1)
        end = x.feature_complete_ns if measured else x.decision_ns
        d = np.repeat(end[ok].to_numpy(np.int64), size[ok])
        clock = np.logical_and.reduceat((r <= a) & (a <= d), pos)
        valid = np.logical_and.reduceat(step, pos)
        result[np.flatnonzero(ok)[valid]] = np.where(clock[valid], "ok", "coverage_clock")
    return result


def verify(rows, day, market, *, origin="synthetic", receipt_tail=False):
    """在签收后按批复算。分区或主键错误整片拒收，局部证据错误保留双向行。"""
    boards = {"XSHE": (2, 3), "XSHG": (0, 1)}[market]
    cols = COLUMNS + [c for c in SEQUENCE if c in rows]
    x = rows[cols].reset_index(drop=True).fillna("")
    if receipt_tail:
        completed = rows["feature_complete_ns"].reset_index(drop=True).fillna("")
        x["feature_complete_ns"] = completed.where(completed.str.fullmatch("[1-9][0-9]{0,13}"), "0")
    if (not x.date.eq(dev(day)).all() or not x.exchange.eq(market).all()
            or not x.code.str.fullmatch("[0-9]{6}").all()
            or not x.decision_ns.str.fullmatch("[1-9][0-9]{0,13}").all()
            or x.duplicated(["code", "decision_ns"]).any()):
        raise ValueError("分区或事件键错误")
    board = np.select([x.code.str.startswith(PREFIXES[i]) for i in boards], boards, -1)
    if (board < 0).any():
        raise ValueError("证券市场错配")
    d = x.decision_ns.to_numpy(np.int64)
    am = (d >= abi.AM_OPEN_NS) & (d < abi.AM_CLOSE_NS)
    pm = (d >= abi.PM_OPEN_NS) & (d < abi.PM_AUCTION_NS)
    start = np.where(am, abi.AM_OPEN_NS, abi.PM_OPEN_NS)
    session = np.select([am, pm], ["AM", "PM"], "outside")
    grid, anchor = np.isin(d, GRID), d == abi.OPEN5M_TIMELY_CUTOFF_NS
    slot = np.maximum(0, np.searchsorted(GRID, d, side="right")-1)
    group = np.select([grid, anchor, x.trigger.eq("-2"), x.trigger.eq("-3")],
                      ["grid", "anchor", "tail_frame", "frozen"], "dynamic")
    event = "v4_"+pd.Series(slot).astype(str)+"_"+x.trigger
    event = np.select([anchor, d == GRID[1]], ["open_093505", "open"], event)
    out = pd.DataFrame(dict(date=day, exchange=market, code=x.code, decision_ns=d, board=board,
                            event_id=event, signal_name=NAME, trigger=x.trigger, group=group,
                            session=session, proof_reason=x.proof_reason, reason="ok",
                            window_sha256=x.window_sha256, input_frames=x.input_frames))
    flag = x.trigger.str.fullmatch(r"(?:[1-9]|[1-5][0-9]|6[0-3])")
    expected = np.select([grid, anchor, group == "tail_frame", group == "frozen"],
                         [x.trigger.eq("0"), x.trigger.eq("-1"), x.trigger.eq("-2"),
                          x.trigger.eq("-3")], flag)

    def reject(mask, why):
        out.loc[mask & out.reason.eq("ok"), "reason"] = why

    reject(~(am | pm) | (d-SPAN < start) | x.proof_session.ne(session), "session")
    reject(~expected | x.proof_group.ne(group) | x.event_id.ne(x.decision_ns), "decision")
    if receipt_tail:
        completed = x.feature_complete_ns.to_numpy(np.int64)
        reject((completed == 0) | (completed > d)
               | ((group == "tail_frame") & (completed != d)), "completion")
    reject(x.same_r_conflicts.ne("0") | x.excluded_frames.ne("0"), "excluded_or_conflict")
    reject(x.proof_reason.ne("ok"), "unproved")
    reject(~_bounded(x.window_path, FRAME+"{2,}") |
           ~_bounded(x.window_levels, LEVEL+"/"+LEVEL), "format")
    digest = [sha256((p+"#"+l).encode()).hexdigest()
              for p, l in zip(x.window_path, x.window_levels, strict=True)]
    reject(x.window_sha256.ne(digest), "digest")
    out[list(VALUES)] = np.nan
    out["path_verified"] = False
    for c in ("pre_event_ns", "source_received_ns", "feature_available_ns"):
        out[c] = pd.Series(pd.NA, index=x.index, dtype="Int64")
    i = out.index[out.reason.eq("ok")]
    if len(i):
        why, values, r, e, size = _derive(x.loc[i], d[i], start[i], receipt_tail=receipt_tail)
        valid = why == "ok"
        out.loc[i[valid], "path_verified"] = True
        for name, v in values.items():
            out.loc[i[valid], name] = v[valid]
        sequence = _sequence(x.loc[i], size, measured=receipt_tail)
        allowed = grid | anchor
        if receipt_tail:
            allowed |= (group == "tail_frame") & (d >= 52500*abi.SECOND_NS) & pm
        why = np.where(valid, np.where(allowed[i], sequence, "trigger_unproved"), why)
        out.loc[i, "reason"] = why
        ok = why == "ok"
        for c, v in zip(("pre_event_ns", "source_received_ns", "feature_available_ns"),
                        (e, r, completed[i] if receipt_tail else d[i]), strict=True):
            out.loc[i[ok], c] = v[ok]
    # 传输文件摘要独立验签。逐行身份只取决策前证据，买卖共用同一个盘口窗口。
    signed = ["code", "decision_ns", "trigger", "proof_group", "window_sha256",
              "window_asof_ns", "window_source_received_ns", *[k for k in SEQUENCE if k in x]]
    prefix = [NAME, SPAN, day, market, origin]
    if receipt_tail:
        signed.append("feature_complete_ns")
    valid = out.path_verified
    out["evidence_sha256"] = pd.Series(None, index=x.index, dtype=object)
    out.loc[valid, "evidence_sha256"] = [
        sha256(encode([*prefix, *row])).hexdigest()
        for row in x.loc[valid, signed].itertuples(index=False, name=None)]
    out["timely_proven"] = out.reason.eq("ok")
    both = pd.concat([out.assign(side=side) for side in ("buy", "sell")], ignore_index=True)
    direction = np.where(both.side.eq("buy"), 1, -1)
    both["strength"] = direction*both.alignment
    both["candidate"] = both.strength.gt(0)
    both["request"] = both.timely_proven & both.candidate
    both["depth_only"] = both.timely_proven & (direction*both.depth_bias > 0)
    both["flow_only"] = both.timely_proven & (direction*both.flow_15s > 0)
    return both
