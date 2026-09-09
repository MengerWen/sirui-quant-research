import numpy as np
import pandas as pd

from algobench.c33_analysis import analyze_day


def test_six_modules_include_independent_amount_liquidity_and_prior_waves():
    rows = []
    for second in [0, 1, 2]:
        for code, qty in [('000001', 100), ('000002', 200)]:
            rows.append(dict(date='2026-04-01', code=code, channel_no=1, order_id=len(rows), seq=len(rows),
                             ts=pd.Timestamp('2026-04-01 09:30') + pd.Timedelta(second, 's'), qty=qty, side='B',
                             amount_limit=1000., amount_mid=1000., q_volume_1000ms=.1,
                             q_depth_opponent_best_0ms=.2, spread_0ms=1., depth_0ms=10000.,
                             volume_1000ms=1000., rv_10s=np.nan, rv_60s=np.nan))
    receipts = []
    result = analyze_day(pd.DataFrame(rows), reference_sink=receipts.append)
    assert len(receipts) == 1 and receipts[0]['native_table_comparisons']
    assert result['qty_pairs_exact'].pair_count.sum() == 0
    scale = result['scale_pair_distances']
    assert scale.loc[scale.scale_definition.eq('amount_limit') & scale.time_tolerance_ms.eq(20)
                     & scale.scale_tolerance_bps.eq(100) & scale.side_relation.eq('BB'), 'pair_count'].iloc[0] == 3
    t = result['pair_recurrence']
    assert t.loc[t.time_tolerance_ms.eq(20), 'occurrence_count'].eq(3).all()
    w = result['repeated_scale_ratios']
    assert w.loc[w.prior_count.eq(0), 'prior_mean_ratio'].isna().all()
    assert w.loc[w.prior_count.gt(0), 'relative_change_from_prior'].eq(0).all()
    assert not result['state_stratification'].empty


def test_recurrence_anchors_report_amount_profiles_and_state_changes_for_quantity_and_liquidity():
    rows = []
    for wave, elapsed in enumerate((0, 40, 100)):
        for stock in range(2):
            rows.append(dict(date='2026-04-01', code=f'{stock:06}', channel_no=1, seq=len(rows), order_id=len(rows),
                ts=pd.Timestamp('2026-04-01 09:30') + pd.Timedelta(elapsed, unit='ms'), qty=100, side='B',
                amount_limit=([1000., 2000., np.nan] if stock == 0 else [1000., 1000., 2000.])[wave],
                amount_mid=([1500., 1500., 3000.] if stock == 0 else [1500., 3000., 3000.])[wave],
                q_volume_1000ms=.1, spread_0ms=([1., 1., 10.] if stock == 0 else [1., 10., 10.])[wave],
                depth_0ms=1000., volume_1000ms=1000., rv_10s=np.nan, rv_60s=np.nan))
    result = analyze_day(pd.DataFrame(rows))
    recurrence = result['pair_recurrence']
    selected = recurrence.loc[recurrence.time_tolerance_ms.eq(20) & recurrence.scale_definition.isin(['qty', 'q_volume_1000ms'])]
    assert selected.occurrence_count.eq(3).all()
    assert selected.min_anchor_amount_limit_ratio.eq(1.).all()
    assert selected.max_anchor_amount_limit_ratio.eq(2.).all()
    assert selected.valid_anchor_amount_limit_count.eq(2).all()
    assert selected.min_anchor_amount_mid_ratio.eq(.5).all()
    assert selected.max_anchor_amount_mid_ratio.eq(1.).all()
    assert selected.valid_anchor_amount_mid_count.eq(3).all()
    changes = result['recurrence_state_changes']
    selected = changes.loc[changes.time_tolerance_ms.eq(20) & changes.scale_definition.isin(['qty', 'q_volume_1000ms'])
                           & changes.state.eq('spread_0ms')]
    assert selected.groupby(['scale_definition', 'scale_tolerance_bps']).changed_occurrence_count.sum().eq(2).all()
    assert selected.groupby(['scale_definition', 'scale_tolerance_bps']).comparable_occurrence_count.sum().eq(2).all()
