"""One-pass, externally frozen snap-v4 diagnostic. No account or execution claims."""

import re
from collections import Counter, defaultdict
from datetime import date
from functools import lru_cache
from hashlib import sha256
from math import isfinite

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from research.t0_track_b import panel_v2_schema as schema
from research.t0_track_b.panel_v4_schema import (
    binary_to_panel_v4_table,
    exit_decision_ns_v4,
)

from .gate import key_for
from .seal import fingerprint, require

CALENDAR = "129ea9b7588bf3cd48d049655cad98b529903941df38d1ea0b99ea0e72efad94"
PRODUCER = "15bdae1729e7143a29bcc5bd1da2a320aa09467f"
GRID = schema.DECISION_CUTOFFS_NS_V2
H = schema.HORIZON_NAMES_V2
M = schema.MINUTE_NS
S = M // 60
TARGETS = tuple(h for h in H if h != "5m")
FIELDS = [
    "code",
    "decision_at_ns",
    "slot_id",
    "trigger_kind",
    "market_board",
    "state_flags",
    "exit_lock_flags",
    "max_feature_available_at_ns",
    "entry_next_snap_avail_ns",
    "pre_bid1",
    "pre_ask1",
    "entry_next_snap_bid1",
    "entry_next_snap_ask1",
    "entry_next_d10_bid_rmb",
    "entry_next_d10_ask_rmb",
    "entry_buy_sweep_extra_bp",
    "entry_sell_sweep_extra_bp",
    "snap_flow_signed_15s",
    "pre_d10_ask_rmb",
] + [
    f"exit_{h}_{k}"
    for h in TARGETS
    for k in (
        "bid1",
        "ask1",
        "next_bid1",
        "next_ask1",
        "next_buy_sweep_extra_bp",
        "next_sell_sweep_extra_bp",
    )
]


@lru_cache(maxsize=108)
def timing(d, h):
    end = exit_decision_ns_v4(d, H.index(h))
    lunch = d < 690 * M and end >= 780 * M
    minutes = (end - d) // M - 90 * int(lunch)
    return end, minutes, lunch, h != "session_end" and minutes < int(h[:-1])


def board(code, market):
    for b, prefix in schema.BOARD_CODES_V2.items():
        if code.startswith(prefix) and market == ("XSHG" if b < 2 else "XSHE"):
            return b
    raise ValueError("venue or code")


def _project(day, market, rc, keys, read):
    key = key_for(day, market, "snap-v4")
    require(rc["date"] == day and rc["market"] == market, "partition")
    raw, meta = read(key, day)
    require(
        len(raw) == rc["parquet_bytes"]
        and sha256(raw).hexdigest() == meta["sha256"] == rc["parquet_sha256"],
        "panel digest",
    )
    f = pq.ParquetFile(pa.BufferReader(raw))
    expected = binary_to_panel_v4_table(day, ["000001"], b"").schema
    # Parquet widens the date dictionary index to int32 on some Arrow versions.
    date_type = f.schema_arrow.field("date").type
    require(
        date_type in (pa.dictionary(pa.int8(), pa.string()), pa.dictionary(pa.int32(), pa.string()))
        and f.schema_arrow.set(0, expected[0]).equals(expected, check_metadata=False)
        and f.schema_arrow.names == expected.names
        and f.schema_arrow.metadata.get(b"t0fp_panel_schema") == b"snap_v4_448b"
        and f.metadata.num_rows == rc["panel_rows"],
        "schema or rows",
    )
    for k in ("identity", "binary_sha256", "input_sha256", "market", "date"):
        require(f.schema_arrow.metadata[("t0fp_" + k).encode()].decode() == rc[k], "producer")
    for group in range(f.metadata.num_row_groups):
        rg = f.metadata.row_group(group)
        stats = rg.column(0).statistics
        require(
            rg.num_rows > 0
            and stats
            and stats.has_min_max
            and stats.null_count == 0
            and stats.num_values == rg.num_rows
            and stats.min == stats.max == day,
            "mixed day",
        )
    codes = pa.array(sorted({c for c, _ in keys}), type=pa.string())
    decisions = pa.array(sorted({d for _, d in keys}), type=pa.int64())
    out = {}
    for batch in f.iter_batches(batch_size=8192, columns=FIELDS, use_threads=False):
        in_grid = pc.and_(
            pc.equal(batch["trigger_kind"], 0), pc.is_in(batch["decision_at_ns"], value_set=decisions)
        )
        rows = batch.filter(
            pc.and_(in_grid, pc.is_in(pc.cast(batch["code"], pa.string()), value_set=codes))
        )
        for r in rows.to_pylist():
            c, d = r["code"], r["decision_at_ns"]
            if (c, d) not in keys:
                continue
            require(
                (c, d) not in out
                and d in GRID
                and r["slot_id"] == GRID.index(d)
                and board(c, market) == r["market_board"],
                "grid identity",
            )
            require(r["max_feature_available_at_ns"] <= d, "future feature")
            out[c, d] = r
    return out


