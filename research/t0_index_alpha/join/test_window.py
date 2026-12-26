"""Raw synthetic windows and clock rejection through settlement."""

from dataclasses import replace

import pandas as pd
import pytest

from research.t0_index_alpha.ledger import account
from research.t0_index_alpha.ledger.__main__ import order

from . import gate as g
from .selector import HeadFirst, rank
from .session import AccountDay, freeze
from .window import depth_frame, verified_view


@pytest.fixture(scope="module")
def parts():
    return g.panel()


def test_matching_single_frame_stays_diagnostic(parts):
    single = g.single_frame()
    assert single.clock_match.all() and single.x_depth_flow.notna().all()
    assert not single.timely_proven.any()
    items = g.prepare(parts, single)[g.DAYS[0]]
    session = g.load(g.DAYS[0], items)
    result = AccountDay(
        account.initial(g.seed()), session, session.new_executor(), "CSI2000"
    ).run(freeze(session, HeadFirst())["F"])
    assert len(result["intents"]) == 200
    assert all(
        row["reject"] == "missing_factor" and not row["requested"]
        for row in result["intents"]
    )
    assert not result["orders"] and result["metrics"]["both_legs_rmb"] == 0
    # A tampered eligibility claim cannot supply missing per-input receipts.
    spoof = single.assign(
        timely_proven=True, source_received_ns=single.observed_received_ns
    )
    assert verified_view(spoof).x_depth_flow.isna().all()


def test_hand_calculation_and_receipt_lag(parts):
    w = g.synthetic_window(g.CODES[0], True)
    frames = list(w.frames)
    # An earlier input finishes processing last. The final quote alone misses this.
    frames[2] = replace(frames[2], available_ns=g.OPEN)
    panel = depth_frame([replace(w, frames=tuple(frames))])
    notional = 51500 * 1001
    d5 = 4975 * 707 + 5025 * 297
    assert panel.signed_flow_15s.iloc[0] == pytest.approx(
        notional / (notional + d5 / 2 + 1000000)
    )
    assert panel.depth_bias.eq(0.4).all()
    assert panel.source_received_ns.eq(frames[-1].received_ns).all()
    assert panel.feature_available_ns.eq(g.OPEN).all()
    items = [
        s
        for s in g.prepare(parts, panel)[g.DAYS[0]]
        if s.code == w.code and s.arm == "F"
    ]
    assert {s.side: s.residual for s in items} == {"buy": 0.4, "sell": -0.4}
    assert all(s.feature_available_ns == g.OPEN and s.window_sha256 for s in items)
    # The same depth with all interval volume at the bid has zero concordance.
    ticks = tuple(
        replace(
            f, turnover_fen=frames[0].turnover_fen + (f.volume - frames[0].volume) * 999
        )
        for f in frames
    )
    reversed_flow = depth_frame([replace(w, frames=ticks)])
    assert (
        reversed_flow.signed_flow_15s.lt(0).all()
        and reversed_flow.x_depth_flow.eq(0).all()
    )


def test_full_stream_integrity():
    w = g.synthetic_window(g.CODES[0], True)
    rows = w.frames

    def changed(**kwargs):
        frames = (*rows[:2], replace(rows[2], **kwargs), *rows[3:])
        return replace(
            w,
            frames=frames,
            receipts=tuple((f.sequence, f.received_ns) for f in frames),
        )

    conflict = changed(
        received_ns=rows[3].received_ns, available_ns=rows[3].available_ns
    )
    windows = [
        conflict,
        replace(w, receipts=conflict.receipts),
        replace(w, frames=rows[1:], receipts=w.receipts[1:]),
        replace(w, frames=rows[:-1]),
        replace(
            w, frames=rows[:2] + rows[3:], receipts=w.receipts[:2] + w.receipts[3:]
        ),
        replace(w, through_ns=g.OPEN - 1),
        changed(event_ns=0),
        changed(received_ns=0),
        changed(received_ns=None),
        changed(available_ns=0),
        changed(available_ns=g.OPEN + 1),
        changed(event_ns=rows[2].received_ns),
        changed(volume=0),
        changed(bids=rows[2].bids[:9]),
    ]
    panel = depth_frame(windows)
    assert len(panel) == 2 * len(windows) and not panel.timely_proven.any()
    assert verified_view(panel).x_depth_flow.isna().all()
    with pytest.raises(ValueError):
        depth_frame([replace(w, date="2025-10-01")])


