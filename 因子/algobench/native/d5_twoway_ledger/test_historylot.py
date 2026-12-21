"""[historylot] v23 Python 合成单元测试：验证四档 W2 网格契约、同格内转配全部反例与保守恒等式。"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from historylot_grid import ALL_SCALES, configs
from historylot_report import BUY_FEE, reference_w2_reallocate_day


def test_grid_contract():
    rows = configs()
    assert len(rows) == 4
    assert [r[1] for r in rows] == [20_000_000, 30_000_000, 50_000_000, 100_000_000]
    for r in rows:
        assert r[2] == "morning" and r[3] == "pre" and r[4] == "sz" and r[5] == 0.98 and r[7] == 5
        assert r[-1] == "priority2_historylotW2"
    assert len(ALL_SCALES) == 4


def _mk(pid, raw, lim, pot, ref):
    return {"id": pid, "raw": raw, "limit": lim, "capacity": pot * lim * (1.0 + BUY_FEE), "ref_price": ref}


def test_warmup_and_noop_rules():
    # n_pool = 200 -> k2=4, k3=6, k4=8, k5=10 (6 tail slots: band0={0,1}, band1={2,3}, band2={4,5})
    tail = [
        _mk(4, 500.0, 10.0, 1000.0, 20.0),  # N, band 0 low
        _mk(5, 200.0, 10.0, 1000.0, 20.0),  # H, band 0 low
        _mk(6, 500.0, 10.0, 1000.0, 20.0),  # N, band 1 low
        _mk(7, 200.0, 10.0, 200.0,  20.0),  # H at full cap (no spare!), band 1 low
        _mk(8, 500.0, 10.0, 1000.0, 5.0),   # N, band 2 high (no H!)
        _mk(9, 200.0, 10.0, 1000.0, 5.0),   # N, band 2 high
    ]
    # 1. Warmup (ready=False): MUST be untouched
    q0, t0 = reference_w2_reallocate_day(tail, {5, 7}, 200, ready=False)
    assert not t0["ready"] and not t0["changed"] and q0 == [o["raw"] for o in tail]

    # 2. Ready=True: ONLY band 0 low transfers (slot 4 N -> slot 5 H); band 1 (full-cap H) & band 2 (no H) untouched!
    q1, t1 = reference_w2_reallocate_day(tail, {5, 7}, 200, ready=True)
    assert t1["ready"] and t1["changed"] and t1["active_cells"] == 1
    assert q1[0] == 100.0 and q1[1] == 600.0  # N keeps 1-lot floor (100), transfers 400 to H (200->600)
    assert q1[2:] == [500.0, 200.0, 500.0, 200.0]  # Other cells untouched (no cross-cell, full-cap H no-op)
    assert abs(t1["w2_tail_reserved_yuan"] - t1["v2_tail_reserved_yuan"]) < 1e-6


def test_n_return_sublot_zero_req_and_missing_ref():
    # Band 0 low: slot 4 (N, raw=500, lim=10, excess=400=4000*fee), slot 5 (H, raw=100, lim=15, pot=200 -> needs 1 lot=1500*fee)
    # After H takes +100 (1500*fee), remaining pool = 2500*fee -> returns +200 to N (100->300), unspent = 500*fee!
    # Band 1 low: slot 6 (N, raw=300, lim=10), slot 7 (H, raw=0 ZERO-REQ!, pot=1000) -> zero-req H untouched -> no-op!
    # Band 2 high: slot 8 (N, raw=400, ref=NaN MISSING-REF!), slot 9 (H, raw=100, lim=10, pot=500, ref=5.0) -> missing-ref untouched -> no-op!
    tail = [
        _mk(4, 500.0, 10.0, 1000.0, 20.0),
        _mk(5, 100.0, 15.0, 200.0,  20.0),
        _mk(6, 300.0, 10.0, 1000.0, 20.0),
        _mk(7, 0.0,   10.0, 1000.0, 20.0),
        _mk(8, 400.0, 10.0, 1000.0, math.nan),
        _mk(9, 100.0, 10.0, 500.0,  5.0),
    ]
    q, t = reference_w2_reallocate_day(tail, {5, 7, 9}, 200, ready=True)
    assert t["active_cells"] == 1 and t["missing_ref_pos_orders"] == 1
    assert q[0] == 300.0 and q[1] == 200.0
    assert q[2:] == [300.0, 0.0, 400.0, 100.0]
    assert t["h_added_lots"] == 1 and t["n_restored_lots"] == 2 and t["n_net_cut_lots"] == 2
    assert abs(t["unspent_cell_residual_yuan"] - 500.0 * (1.0 + BUY_FEE)) < 1e-6
    assert t["w2_tail_reserved_yuan"] < t["v2_tail_reserved_yuan"]


def test_insufficient_supply_noop():
    # N excess = 100 shares @ lim=5 (500*fee), H 1 lot @ lim=10 (1000*fee) -> H gets 0 -> cell MUST remain untouched!
    tail = [
        _mk(4, 200.0, 5.0,  1000.0, 20.0),
        _mk(5, 100.0, 10.0, 1000.0, 20.0),
        _mk(6, 100.0, 10.0, 1000.0, 20.0),
        _mk(7, 100.0, 10.0, 1000.0, 20.0),
        _mk(8, 100.0, 10.0, 1000.0, 5.0),
        _mk(9, 100.0, 10.0, 1000.0, 5.0),
    ]
    q, t = reference_w2_reallocate_day(tail, {5}, 200, ready=True)
    assert not t["changed"] and t["h_added_lots"] == 0 and t["theoretical_supply_yuan"] > 0.0
    assert q == [o["raw"] for o in tail]


if __name__ == "__main__":
    test_grid_contract()
    test_warmup_and_noop_rules()
    test_n_return_sublot_zero_req_and_missing_ref()
    test_insufficient_supply_noop()
    print("test_historylot.py: all synthetic unit tests passed.")
