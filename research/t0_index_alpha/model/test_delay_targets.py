"""Contract tests using only generated order books and predictors."""

from copy import deepcopy

import pandas as pd
import pytest

from . import delay_probe as probe
from . import delay_targets as dt

DAY = "2024-01-02"
CODE = "000001"


@pytest.fixture(scope="module")
def engine():
    return probe.preflight()[0]


def label(engine, doc):
    return dt.target(engine, DAY, CODE, doc, set(dt.registration()["calendar"]))


def test_pair_charges_the_actual_sweeps_once(engine):
    result = label(engine, probe.example(DAY, CODE))
    assert result["reason"] == "closed" and result["pending"] == 0
    assert result["impact_fen"] == 160
    assert result["fee_1e7"] == 100080 * 9 + 100520 * 59
    assert result["gross_top_bp"] == pytest.approx(600 / 100400 * 10000)
    assert result["net_depth_bp"] == pytest.approx(
        (440 - (100080 * 9 + 100520 * 59) / 100000) * 10000 / 100400
    )


def test_explicit_zero_and_unresolved_exposure(engine):
    x = probe.example(DAY, CODE)
    x["entry"]["limit_fen"] = 995
    x.pop("exit")
    z = label(engine, x)
    assert z["reason"] == "zero_fill" and z["net_depth_bp"] == z["gross_top_bp"] == 0
    x = probe.example(DAY, CODE)
    x["exit"]["frames"] = []
    assert (
        label(engine, x)["pending"] == 100 and label(engine, x)["net_depth_bp"] is None
    )
    x = probe.example(DAY, CODE)
    x["exit"]["limit_fen"] = 1006
    z = label(engine, x)
    assert (
        z["pending"] == 60
        and z["gross_top_bp"] is None
        and z["reason"] == "partial_exit"
    )
    x["entry"]["limit_fen"] = 1000
    assert label(engine, x)["pending"] == 40


@pytest.mark.parametrize(
    "kind",
    [
        "date",
        "late",
        "missing",
        "collision",
        "early",
        "incomplete",
        "price",
        "rollover",
        "basis",
        "old_arrival",
    ],
)
def test_clock_and_maturity_firewall(engine, kind):
    x = probe.example(DAY, CODE)
    a = x["entry"]
    f = a["frames"][0]
    if kind == "date":
        a["date"] = "2025-10-01"
    if kind == "late":
        f["r"] = dt.OPEN + 6 * dt.NS + 1
    if kind == "missing":
        a["frames"] = []
    if kind == "collision":
        a["frames"].append(dict(f, e=f["e"] + 1))
    if kind == "early":
        x["mature_ns"] = dt.EXIT + 3 * dt.NS
    if kind == "incomplete":
        a["complete"] = False
    if kind == "price":
        a["limit_ready_ns"] = dt.OPEN + 1
    if kind == "rollover":
        x["mature_date"] = "2025-10-01"
    if kind == "basis":
        a["independent_receive"] = False
    if kind == "old_arrival":
        f["r"] = dt.DECISION + 3 * dt.NS
    if kind in ("date", "early", "rollover"):
        with pytest.raises(ValueError):
            label(engine, x)
    else:
        z = label(engine, x)
        assert z["net_depth_bp"] is None and z["opened"] is None


def test_first_batch_no_cherry_picking_and_end_inclusive(engine):
    x = probe.example(DAY, CODE)
    f = x["entry"]["frames"][0]
    last = deepcopy(f)
    last["r"] = dt.OPEN + 6 * dt.NS
    x["entry"]["frames"] = [last]
    assert label(engine, x)["reason"] == "closed"
    f["reason"] = "bad"
    x["entry"]["frames"].append(f)
    assert label(engine, x)["reason"] == "entry_invalid_frame"


