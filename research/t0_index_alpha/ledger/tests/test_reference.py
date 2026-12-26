import hashlib
import json
from unittest.mock import patch

import pytest

from research.t0_index_alpha.ledger import reference as ref
from research.t0_index_alpha.ledger import reference_gate as gate
from research.t0_index_alpha.ledger.run import digest

DATES = ref.DAYS
INDEX = dict.fromkeys(DATES, 50)


def metric(d, prev, pnl, flow=0):
    return {
        "date": d,
        "prev_nav": prev,
        "close_nav": prev + pnl + flow,
        "net_external_flow": flow,
        "daily_total_net_bp": pnl / 10000,
        "prev_nav_bp": pnl * 1e4 / prev,
    }


def test_common_index_cancels_but_external_flow_and_prev_nav_do_not():
    d = DATES[1]
    m = {
        "C": metric(d, 100_000_000, 1_000_000, 500),
        "D": metric(d, 105_000_000, 1_050_000),
        "T": metric(d, 110_000_000, 2_200_000, -500),
    }
    result = ref.compare_day(d, 75, m)
    assert result["arms"]["T"]["relative_bp"] == 125
    pairs = result["pairs"]
    assert pairs["T-C"] == {
        "prev_nav_gap_bp": 100,
        "relative_gap_bp": 100,
        "fixed_gap_bp": 120,
        "pnl_gap": 1_200_000,
        "opening_gap": 10_000_000,
        "rate_component": 1_100_000,
        "opening_component": 100_000,
        "external_flow_gap": -1000,
        "closing_gap": 11_199_000,
    }
    assert pairs["D-C"]["relative_gap_bp"] == 0 and pairs["D-C"]["fixed_gap_bp"] == 5
    assert pairs["T-D"]["fixed_gap_bp"] == 115
    assert ref.compare_day(d, -100, m)["pairs"] == pairs
    no_index = ref.compare_day(d, None, m)
    assert no_index["arms"]["T"]["relative_bp"] is None
    assert no_index["pairs"]["T-C"]["relative_gap_bp"] is None
    assert no_index["pairs"]["T-C"]["fixed_gap_bp"] == 120
    del m["D"]["net_external_flow"]
    assert ref.compare_day(d, 75, m)["pairs"]["T-D"] is None


@pytest.mark.parametrize(
    "field,bad",
    [
        ("date", "2024-10-01"),
        ("prev_nav", 0),
        ("net_external_flow", float("nan")),
        ("daily_total_net_bp", 1),
        ("prev_nav_bp", 1),
    ],
)
def test_metric_identity(field, bad):
    d = DATES[0]
    m = metric(d, ref.CAPITAL, 0)
    m[field] = bad
    with pytest.raises(ValueError):
        ref.compare_day(d, 20, {"T": m})


def example():
    days = []
    for i, d in enumerate(DATES):
        accounts = {"off": metric(d, ref.CAPITAL, 0), "T": metric(d, ref.CAPITAL, 0)}
        if not i:
            accounts["D"] = metric(d, ref.CAPITAL, 0)
        zero = dict.fromkeys(
            (
                "net_rmb",
                "external_flow_diff_rmb",
                "return_effect_rmb",
                "capital_effect_rmb",
                "fixed_bp",
                "return_diff_bp",
            ),
            0,
        )
        days.append(
            {
                "date": d,
                "accounts": accounts,
                "mode": "native_unpaired" if i else "common",
                "comparisons": {
                    "new_off": zero,
                    "old_off": None if i else zero,
                    "new_old": None if i else zero,
                },
            }
        )
    return {
        "experiment": "score-v1-d4b-am",
        "research_only": True,
        "trading_eligible": False,
        "contract_sha256": ref.SCORE_CONTRACT,
        "synthetic": True,
        "days": days,
    }


def test_score_summary_zero_distinct_from_missing_and_no_restart():
    r = example()
    rows = ref.compare_score(INDEX, r)["days"]
    assert rows[0]["pairs"]["T-D"]["fixed_gap_bp"] == 0
    assert rows[1]["pairs"]["T-D"] is None and rows[1]["pairs"]["D-C"] is None
    assert rows[1]["pairs"]["T-C"]["fixed_gap_bp"] == 0
    r["days"][-1]["accounts"]["D"] = metric(DATES[-1], ref.CAPITAL, 0)
    r["days"][-1]["mode"] = "common"
    with pytest.raises(ValueError, match="interrupted"):
        ref.compare_score(INDEX, r)


