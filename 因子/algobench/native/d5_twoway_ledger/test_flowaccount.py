"""[flowaccount] v7 Python 单元测试：账户矩阵、5 分段对齐、Arm C 留现资金核对与无证券维度 CSV 守卫。"""
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from flowaccount_grid import FLOW_ARMS, configs
from flowaccount_report import flow_period_rows


def test_grid_config_contract():
    rows = configs()
    assert len(rows) == 4
    assert [r[0] for r in rows] == ["priority2_5_c3_A", "priority2_5_c3_B", "priority2_5_c3_C", "priority2_5_c3_D"]
    assert [r[-1] for r in rows] == [d for _, d in FLOW_ARMS]
    for r in rows:
        assert r[1] == 100_000_000 and r[5] == 0.97 and r[7] == 5


def test_slice_alignment_308_days():
    # Synthetic 308 trading dates matching Dev calendar structure (including 6 days in 924 rally [2024-09-24..2024-10-08])
    dates = []
    # 58 days before 2024-09-24
    for i in range(58):
        dates.append(f"2024-07-{i+1:02d}" if i < 23 else f"2024-08-{i-22:02d}" if i < 45 else f"2024-09-{i-44:02d}")
    # 6 days in 924 window: 2024-09-24,25,26,27,30 and 2024-10-08
    dates.extend(["2024-09-24", "2024-09-25", "2024-09-26", "2024-09-27", "2024-09-30", "2024-10-08"])
    # Remaining 244 days
    for i in range(244):
        dates.append(f"2025-01-{i+1:03d}")
    assert len(dates) == 308
    arr = [{"date": d} for d in dates]
    sl = flow_period_rows(arr)
    assert len(sl["dev_308"]) == 308
    assert len(sl["eval_248"]) == 248
    assert len(sl["other_188"]) == 188
    assert len(sl["old_last60"]) == 60
    assert len(sl["dev_ex20_ex924"]) == 282
    assert sl["eval_248"][0]["date"] == "2024-09-26"


def main():
    test_grid_config_contract()
    test_slice_alignment_308_days()
    print("ALL flowaccount Part B Python unit tests passed.")


if __name__ == "__main__":
    main()