def _mid(r, prefix):
    b, a = r[prefix + "bid1"], r[prefix + "ask1"]
    if b is not None and a is not None and 0 < b < a and isfinite(a):
        return (a + b) / 2


def _clock(r, d):
    t = r["entry_next_snap_avail_ns"]
    if not t or t <= d or t > d + 60 * S:
        return "invalid"
    return "early" if t < d + 3 * S else "late" if t > d + 6 * S else "possible"


def _cost(c, r, side, h):
    buy = side == "buy"
    sign = 1 if buy else -1
    x = "exit_" + h + "_"
    start, end = _mid(r, "pre_"), _mid(r, x)
    c["missing_decision_mid"] += int(not start)
    c["missing_exit_mid"] += int(not end)
    if start and end:
        c["decision_pairs"] += 1
        c["decision_mid_bp"] += sign * (end - start) * 10000 / start
    entry_lock = r["state_flags"] & (
        schema.FLAG_ENTRY_NEXT_BUY_LOCKED if buy else schema.FLAG_ENTRY_NEXT_SELL_LOCKED
    )
    exit_lock = r["exit_lock_flags"] & (schema.exit_next_sell_bit if buy else schema.exit_next_buy_bit)(
        H.index(h)
    )
    c["entry_lock_or_invalid"] += int(bool(entry_lock))
    c["exit_lock_or_invalid"] += int(bool(exit_lock))
    p, q = _mid(r, "entry_next_snap_"), _mid(r, x + "next_")
    c["missing_entry_bbo"] += int(not p)
    c["missing_exit_bbo"] += int(not q)
    amount = r["entry_next_d10_" + ("ask" if buy else "bid") + "_rmb"]
    if amount is not None and isfinite(amount) and amount > 0:
        c["depth_observed"] += 1
        c["entry_depth_rmb"] += amount
        c["thin_entry"] += int(amount < 100000)
    else:
        c["no_depth"] += 1
    ea = r["entry_" + side + "_sweep_extra_bp"]
    eb = r[x + "next_" + ("sell" if buy else "buy") + "_sweep_extra_bp"]
    if any(v is None or not isfinite(v) or v < 0 for v in (ea, eb)):
        c["bad_sweep"] += 1
        return
    if (
        not (start and p and q)
        or entry_lock
        or exit_lock
        or _clock(r, r["decision_at_ns"]) == "invalid"
    ):
        return
    a = r["entry_next_snap_" + ("ask1" if buy else "bid1")]
    b = r[x + "next_" + ("bid1" if buy else "ask1")]
    u, v = a * (1 + sign * ea / 10000), b * (1 - sign * eb / 10000)
    require(min(u, v) > 0, "sweep")
    c["proxy_pairs"] += 1
    c["next_mid_bp"] += sign * (q - p) * 10000 / start
    c["entry_spread_bp"] += sign * (a - p) * 10000 / start
    c["exit_spread_bp"] += sign * (q - b) * 10000 / start
    c["entry_impact_bp"] += a * ea / start
    c["exit_impact_bp"] += b * eb / start
    c["entry_fee_bp"] += u * (0.9 if buy else 5.9) / start
    c["exit_fee_bp"] += v * (5.9 if buy else 0.9) / start
    c["proxy_net_bp"] += (
        sign * (v - u) * 10000 - (0.9 * u + 5.9 * v if buy else 5.9 * u + 0.9 * v)
    ) / start