def test_wrong_flow_or_inconsistent_join_comparison():
    r = example()
    r["days"][0]["accounts"]["T"] = metric(DATES[0], ref.CAPITAL, 0, -1)
    with pytest.raises(ValueError, match="identity"):
        ref.compare_score(INDEX, r)
    r = example()
    r["days"][0]["comparisons"]["new_off"]["fixed_bp"] = 1
    with pytest.raises(ValueError, match="identity"):
        ref.compare_score(INDEX, r)
    with pytest.raises(ValueError, match="four-day"):
        ref.compare_four({}, {})


def test_stream_only_target_index_no_account_columns(tmp_path, monkeypatch):
    base = {"origin": gate.BASE, "source": {}}
    sizes = {}
    monkeypatch.setattr(gate, "SIZES", sizes)

    def make(k, rows):
        path = tmp_path / k / (k + "-daily.csv")
        path.parent.mkdir(exist_ok=True)
        raw = ("date,index2000_bp,nav\n2024-09-24,invalid,poison\n" + rows).encode()
        path.write_bytes(raw)
        base["source"][k] = hashlib.sha256(raw).hexdigest()
        sizes[k] = len(raw)
        return path

    rows = "".join(f"{d},50,poison\n" for d in DATES)
    for k in ("a", "b", "c"):
        path = make(k, rows)
    assert gate.reference(tmp_path, base) == INDEX
    path.write_bytes(path.read_bytes().replace(b"50", b"51"))
    with pytest.raises(ValueError, match="unverified"):
        gate.reference(tmp_path, base)
    make("c", rows.replace("50", "51"))
    with pytest.raises(ValueError, match="disagreement"):
        gate.reference(tmp_path, base)
    make("c", rows * 2)
    with pytest.raises(ValueError, match="duplicate"):
        gate.reference(tmp_path, base)


def test_atomic_resume_and_changed_source(tmp_path):
    target = tmp_path / "receipt.json"
    data = ref.compare_score(INDEX, example())
    with (
        patch("research.t0_index_alpha.ledger.run.os.replace", side_effect=OSError("stop")),
        pytest.raises(OSError),
    ):
        gate.save(target, data)
    assert not target.exists()
    assert gate.save(target, data) == gate.save(target, data) == digest(data)
    assert json.loads(target.read_bytes())["body"] == data
    with pytest.raises(ValueError, match="changed"):
        gate.save(target, {"new": True})


def test_availability_separates_prior_from_session_and_never_imputes_basis():
    body = {
        "dates": [DATES[-1]],
        "prior_dates": [DATES[-2]],
        "manifest_sha256": gate.MANIFEST,
        "daily_sha256": gate.SLICE,
        "executable": False,
        "filled": 0,
        "reentry": True,
    }
    receipt = {"diagnostic": {"body": body, "sha256": digest(body)}}
    catalog = {
        "slices": {"futures_daily": {"sha256": gate.SLICE, "read_only": True, "max_date": "2025-09-30"}}
    }
    days = gate.availability(receipt, catalog)
    assert [x["im_settlement_evidence"] for x in days.values()] == [
        "catalog_only",
        "catalog_only",
        "w3_prior_only",
        "w3_session",
    ]
    assert all(
        x[k] is None
        for x in days.values()
        for k in (
            "im_settlement",
            "basis_net",
            "csi1000_return",
            "published_expiry",
            "post_decision_fills",
            "rebalance",
            "corporate_actions",
        )
    )
    catalog["slices"]["futures_daily"]["max_date"] = "2025-10-01"
    with pytest.raises(ValueError, match="diagnostic"):
        gate.availability(receipt, catalog)


def test_fixed_inventory_reconciliation_and_reference_gap_is_not_a_trade():
    pins = {
        "initial_sha256": "seed",
        "valuation_git": "v",
        "synthetic": False,
        "days": {d: {"end": d, "reference": d} for d in DATES},
        "off_nav_fen": dict.fromkeys(DATES, ref.CAPITAL * 100),
    }
    value = {
        "initial": "seed",
        "sha": "v",
        "days": [
            {
                "date": d,
                "end_sha256": d,
                "reference_sha256": d,
                "nav_fen": ref.CAPITAL * 100,
                "price_change_fen": 0,
                "reference_gap_fen": -10000,
                "reference_mismatches": 1,
            }
            for d in DATES
        ],
    }
    verified = {
        "quarantine": True,
        "total": 4,
        "days": [{"date": d, "bp": 0.0001, "increment": 1} for d in DATES],
    }
    rows = gate._prior_pair(INDEX, pins, verified, value)
    assert rows[-1]["on_derived"]["close_nav"] == ref.CAPITAL + 4
    assert rows[-1]["off"]["relative_bp"] == -50
    value["days"][0]["nav_fen"] += 1
    with pytest.raises(ValueError, match="inventory"):
        gate._prior_pair(INDEX, pins, verified, value)