def test_ordering_and_original_slot():
    a = dt.DECISION

    def stamp(r, f, p, t):
        return dt.timing(dict(zip(dt.CLOCKS, [r, f, p, t])))

    assert stamp(a, a, a, a) == "same_tick"
    assert stamp(a, a, a + 1, dt.OPEN) == "ordered"
    assert stamp(a, a, None, a) == "unknown"
    assert stamp(a, a, a - 1, a) == "out_of_order_or_late"
    assert stamp(a, a, a + 1, dt.OPEN + 1) == "out_of_order_or_late"
    assert stamp(a, a - 1, a + 1, dt.OPEN) == "out_of_order_or_late"
    assert a - 5 * dt.NS < dt.OPEN < dt.OPEN + 3 * dt.NS


def test_same_keys_poison_and_boundaries(engine):
    def run(poison):
        g = probe.Fixture()

        def inputs(day):
            x = g.inputs(day)
            if poison:
                x["halted"] = True
                x["volume"] = 0
                x["exit_mid"] = 1e12
                x["net_depth_bp"] = 1e8
                x["label_valid"] = False
            return x

        pred, audit = dt.fit_pair(
            engine, 0, 121, probe.FEATURES, inputs, g.labels, dt.PIN
        )
        assert len(g.loaded) == 121 and len(g.target_days) == 117 and len(pred) == 288
        assert audit["held_out"] == dict.fromkeys(g.days[117:121], 12)
        assert not pred.usable.any() and pred.score_bp.isna().all()
        assert pred.prediction_completed_ns.isna().all() and pred.rank_ns.isna().all()
        assert (
            sum(b["core"]["purged"] + b["val"]["purged"] for b in audit["boards"]) == 4
        )
        assert all(
            b["core"]["mature_max"] < g.days[87]
            and b["val"]["mature_max"] < g.days[117]
            for b in audit["boards"]
        )
        return pred

    pd.testing.assert_frame_equal(run(False), run(True), check_exact=True)


def test_date_gate_before_read(engine):
    def blocked(*args):
        raise AssertionError

    for fold, stop in [(14, 426), (-1, 120), (0, 140)]:
        with pytest.raises(ValueError):
            dt.fit_pair(engine, fold, stop, probe.FEATURES, blocked, blocked, dt.PIN)
    with pytest.raises(ValueError):
        dt.fit_pair(
            engine, 0, 121, ["x_future"] + probe.FEATURES[1:], blocked, blocked, dt.PIN
        )
    with pytest.raises(ValueError):
        dt.feature_names(b"{}")


def test_empty_intents_preserve_days(engine):
    g = probe.Fixture()
    pred, summary = dt.fit_pair(
        engine,
        0,
        121,
        probe.FEATURES,
        lambda day: g.inputs(day).iloc[:0],
        lambda day: {},
        dt.PIN,
    )
    assert pred.empty and summary["held_out"] == dict.fromkeys(g.days[117:121], 0)


def test_checkpoint_reentry(tmp_path, monkeypatch):
    rp, plan = probe.preflight()
    original = probe.immutable

    def fail(path, obj, *args):
        if path.name == "audit.json":
            raise InterruptedError
        return original(path, obj, *args)

    monkeypatch.setattr(probe, "immutable", fail)
    with pytest.raises(InterruptedError):
        probe.gate(tmp_path, rp, plan)
    assert not (tmp_path / "gate.json").exists()
    stamp = (tmp_path / "events.json").stat().st_mtime_ns
    monkeypatch.setattr(probe, "immutable", original)
    pin = probe.gate(tmp_path, rp, plan)
    assert (tmp_path / "events.json").stat().st_mtime_ns == stamp
    monkeypatch.setattr(dt, "fit_pair", lambda *args: pytest.fail("refit"))
    assert pin == probe.gate(tmp_path, rp, plan, True) == probe.gate(tmp_path, rp, plan)
    with pytest.raises(ValueError):
        probe.gate(tmp_path, rp, dict(plan, trial_sha256="bad"))
    (tmp_path / "events.json").write_bytes(b"[]")
    with pytest.raises(ValueError):
        probe.gate(tmp_path, rp, plan, True)


def test_head_coverage_can_move_without_reranking():
    from .delay_joint import split_head

    # Half exposure to each of two names with opposite outcomes. Only one has a prior cost.
    assert split_head(0, 10, 10) == {"rankhead": 10, "pure_head": 0, "elig_head": 10}
