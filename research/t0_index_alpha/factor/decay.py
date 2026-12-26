"""冻结之后的主动一手探针。各期限互斥，不能用于账户分配。"""
from collections import Counter, defaultdict
from dataclasses import asdict
from math import isfinite

import pyarrow.parquet as pq

from . import pair_mark, probe_costs, structure_feed, window_signal as ws
from .day_intents import CLOSE, HOLDS, RULES, SEC, read_receipt
from .run_adapter import calendar
from .run_window import _require as check
from .sources import KEY


def requests(out, day, receipt_sha256, rule):
    """先验完当天所有冻结分片，再只交不可变键；不向排序层传递事后内容。"""
    check(rule in RULES, "未登记信号")
    doc = read_receipt(out, day, receipt_sha256)
    flow = rule == ws.NAME
    selected = "eligible" if flow else "pressure_top_"+rule.split("/")[1]
    cols = KEY+["intent_id", "pressure_id", "board", "session", "feature_available_ns",
                "sigma_bp", "sigma_available_ns", "evidence_sha256", "source_received_ns",
                "pre_event_ns", "window_sha256", "direction", "arrival_ns", "deadline_ns",
                "rank", "strength", "pressure", "pressure_rank", selected]
    for part in doc["files"]:
        with pq.ParquetFile(out/day/part["file"]) as pf:
            rows = pf.read(columns=cols, use_threads=False)
            for row in rows.filter(rows[selected]).to_pylist():
                check(row["date"] == day and 0 < row["feature_available_ns"] <= row["decision_ns"],
                      "冻结事件时钟")
                row["rule"] = rule
                if not flow:
                    row["intent_id"] = row["pressure_id"]+"."+rule.split("/")[1]
                    row["rank"] = row["pressure_rank"]
                    row["strength"] = row["pressure"]*row["direction"]
                row["amplitude_bp"] = (row["strength"]*row["sigma_bp"]
                                       if row["sigma_bp"] is not None else None)
                yield row


def _leg(books, d, side, shares, session_end):
    if d+3*SEC >= session_end:
        return None, "session_end"
    chosen = []
    reason = "no_fresh_book"
    for i, book in enumerate(books):
        e, r = book["event_ns"], book["received_ns"]
        if r < d+3*SEC:
            continue
        if r > d+6*SEC or r >= session_end:
            break
        if e <= d:
            continue
        if ((i and books[i-1]["received_ns"] == r)
                or (i+1 < len(books) and books[i+1]["received_ns"] == r)):
            reason = "same_r"
            break
        check(e < r, "实收时钟")
        for k in ("asks", "bids"):
            structure_feed._ladder(book[k], structure_feed.MAX_QTY, k == "asks")
        bid, ask = book["bids"][0][0], book["asks"][0][0]
        check(not bid or not ask or bid < ask, "交叉盘口")
        chosen.append(book)
        break
    leg, prints = pair_mark._leg(dict(decision_ns=d, books=chosen, reason=reason), side, shares)
    probe_costs.prints(prints, side, leg)
    return leg, leg.reason


def probe(intent, post):
    """post 是 exec 按当前冻结键签收的独立、按 R 排序的合并报价窗口。"""
    keys = KEY+["rule", "intent_id", "evidence_sha256"]
    check(all(post[k] == intent[k] for k in keys) and post["covered"] is True
          and post["independent_r"] is True, "事后事件错配或覆盖缺证")
    day = intent["date"]
    d, side = intent["decision_ns"], intent["side"]
    end = ws.abi.AM_CLOSE_NS if d < ws.abi.AM_CLOSE_NS else CLOSE
    check(ws.dev(day) and side in probe_costs.SIDES
          and (ws.abi.AM_OPEN_NS <= d < ws.abi.AM_CLOSE_NS or ws.abi.PM_OPEN_NS <= d < CLOSE),
          "决策时段")
    books = post["books"]
    previous = 0
    for book in books:
        e, r = book["event_ns"], book["received_ns"]
        check(type(e) is type(r) is int and 0 < e < r < 86400*SEC and r >= previous,
              "实收或排序错误")
        previous = r
    lot = 200 if intent["code"].startswith("688") else 100
    entry, why = _leg(books, d, side, lot, end)
    opened = entry.shares if entry else 0
    results = {}
    for seconds in HOLDS:
        t = d+seconds*SEC
        exit_leg, reason = None, "no_entry" if not opened else "odd_lot"
        if opened == lot:
            check(entry.ack <= t, "开仓未确认")
            opposite = "sell" if side == "buy" else "buy"
            exit_leg, reason = _leg(books, t, opposite, opened, end)
        pending = opened-(exit_leg.shares if exit_leg else 0)
        net = None
        if opened and not pending:
            gross = (1 if side == "buy" else -1)*(exit_leg.cash-entry.cash)
            net = gross*probe_costs.CENT-entry.fee-exit_leg.fee
        results[seconds] = dict(entry=asdict(entry) if entry else None,
                                exit=asdict(exit_leg) if exit_leg else None,
                                entry_reason=why, exit_reason=reason, pending=pending,
                                status="pending" if pending else "closed" if opened else "not_opened",
                                net_1e7=net)
    return results


def inner_days(days, test_start):
    """开发日历严格 87+30，外层 22 日一折，尾折自然截短。"""
    days = calendar(days)
    check(test_start in days[117::22], "非外折起点")
    i = days.index(test_start)
    return days[i-30:i]


def inner_decay(days, test_start, out, pins, read_post, rule):
    """只接内折校准段，结果仅描述同组同申请的条件衰减，不选择持有期。"""
    calibration = inner_days(days, test_start)
    check(set(pins) == set(calibration), "校准日不完整或越过内折")
    groups = defaultdict(Counter)
    for day in calibration:
        for row in requests(out, day, pins[day], rule):
            group = "/".join(map(str, (row["exchange"], row["board"], row["session"], row["side"])))
            cell = groups[group]
            cell["requests"] += 1
            key = {k: row[k] for k in KEY+["rule", "intent_id", "evidence_sha256"]}
            # 只向已验签的同日 reader 索取对应键。成交及确认均须当日成熟。
            result = probe(row, read_post(key))
            for hold, trade in result.items():
                cell[f"{hold}/{trade['status']}"] += 1
                cell[f"{hold}/pending_shares"] += trade["pending"]
            sigma = row["sigma_bp"]
            if sigma is None or not isfinite(sigma) or sigma <= 0:
                cell["missing_sigma"] += 1
                continue
            if any(t["status"] != "closed" for t in result.values()):
                continue
            cell["conditional_closed"] += 1
            for hold, trade in result.items():
                cell[f"{hold}/standardized_sum"] += trade["net_1e7"]/(10*trade["entry"]["cash"]*sigma)
    summary = {}
    for group, cell in groups.items():
        n = cell["conditional_closed"]
        mean = {h: cell[f"{h}/standardized_sum"]/n if n else None for h in HOLDS}
        half = None
        if n and mean[HOLDS[0]] > 0:
            half = next((h for h in HOLDS[1:] if mean[h] <= mean[HOLDS[0]]/2), None)
        summary[group] = dict(counts=dict(cell), conditional_mean=mean, first_half_horizon_s=half)
    return dict(rule=rule, calibration=calibration, test_start=test_start, receipt_pins=dict(pins),
                conditional_only=True, non_account=True, groups=summary)
