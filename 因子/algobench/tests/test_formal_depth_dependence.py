import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest
from algobench.formal_depth_dependence import depth_dependence, evaluate_depth_dependence
from algobench.formal_style_evaluation import STYLE_COLUMNS


def panel():
    rng = np.random.default_rng(84)
    frames = []
    for day in ['2024-01-02', '2024-01-03', '2024-01-04']:
        values = rng.normal(size=(60, 4))
        source = pd.DataFrame(dict(date=day, code=[f'{i:06d}' for i in range(60)],
            label=values[:, 0]+.5*values[:, 1]+values[:, 3]))
        for side in ['buy', 'sell']:
            for i, name in enumerate(['f84_algo_same_best_thickness',
                'f85_algo_opponent_best_thickness', 'f54_algo_union_strength']):
                source[name+f'__side_{side}__den_all_orders__win_0930_0935'] = values[:, i]
        for name in STYLE_COLUMNS:
            source[name] = rng.normal(size=60)
        frames.append(source)
    return pd.concat(frames, ignore_index=True)


def test_conditional_increment_matches_independent_projection_and_explicit_window():
    frame = panel()
    dates = ['2024-01-02', '2024-01-03']
    tables, spectrum = depth_dependence(frame, 'label', dates, nw_lag=1)
    row = tables['daily_conditional_increments'].query("side == 'buy' and statistic == 'pearson' and not style_neutral").iloc[0]
    source = frame.loc[frame.date.eq(dates[0])]
    names = [name+'__side_buy__den_all_orders__win_0930_0935' for name in
        ['f84_algo_same_best_thickness', 'f85_algo_opponent_best_thickness', 'f54_algo_union_strength']]
    x, y = source[names].to_numpy(), source.label.to_numpy()
    baseline = np.column_stack([np.ones(len(x)), x[:, 2]])
    full = np.column_stack([baseline, x[:, :2]])
    residual0, residual1 = y-baseline @ np.linalg.pinv(baseline) @ y, y-full @ np.linalg.pinv(full) @ y
    expected = (residual0 @ residual0 - residual1 @ residual1)/np.sum((y-y.mean())**2)
    assert row.joint_increment_r2 == pytest.approx(expected, abs=1e-12)
    control = np.column_stack([baseline, x[:, 1]])
    xf = x[:, 0]-control @ np.linalg.pinv(control) @ x[:, 0]
    yr = y-control @ np.linalg.pinv(control) @ y
    assert row.f84_partial_ic == pytest.approx(np.corrcoef(xf, yr)[0, 1], abs=1e-12)
    assert spectrum['buy']['pair']['complete_stock_days'] == 120
    changed = frame.copy()
    changed.loc[changed.date.eq('2024-01-04'), names+['label']] = np.nan
    again, second = depth_dependence(changed, 'label', dates, nw_lag=1)
    for key in tables:
        pd.testing.assert_frame_equal(tables[key], again[key], check_exact=True)
    assert spectrum == second


def test_explicit_window_publication_and_checksum_resume(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]/'scripts'))
    from evaluate_open5m_raw_bank import publish_outputs
    root, hot = tmp_path/'results', tmp_path/'hot'
    root.mkdir();hot.mkdir()
    (root/'evaluation_identity.json').write_text(json.dumps({'source':'accepted fixture'}))
    dates = tmp_path/'dates.txt';dates.write_text('2024-01-02\n2024-01-03\n')
    args = (panel(), 'label', dates, root, hot)
    receipt = evaluate_depth_dependence(*args, nw_lag=1, publish_outputs=publish_outputs)
    assert receipt['passed'] and len(receipt['files']) == 5
    assert evaluate_depth_dependence(*args, nw_lag=1, publish_outputs=publish_outputs) == receipt
    (root/'depth_dependence/spectrum.json').write_text('{}')
    with pytest.raises(ValueError, match='recovery identity or files'):
        evaluate_depth_dependence(*args, nw_lag=1, publish_outputs=publish_outputs)


def test_missing_and_unavailable_development_dates_fail_closed():
    for dates in [[], ['2024-01-02', '2024-01-02'], ['2023-12-29']]:
        with pytest.raises(ValueError, match='development dates'):
            depth_dependence(panel(), 'label', dates, nw_lag=1)
    frame = panel().iloc[:20]
    tables, _ = depth_dependence(frame, 'label', ['2024-01-02'], nw_lag=1)
    assert tables['daily_conditional_increments'].joint_increment_r2.isna().all()
