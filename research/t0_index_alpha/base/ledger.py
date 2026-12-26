"""Reconcile signed account-level disclosures, retaining the original NAV denominator."""

import base64
import csv
import hashlib
import json
import math
import sys
from pathlib import Path

DAYS = ("2024-07-01", "2024-07-02", "2024-07-03", "2024-09-30")
FILES = {
    "cashfive": (
        "b21404e593f810795219d8b5fede6aae02b2d924781637c22b9a281e5bf571c2",
        "ce175fc92ee29ec639c510a81b7952b5b7b41ba8c3eb5522b97c677472db996c",
    ),
    "cashbridge": (
        "4eeff9e14246bbd8486adcc60cea1653211ae351ca4a6bc3a6d1097adde98fb0",
        "bdf381710f00e773d9d50c48f5eb3a9ce64569d3ac8331f7755f17bc4127b894",
    ),
    "headfirst": (
        "b35730157030f919b51e642a410f9c73667af411f869545a6dedc7d682a7ade6",
        "6c38a330c00f567e6850bd381a21cfe6bf4a891966926bd449d6f3ba884dfa53",
    ),
}


def require(ok, label):
    if not ok:
        raise ValueError(label)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def packet(root):
    # The signed exports contain only anonymous daily account totals.
    output = {}
    for name, (source, pin) in FILES.items():
        data = (root / name / f"{name}-daily.csv").read_bytes()
        require(sha(data) == source, "unknown daily account file")
        header, *rows = data.splitlines()
        keep = [x for x in rows if x[:10].decode() in DAYS]
        blob = b"\n".join([header, *keep]) + b"\n"
        require(sha(blob) == pin, "slice fingerprint")
        output[name] = base64.b64encode(blob).decode()
    return output


def decode(payload):
    require(payload.keys() == FILES.keys(), "account sources")
    result = {}
    for name, encoded in payload.items():
        blob = base64.b64decode(encoded, validate=True)
        require(sha(blob) == FILES[name][1], "account fingerprint")
        rows = list(csv.DictReader(blob.decode("utf-8-sig").splitlines()))
        require(tuple(r["date"] for r in rows) == DAYS, "account calendar")
        result[name] = rows
    return result


def agree(x, y, tolerance=1e-5):
    require(
        math.isfinite(x) and math.isfinite(y) and abs(x - y) <= tolerance,
        "account mismatch",
    )


def book(row, name, opening):
    def v(field):
        return float(row[f"{name}_{field}"])

    idx = float(row["index2000_bp"])
    prior = v("prev_nav")
    require(prior > 0, "opening NAV")
    if opening is not None:
        agree(prior, opening)
    if name.startswith(("c2_", "c3_")):
        fields = ("cash", "base", "im_beta", "direct", "carry")
        basis = v("basis_bp")
        agree(v("direct_bp") + v("carry_bp"), v("t0_bp"))
        agree(v("cash_bp"), -idx * v("opening_cash_ratio"))
        entry, exit_sell = v("entry_buy"), v("exit_sell")
        agree(entry * 0.00009 + exit_sell * 0.00059, v("cost"))
        agree(entry * 1.00009, v("buy_spent"))
        agree(v("unused") + v("buy_spent"), v("buffer_available"))
        require(-1e-7 <= v("buy_spent") <= v("buy_budget") + 1e-5, "buy funding")
        if name in ("c2_off", "c3_off"):
            for k in (
                "entry_buy",
                "exit_sell",
                "selected_top",
                "carry_abs",
                "direct_bp",
                "carry_bp",
            ):
                agree(v(k), 0)
    elif name.endswith(("_c3", "_c5")):
        fields = ("cash_drag", "base_alpha", "im_beta", "t0_direct", "t0_carry")
        basis = v("im_basis_bp")
        agree(v("entry_buy") * 0.00009 + v("exit_sell") * 0.00059, v("cost_yuan"))
        agree(-idx * v("opening_cash_ratio"), v("cash_drag_bp"))
        if name.startswith("base_"):
            for k in ("entry_buy", "exit_sell", "remaining_names", "t0_tick1_fee_bp"):
                agree(v(k), 0)
    else:
        fields = ("cash_drag", "base_alpha", "im_beta", "t0_direct", "t0_carry")
        basis = v("im_basis_bp")

        def amt(k):
            return v(k + "_fee_incl")

        agree(v("entry_buy_ex_fee") * 1.00009, amt("buy_spent"))
        agree(amt("head_paid") + amt("tail_paid"), amt("buy_spent"))
        agree(
            amt("head_reserved") + amt("tail_reserved") + amt("remaining_slack"),
            amt("budget"),
        )
        require(
            amt("budget") <= amt("buffer") + 1e-5 and amt("remaining_slack") >= -1e-5,
            "reserved",
        )
        for side in ("head", "tail"):
            require(
                0 <= amt(side + "_paid") <= amt(side + "_reserved") + 1e-5, "overfill"
            )
        if name in ("E", "eq2"):
            agree(amt("tail_reserved"), 0)
            agree(v("tail_fills"), 0)
    ex = math.fsum(v(k + "_bp") for k in fields)
    net = ex + basis
    nav = prior * (1 + (idx + net) / 10000)
    agree(nav, v("nav"), 0.01)
    agree(net, v("net_bp"), 1e-7)
    agree(ex, v("ex_bp"), 1e-7)
    return nav, net, ex


def reconcile(tables, slots):
    previous = {}
    proof = []
    for day, cb, hf, cf in zip(
        DAYS, tables["cashbridge"], tables["headfirst"], tables["cashfive"], strict=True
    ):
        require(day == cb["date"] == hf["date"] == cf["date"], "wrong account date")
        agree(float(cb["index2000_bp"]), float(hf["index2000_bp"]))
        agree(float(cb["c3_on_selected_top"]), 0 if day == DAYS[0] else slots[day])
        agree(float(cb["index2000_bp"]), float(cf["index2000_bp"]))
        values = {}
        for arm in ("c3_on", "c3_off", "eq2", "E", "F"):
            row = cb if arm.startswith("c3_") else hf
            opening = None if day == DAYS[-1] else previous.get(arm, 1e8)
            values[arm] = book(row, arm, opening)
            previous[arm] = values[arm][0]
        for arm in ("base_c5", "eq5_c5", "p5_c5", "p5_c3", "base_c3"):
            opening = None if day == DAYS[-1] else previous.get(arm, 1e8)
            values[arm] = book(cf, arm, opening)
            previous[arm] = values[arm][0]
        for old, check in (("c3_on", "p5_c3"), ("c3_off", "base_c3")):
            for left, right in zip(values[old], values[check], strict=True):
                agree(left, right)
        for i, key in ((1, "net"), (2, "ex")):
            agree(
                values["c3_on"][i] - values["c3_off"][i],
                float(cb[f"c3_on_minus_off_{key}_bp"]),
            )
        for a, b, tag in (("E", "eq2", "E_eq2"), ("F", "E", "FE")):
            change = values[a][2] - values[b][2]
            stress = float(hf[a + "_t0_tick1_fee_bp"]) - float(
                hf[b + "_t0_tick1_fee_bp"]
            )
            agree(change, float(hf[tag + "_ex0_bp"]))
            agree(change - stress, float(hf[tag + "_ex1_0t_bp"]))
        proof.append(sha(json.dumps(values, sort_keys=True).encode()))
    return proof


if __name__ == "__main__":
    print(json.dumps(packet(Path(sys.argv[1])), separators=(",", ":")))
