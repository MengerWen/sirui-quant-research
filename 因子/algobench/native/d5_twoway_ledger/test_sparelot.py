"""[sparelot] v14 合成单元测试：检验 3 户配置、4 项松余额守恒、轮转补手规则、零余额反例与配对压力线性。"""
from exitcapacity_report import contrast_stats
from sparelot_grid import CAP, SPARELOT_ARMS, configs


def test_grid_contract():
    rows = configs()
    assert len(rows) == 3
    assert [r[0] for r in rows] == [a[0] for a in SPARELOT_ARMS]
    for r, a in zip(rows, SPARELOT_ARMS):
        assert r[1] == CAP and r[2] == "morning" and r[3] == "pre" and r[4] == "sz"
        assert abs(r[5] - 0.97) < 1e-12 and r[6] == 1 and r[7] == 5 and r[-1] == a[1]


def test_round_robin_reference_and_zero_slack():
    def rr_allocate(orig_raw, pot, unit, slack, j_begin, j_end):
        raw = list(orig_raw)
        rem = slack
        added_lots = 0
        while True:
            prog = False
            for j in range(j_begin, j_end):
                u = unit[j]
                if u <= 0:
                    continue
                if raw[j] + 100 <= pot[j] and 100 * u <= rem + 1e-9:
                    raw[j] += 100
                    rem -= 100 * u
                    added_lots += 1
                    prog = True
            if not prog:
                break
        return raw, rem, added_lots

    # Zero slack counterexample -> no slot changes
    raw0, rem0, lots0 = rr_allocate([100, 100, 0, 0], [500, 500, 500, 500], [10.0] * 4, 0.0, 2, 4)
    assert raw0 == [100, 100, 0, 0] and lots0 == 0 and rem0 == 0.0

    # Positive slack with rank order + price skip: slot 2 costs 3000/lot, slot 3 costs 1000/lot, slack=4500
    # Round 1: slot 2 +100 (rem=1500), slot 3 +100 (rem=500); Round 2: neither affordable -> stop!
    raw1, rem1, lots1 = rr_allocate([100, 100, 0, 0], [500, 500, 500, 500], [10.0, 10.0, 30.0, 10.0], 4500.0, 2, 4)
    assert raw1 == [100, 100, 100, 100] and lots1 == 2 and abs(rem1 - 500.0) < 1e-9
    # Head slots 0, 1 untouched!
    assert raw1[:2] == [100, 100]


def test_contrast_tick_linearity():
    dates = [f"2024-07-{d:02d}" for d in range(1, 11)]
    st = contrast_stats([0.12] * 10, [0.12] * 10, [0.06] * 10, [0.01] * 10, {"t0_total": [0.12] * 10}, dates)
    assert abs(st["ex_0tick"]["mean_bp"] - 0.12) < 1e-12
    assert abs(st["ex_0_5tick"]["mean_bp"] - 0.09) < 1e-12
    assert abs(st["ex_1_0tick"]["mean_bp"] - 0.06) < 1e-12
    assert abs(st["breakeven_ticks_per_leg"] - 2.0) < 1e-12


if __name__ == "__main__":
    test_grid_contract()
    test_round_robin_reference_and_zero_slack()
    test_contrast_tick_linearity()
    print("test_sparelot.py: all synthetic unit tests passed.")