def _liquidity(i, r, panel):
    if i["shock"] is not True:
        return "unmarked" if i["shock"] is None else "control"
    d = i["decision_at_ns"]
    end, _, lunch, cut = timing(d, "15m")
    if lunch or cut or end not in GRID:
        return "off_grid"
    later = panel.get((i["code"], end))
    if not r or not later:
        return "missing"
    a, b = (t["snap_flow_signed_15s"] for t in (r, later))
    u, v = (t["pre_d10_ask_rmb"] for t in (r, later))
    if any(z is None or not isfinite(z) for z in (a, b, u, v)) or min(u, v) <= 0:
        return "invalid"
    if a <= 0:
        return "nonpositive_base"
    return ("decay" if b < a else "sustain") + ("_rise" if v > u else "_flat_or_down")


def reduce_day(day, market, manifest, expected, read, *, calendar):
    """Consume one pinned daily payload after validating the complete ex-ante key set."""
    require(sha256(("\n".join(calendar) + "\n").encode()).hexdigest() == CALENDAR, "calendar")
    require(
        day in calendar
        and "2024-07-01" <= day <= "2025-09-30"
        and date.fromisoformat(day).isoformat() == day
        and market in ("XSHE", "XSHG")
        and fingerprint(manifest) == expected,
        "identity",
    )
    require(
        set(manifest) == {"day", "market", "producer", "panel", "five_reference", "intents"}
        and (day, market, PRODUCER) == (manifest["day"], manifest["market"], manifest["producer"]),
        "scope",
    )
    five = manifest["five_reference"]
    require(five is None or re.fullmatch("[0-9a-f]{64}", five), "reference")
    intents = manifest["intents"]
    require(isinstance(intents, list), "intent list")
    ids, keys = set(), set()
    for i in intents:
        require(
            set(i) == {"id", "code", "decision_at_ns", "side", "shock"}
            and isinstance(i["id"], str)
            and i["id"]
            and re.fullmatch("[0-9]{6}", i["code"])
            and i["side"] in ("buy", "sell")
            and type(i["decision_at_ns"]) is int
            and i["decision_at_ns"] in GRID
            and (i["shock"] is None or type(i["shock"]) is bool),
            "frozen intent",
        )
        board(i["code"], market)
        ids.add(i["id"])
        keys.add((i["code"], i["decision_at_ns"]))
    require(len(keys) == len(ids) == len(intents), "duplicate intent")
    wanted = keys | {(c, d + 15 * M) for c, d in keys if d + 15 * M in GRID}
    panel = (
        {}
        if not keys or manifest["panel"] is None
        else _project(day, market, manifest["panel"], wanted, read)
    )
    groups, liquidity = defaultdict(Counter), defaultdict(Counter)
    for i in intents:
        code, d, side = i["code"], i["decision_at_ns"], i["side"]
        r = panel.get((code, d))
        key = f"{market}/{schema.BOARD_CODES_V2[board(code, market)]}/{side}/{d}"
        cell = _liquidity(i, r, panel)
        liquidity[key][cell] += 1
        clock = _clock(r, d) if r else "missing"
        key += "/" + clock + "/" + cell
        for h in TARGETS:
            _, minutes, lunch, cut = timing(d, h)
            c = groups[key + "/" + h]
            c.update(intents=1, minutes_sum=minutes, lunch=int(lunch), shortened=int(cut))
            if not r:
                c["missing_key"] += 1
                continue
            c["entry_max_" + _clock(r, d)] += 1
            _cost(c, r, side, h)
    require(
        sum(c["intents"] for c in groups.values()) == len(TARGETS) * len(ids)
        and sum(sum(c.values()) for c in liquidity.values()) == len(ids),
        "lost intent",
    )
    return {
        "day": day,
        "market": market,
        "squeeze": "2024-09-24" <= day <= "2024-10-15",
        "manifest": expected,
        "intents": len(ids),
        "groups": dict(groups),
        "liquidity": dict(liquidity),
        "five_reference": five,
        "actual_exit_depth": None,
        "actual_unclosed": None,
        "exact_entry_clock": None,
        "exact_exit_clock": None,
        "exchange_lock": None,
        "historical_ready": None,
        "passive_fill": None,
        "eligible": False,
        "account_net": None,
        "panel_missing": manifest["panel"] is None,
    }
