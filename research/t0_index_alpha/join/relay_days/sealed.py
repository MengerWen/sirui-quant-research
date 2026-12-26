"""Project approved development records and verify the historical account anchor."""

import gc
from pathlib import Path

from research.t0_index_alpha.capacity import projection
from research.t0_index_alpha.ledger import run

from ..reconcile import read, require
from ..relay_check import demand, morning, source

W15 = Path("/tmp/wenjie-t0ia-join-w15")
GATE = "f4455b8b11f19d7036dc4387fd4623cefc7657bd77811830bb77abe62171385b"
SUMMARY = "5ab03850ca86f8687e49b0eecda76fd6080b19d2b3cf9590f0141d1fe13549c2"
FOCUS = "2024-09-27"
ORDER = "705a233c82f27d5a3e27c65d90935999178c5137cc1a966e120f2a04c70bddef"


def collect(inspect_bundle=None):
    # Both runs project the identical, physically development-only sources.
    days = {str(d): [] for d in projection.DAYS}
    for market, (seal, sha, size, count) in source.PINS.items():
        stem = f"step4b_{market}_signals_bundle"
        manifest = read(source.BASE / (stem + "_manifest.json"), seal)
        p = source.BASE / (stem + ".pkl")
        require(
            manifest["stage"] == "step4-b-signals-bundle-" + market
            and manifest["git_revision"] == source.PRODUCER
            and manifest["files"][p.name]["sha256"] == sha
            and manifest["files"][p.name]["bytes"] == size,
            "producer",
        )
        bundle = source.decode(p, sha, size)
        signals = bundle["w4_sigs"]
        require(len(signals) == count, "population")
        if inspect_bundle is not None:
            inspect_bundle(market, bundle)
        del bundle
        for s in signals:
            require(s.date in days, "unsealed day")
            if s.pool_slice != "CSI2000":
                continue
            sp = s.w4_sizing_spec
            days[s.date].append(
                demand.Idea(
                    market.upper(),
                    str(s.code),
                    s.side,
                    int(s.decision_at_ns),
                    int(s.info_available_at_ns),
                    float(sp.ref_price),
                    float(s.suggested_order_rmb),
                    float(sp.limit_up_px),
                    source.price(s.order_limit_px),
                    source.price(sp.ask1 if s.side == "buy" else sp.bid1),
                    int(s.exit_at_ns),
                )
            )
        del signals
        gc.collect()
    return days


def verify_history(days):
    gate = read(W15 / "gate.json", GATE)
    original = read(W15 / "summary.json", SUMMARY)
    require(
        original["pins"] == dict(gate["pins"], gate_sha=GATE)
        and gate["pins"]["signals"] == {k: list(v) for k, v in source.PINS.items()},
        "W15 pins",
    )
    verified = morning.verify()
    require(run.digest(verified) == run.digest(gate["result"]), "W15 replay")
    for key in morning.feed.DAYS:
        first, early, info = demand.first(days[key])
        signed = original["result"]["days"][key]
        require(signed["first"] == info, "ordered intent mismatch")
        doc = morning.valuation.load_reference(
            morning.ROOT, morning.date.fromisoformat(key), verified[key]["reference"]
        )
        refs = morning.feed.by_code(doc["rows"])
        for name in morning.NAMES:
            anchor = verified[key][name]
            require(signed[name]["morning"] == anchor["stats"], "cash or inventory")
            rows, _ = demand.candidates(key, first, early, anchor, refs)
            for k, quote, daily in (
                ("round", False, False),
                ("day", False, True),
                ("quote_round", True, False),
                ("quote_day", True, True),
            ):
                replay = demand.compare(
                    [x[:3] for x in rows if x[3] or not quote], anchor, daily, quote
                )
                require(
                    run.digest(replay) == run.digest(signed[name]["tests"][k]),
                    "conditional funding",
                )
    focus = original["result"]["days"][FOCUS]
    change = focus["board_T"]["tests"]["quote_round"]["delta"]
    require(
        focus["first"]["order_sha"] == ORDER
        and focus["first"]["stock_days"] == 76
        and change["additional_shares"] == 15990
        and change["displaced_shares"] == 0,
        "W21 link",
    )
    return {
        "matched_account_days": 8,
        "signed_focus": focus,
        "w21_signed_conditional_only": {
            "requested": 15990,
            "entry": 5203,
            "entry_unknown": 10787,
            "exit": 470,
            "exit_unknown": 4733,
        },
        "strict_receipts": None,
    }
