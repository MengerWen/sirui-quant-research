"""按决策时刻与原始资金预算核对候选和收益。"""
import numpy as np
import pandas as pd
import pytest

from algobench.ml.contracts import ContractError
from algobench.ml.open5m_330_data import selection_set
from algobench.ml.open5m_330_evaluation import pure_long_day, pure_short_day, long_short_day


def test_candidate_membership_is_independent_of_future_entry_and_daily_halt_fields():
    rows = pd.DataFrame(dict(common_universe=[True, True, False],
        entry_trade_present=[True, False, False], halted=[False, True, False]))
    expected = [True, True, False]
    assert selection_set(rows).tolist() == expected
    rows['entry_trade_present'] = ~rows.entry_trade_present
    rows['halted'] = ~rows.halted
    assert selection_set(rows).tolist() == expected


def test_unfilled_slot_keeps_cash_instead_of_reallocating_its_budget():
    result = pure_long_day([3., 2., 1.], [.1, .2, .3], [False, True, True], quantile=.5)
    assert result['long_selected'] == 2
    assert result['long_return'] == pytest.approx(.1)


def test_unpriced_open_position_is_rejected_instead_of_removed_from_denominator():
    with pytest.raises(ContractError, match='valuation'):
        pure_long_day([3., 2., 1.], [np.nan, .2, .3], [True, True, True], quantile=.5)


def test_short_cash_uses_the_original_selected_budget():
    result = pure_short_day([3., 2., 1.], [.1, -.2, -.3], [True, True, False], quantile=.5)
    assert result['short_return'] == pytest.approx(.1)


def test_one_empty_leg_does_not_erase_the_other_legs_profit():
    result = long_short_day([3., 2., 1.], [3., 2., 1.], [.1, .2, -.3],
        [False, False, False], [True, True, True], quantile=.3)
    # 多头名额未成交，空头第三只股票的固定预算仍产生收益。
    assert result['long_short_return'] == pytest.approx(.3)


def test_runtime_keeps_unfilled_candidates_and_marks_their_execution_unavailable(tmp_path, monkeypatch):
    from datetime import date
    from types import SimpleNamespace
    from algobench.ml import open5m_330_runtime as runtime

    day = date(2026, 6, 30)
    panel = pd.DataFrame({'stock_code': ['000001', '000002'], 'f1': [1., 2.]})
    labels = pd.DataFrame(dict(stock_code=panel.stock_code, common_universe=[True, True],
        halted=[False, True], entry_trade_present=[True, False],
        label_valid=[True, False], raw_return=[.1, np.nan],
        no_long=[False, False], no_short=[False, False]))
    (tmp_path / f'date={day.isoformat()}.parquet').touch()
    monkeypatch.setattr(runtime, 'read_hot_day', lambda *args: panel)
    monkeypatch.setattr(runtime.pd, 'read_parquet', lambda *args: labels)
    monkeypatch.setattr(runtime, 'standardize_day_features',
        lambda *args: (panel[['f1']].to_numpy(), {}))
    contract = SimpleNamespace(label=SimpleNamespace(minimum_valid_labels=lambda count: 1))
    block = runtime.load_day_block(contract, hot_root=tmp_path, labels_root=tmp_path,
        trade_date=day, feature_columns=['f1'])
    assert block.stock_codes.tolist() == ['000001', '000002']
    assert block.features[:, 0].tolist() == [1., 2.]
    assert block.no_long.tolist() == [False, True]
    assert block.no_short.tolist() == [False, True]
