"""Four-day historical index reference. Accept only anonymous ledger metrics."""

import math

from .account import CAPITAL, EPS

DAYS = ("2024-09-25", "2024-09-26", "2024-09-27", "2024-09-30")
ARMS = ("C", "D", "T")
PAIRS = (("T", "C"), ("D", "C"), ("T", "D"))


def number(x):
    if type(x) not in (int, float) or not math.isfinite(x):
        raise ValueError("finite numeric evidence required")
    return x


def agree(x, y):
    if abs(number(x) - number(y)) > EPS:
        raise ValueError("account identity")


def _returns(date, index, m):
    if m is None:
        return None
    if m["date"] != date:
        raise ValueError("misaligned account day")
    prev, close = map(number, (m["prev_nav"], m["close_nav"]))
    if min(prev, close) <= 0:
        raise ValueError("positive NAV required")
    if m.get("net_external_flow") is None:
        return None
    flow = number(m["net_external_flow"])
    pnl = close - prev - flow
    fixed = pnl * 1e4 / CAPITAL
    nav = pnl * 1e4 / prev
    for key, value, scale in (("daily_total_net_bp", fixed, CAPITAL), ("prev_nav_bp", nav, prev)):
        if key in m:
            agree((number(m[key]) - value) * scale / 1e4, 0)
    return {
        "prev_nav": prev,
        "close_nav": close,
        "net_external_flow": flow,
        "pnl": pnl,
        "daily_total_net_bp": fixed,
        "prev_nav_bp": nav,
        "relative_bp": nav - index if index is not None else None,
    }


def _difference(a, b):
    if a is None or b is None:
        return None
    nav_gap = a["prev_nav_bp"] - b["prev_nav_bp"]
    relative = None
    if a["relative_bp"] is not None and b["relative_bp"] is not None:
        relative = a["relative_bp"] - b["relative_bp"]
        agree((relative - nav_gap) * a["prev_nav"] / 1e4, 0)
    opening = a["prev_nav"] - b["prev_nav"]
    flow = a["net_external_flow"] - b["net_external_flow"]
    pnl = a["pnl"] - b["pnl"]
    rate = nav_gap * a["prev_nav"] / 1e4
    carry = opening * b["prev_nav_bp"] / 1e4
    closing = a["close_nav"] - b["close_nav"]
    agree(pnl, rate + carry)
    agree(closing, opening + rate + carry + flow)
    fixed = a["daily_total_net_bp"] - b["daily_total_net_bp"]
    agree(fixed * CAPITAL / 1e4, pnl)
    return {
        "relative_gap_bp": relative,
        "prev_nav_gap_bp": nav_gap,
        "fixed_gap_bp": fixed,
        "pnl_gap": pnl,
        "opening_gap": opening,
        "rate_component": rate,
        "opening_component": carry,
        "external_flow_gap": flow,
        "closing_gap": closing,
    }


def compare_day(date, index2000_bp, metrics):
    """Supply the three same-executor metrics dictionaries keyed C, D and T. Missing arms stay null."""
    if date not in DAYS or metrics.keys() - set(ARMS):
        raise ValueError("unknown date or arm")
    if index2000_bp is not None:
        number(index2000_bp)
    arms = {k: _returns(date, index2000_bp, metrics.get(k)) for k in ARMS}
    return {
        "date": date,
        "index2000_bp": index2000_bp,
        "arms": arms,
        "pairs": {f"{a}-{b}": _difference(arms[a], arms[b]) for a, b in PAIRS},
    }


def compare_four(index2000_bp, metrics):
    """Both maps use exact four-day date keys. Never bridge a missing arm with synthetic zeroes."""
    if set(index2000_bp) != set(DAYS) or set(metrics) != set(DAYS):
        raise ValueError("four-day calendar")
    out = []
    previous = dict.fromkeys(ARMS, CAPITAL)
    for d in DAYS:
        day = compare_day(d, index2000_bp[d], metrics[d])
        for k, m in day["arms"].items():
            if previous[k] is None and m is not None:
                raise ValueError("interrupted account path")
            if m is not None:
                agree(m["prev_nav"], previous[k])
            previous[k] = m["close_nav"] if m else None
        out.append(day)
    return out


SCORE_CONTRACT = "a685414432b1f53215eba3b1e2c42b7142f869b3a3d5a01481254105fa4f9dc5"


def compare_score(index2000_bp, receipt):
    """Consume the verified summary returned by join.score_accounts.paired, never its order files."""
    days = receipt["days"]
    if (
        receipt["experiment"] != "score-v1-d4b-am"
        or receipt["contract_sha256"] != SCORE_CONTRACT
        or receipt["research_only"] is not True
        or receipt["trading_eligible"] is not False
        or type(receipt["synthetic"]) is not bool
        or tuple(x["date"] for x in days) != DAYS
    ):
        raise ValueError("score-v1 receipt")
    inputs = {}
    for x in days:
        a = x["accounts"]
        metrics = {"C": a["off"], "D": a.get("D"), "T": a.get("T")}
        if metrics["C"] is None:
            raise ValueError("missing control")
        count = sum(m is not None for m in metrics.values())
        if x["mode"] != {3: "common", 2: "native_unpaired", 1: "off_only"}[count]:
            raise ValueError("account coverage")
        inputs[x["date"]] = metrics
    checked = compare_four(index2000_bp, inputs)
    for item, x in zip(checked, days, strict=True):
        item["mode"] = x["mode"]
        for key, name in (("T-C", "new_off"), ("D-C", "old_off"), ("T-D", "new_old")):
            pair = item["pairs"][key]
            bridge = x["comparisons"][name]
            if (pair is None) != (bridge is None):
                raise ValueError("missing comparison")
            if pair is not None:
                agree(pair["pnl_gap"], bridge["net_rmb"])
                agree(pair["external_flow_gap"], bridge["external_flow_diff_rmb"])
                agree(pair["rate_component"], bridge["return_effect_rmb"])
                agree(pair["opening_component"], bridge["capital_effect_rmb"])
                agree(pair["fixed_gap_bp"] * CAPITAL / 1e4, number(bridge["fixed_bp"]) * CAPITAL / 1e4)
                left = item["arms"][key[0]]
                agree(
                    (pair["prev_nav_gap_bp"] - number(bridge["return_diff_bp"]))
                    * left["prev_nav"]
                    / 1e4,
                    0,
                )
    return {
        "research_only": True,
        "formal_benchmark": False,
        "synthetic": receipt["synthetic"],
        "source": "shared historical index2000_bp",
        "days": checked,
    }
