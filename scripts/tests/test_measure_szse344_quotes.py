from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import measure_szse344_quotes as trial


@pytest.mark.parametrize('days', [[], ['2024-01-02']*3,
    ['2024-01-02','2025-07-01','2025-07-02'],
    ['2024-01-02','2025-07-01','2026-06-30','2026-07-01']])
def test_only_three_unique_dates_with_one_per_year_are_authorized(days):
    with pytest.raises(trial.ContractError, match='V2只能'):
        trial.validate_days(days)


def test_snapshot_audit_uses_ns_grid_and_retains_exact_price_band_values():
    day = '2025-07-01'
    frame = pd.DataFrame(dict(code=['000001']*5,
        source_event_time=pd.to_datetime([day+' '+c for c in ['09:34:57','09:35:00','09:35:03','09:35:04','09:36:00']]),
        bid_price_1=[1.,9.99,19.98,30.02,1.], ask_price_1=[3.,10.01,20.02,30.,3.],
        bid_qty_1=100., ask_qty_1=100.))
    audit = trial.QuoteAudit(day); audit.consume(frame)
    row = audit.result()
    assert row['window_snapshot_rows'] == 3
    assert row['off_grid_quotes'] == row['crossed_quotes'] == 1
    assert sum(b['spread_yuan']['n'] for b in row['spread_by_price']) == 3
    assert len(row['examples']) == 1
    assert set(row['examples'][0]) == {'code','anomaly'}


def test_capacity_reuses_existing_floor_envelopes_and_current_account_growth():
    proof = dict(account=dict(name='wangly', details=dict(quota=dict(quota=1000))),
        receiving_existing_floor=100, imported_bytes=20, own_kept_bytes=30,
        own_envelope_bytes=40, other_pending_bytes=50, failure_reserve_bytes=60)
    account = dict(name='wangly', size=200, details=dict(quota=dict(quota=1000)))
    row = trial.capacity_projection(account, proof)
    assert row['projected_bytes'] == 350 + trial.PERSISTENT_LIMIT
    assert not row['admitted']
    account['size'] = 80
    assert trial.capacity_projection(account, proof)['projected_bytes'] == 300 + trial.PERSISTENT_LIMIT
    account['details']['quota']['quota'] = 2000
    with pytest.raises(trial.ContractError, match='配额已变化'):
        trial.capacity_projection(account, proof)


def test_empty_distribution_is_explicit_and_quantiles_exclude_nonfinite():
    assert trial.distribution([np.nan, np.inf]) == dict(n=0)
    assert trial.distribution([1.,3.,np.nan])['mean'] == 2.


def test_v2b_requires_each_date_wall_and_verified_0925_exhaustion():
    dates=['2024-10-08','2025-07-01','2026-06-30']
    baseline=dict(dates=dates,complete=True,days=[dict(date=d,snapshot_wall_seconds=20.) for d in dates])
    rows=[dict(date=d,snapshot_wall_seconds=30.,missing_start_cases=[dict(start_search_complete=True,queried_to_0925=True)]) for d in dates]
    assert trial.v2b_gate(rows,baseline)['passed']
    rows[-1]['snapshot_wall_seconds']=30.001
    assert not trial.v2b_gate(rows,baseline)['passed']
    rows[-1]['snapshot_wall_seconds']=29.
    rows[0]['missing_start_cases'][0]['queried_to_0925']=False
    assert not trial.v2b_gate(rows,baseline)['passed']


def test_v2b_rejects_other_dates_before_any_server_access():
    with pytest.raises(trial.ContractError,match='原V2'):
        trial.run(['2024-01-02','2025-07-01','2026-06-30'])