def test_ingress_checks_proof_and_values(parts):
    frame = g.flow()
    frame["timely_proven"] = frame.timely_proven.astype("boolean")
    cases = [
        ("timely_proven", False),
        ("timely_proven", pd.NA),
        ("source_received_ns", 0),
        ("feature_available_ns", 0),
        ("pre_event_ns", 0),
        ("pre_event_ns", pd.NA),
        ("feature_available_ns", g.OPEN),
        ("source_received_ns", g.OPEN - 39_000_000),
        ("x_depth_flow", -0.75),
        ("depth_bias", 0.0),
        ("signed_flow_15s", 1.0),
        ("window", None),
        ("window", frame.window.iloc[-1]),
    ]
    for i, (field, value) in enumerate(cases):
        frame.at[i, field] = value
    signals = g.prepare(parts, frame)[g.DAYS[0]]
    by_key = {s.key: s for s in signals if s.arm == "F"}
    for i, row in frame.iterrows():
        item = by_key[tuple(row[c] for c in g.model.KEY)]
        assert item.status == ("missing_factor" if i < len(cases) else "ok")
    for col in (
        "timely_proven",
        "source_received_ns",
        "feature_available_ns",
        "pre_event_ns",
        "window",
    ):
        assert verified_view(frame.drop(columns=col)).x_depth_flow.isna().all()


def test_zero_clock_cannot_reach_submit(parts):
    items = g.prepare(parts, g.flow())[g.DAYS[0]]
    s = g.load(g.DAYS[0], items)
    chosen = next(v for v in items if v.arm == "F")
    for field in g.model.CLOCK:
        bad = replace(chosen, **{field: 0})
        with pytest.raises(ValueError):
            rank(HeadFirst(), [bad], g.IDS)
        with pytest.raises(ValueError):
            freeze(replace(s, signals=[bad]), HeadFirst())
    with pytest.raises(ValueError):
        rank(HeadFirst(), [replace(chosen, window_sha256=None)], g.IDS)
    base = order("base", "buy", kind="base", code=g.CODES[0])
    account_day = AccountDay(
        account.initial(g.seed()), s, lambda _: pytest.fail("submitted"), "CSI2000"
    )
    assert account_day.send(replace(base, source_received_ns=0)) == "missing_evidence"
    quotes = dict(s.quotes[g.OPEN])
    quotes[g.STOCKS[0]] = replace(quotes[g.STOCKS[0]], received_ns=0)
    release = replace(
        s.releases[0],
        received=(s.releases[0].received[0], 0),
        published=(s.releases[0].published[0], 0),
    )
    for bad in (replace(s, quotes={g.OPEN: quotes}), replace(s, releases=(release,))):
        day = AccountDay(
            account.initial(g.seed()),
            bad,
            lambda _: pytest.fail("submitted"),
            "CSI2000",
        )
        with pytest.raises(ValueError, match="quote|release"):
            day.run(freeze(s, HeadFirst())["F"])


def test_model_and_frozen_clocks_stay_independent(parts):
    days, pred, audits, verified = parts
    masked = g.prepare(
        (
            days,
            pred.assign(timely_proven=False),
            audits,
            verified.assign(timely_proven=False),
        ),
        g.flow(),
    )
    assert all(s.status != "ok" for s in masked[g.DAYS[0]])
    for col in g.model.CLOCK:
        proof = verified.assign(**{col: 0})
        signals = g.prepare((days, pred, audits, proof), g.flow())[g.DAYS[0]]
        assert all(
            s.status == "missing_evidence" for s in signals if s.arm in ("D", "B")
        )
        with pytest.raises(ValueError, match="timing"):
            g.prepare((days, pred.assign(**{col: 0}), audits, verified), g.flow())
