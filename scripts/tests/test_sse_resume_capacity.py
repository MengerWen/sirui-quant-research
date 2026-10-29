from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))

import run_sse_public340_calibration as job


def campaign_with_retained_dates(tmp_path, monkeypatch, retained_dates, unsigned_dates=0):
    import cleanup_s3_retired_trials as storage
    import release_factor_computation_h0 as release
    import _open5m_t1_storage as local_storage

    output = job.MOUNT / 'outputs/sirui/sse-public340-calibration-resume-test'
    prefix = output.relative_to(job.MOUNT).as_posix() + '/'
    dates = [f'day-{i:03}' for i in range(601)]
    inventory = []
    for i, day in enumerate(dates[:retained_dates + unsigned_dates]):
        names = [('supports.arrow', 5_000_000 if i < retained_dates else 1_000_000)]
        if i < retained_dates:
            names.append(('receipt.json.gz', 1_000))
        for name, size in names:
            inventory.append(dict(key=prefix + f'kernel/{day}/{name}', bytes=size,
                                  etag='stable', modified='stable', uid='1005', mode=str(0o100600)))
    by_key = {row['key']: row for row in inventory}

    class Objects:
        def account(self):
            return dict(size=169_000_000_000, details=dict(quota=dict(quota=644_245_094_400)))

        def head(self, key):
            return by_key[key]

    monkeypatch.setattr(storage, 'client', lambda account: Objects())
    monkeypatch.setattr(release, 'quota', lambda: dict(available_bytes=4 * 1024**3))
    monkeypatch.setattr(local_storage, 'local_bytes', lambda path: 0)
    campaign = object.__new__(job.Calibration)
    campaign.a = SimpleNamespace(output=output, control=tmp_path / 'control', hot=tmp_path / 'hot',
                                 timing_only=False)
    campaign.identity = dict(dates=dates, daily_control_codec='gzip-v1')
    campaign.capacity_objects = inventory
    campaign.capacity_registered = {}
    campaign.f40_inventory_pending = False
    campaign.h1_retained_bytes = 80_000_000
    receipts = [dict(phase='kernel', date=day, artifacts={}) for day in dates[:5]]
    return campaign, receipts


@pytest.mark.parametrize('retained_dates', [5, 42, 601])
def test_resume_forecast_uses_all_retained_receipt_dates(tmp_path, monkeypatch, retained_dates):
    campaign, receipts = campaign_with_retained_dates(tmp_path, monkeypatch, retained_dates)
    result = campaign.capacity(completed=5, receipts=receipts)
    expected = job.storage_forecast(retained_dates * 5_001_000, retained_dates, 601, 80_000_000)
    assert result['kernel']['forecast_bytes'] == expected
    assert result['kernel']['forecast_bytes'] < result['kernel']['envelope_bytes']
    assert result['kernel']['forecast_coverage_dates'] == retained_dates


def test_unsigned_retained_files_cannot_inflate_forecast_coverage(tmp_path, monkeypatch):
    campaign, receipts = campaign_with_retained_dates(tmp_path, monkeypatch, 5, unsigned_dates=596)
    with pytest.raises(ValueError, match='five-date forecast exceeds envelope'):
        campaign.capacity(completed=5, receipts=receipts)
