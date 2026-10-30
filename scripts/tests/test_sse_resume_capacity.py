from pathlib import Path
from types import SimpleNamespace
from copy import deepcopy
import hashlib
import json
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
    campaign.account_capacity_baseline = lambda account, root: (
        169_000_000_000, dict(path='baseline', sha256='a' * 64))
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


@pytest.mark.parametrize('observed', [169_000_000_000, 269_000_000_000, 300_000_000_000])
def test_full_run_envelope_includes_the_already_retained_output(tmp_path, monkeypatch, observed):
    import cleanup_s3_retired_trials as storage
    campaign, _ = campaign_with_retained_dates(tmp_path, monkeypatch, 601)
    for row in campaign.capacity_objects:
        row['key'] = row['key'].replace('/kernel/', '/structural/')
        row['bytes'] = 166_388_000 if row['key'].endswith('supports.arrow') else 1_000
    inventory = {row['key']: row for row in campaign.capacity_objects}
    account = dict(size=observed, details=dict(quota=dict(quota=644_245_094_400)))
    monkeypatch.setattr(storage, 'client', lambda name: SimpleNamespace(
        account=lambda: account, head=lambda key: inventory[key]))
    result = campaign.capacity(completed=5)
    retained = sum(row['bytes'] for row in campaign.capacity_objects)
    expected_used = max(observed, 169_000_000_000 + retained)
    assert result['conservative_account_bytes'] == expected_used
    assert result['conservative_peak_bytes'] == expected_used + 325_000_000_000 - retained + 72_000_000_000
    assert result['conservative_peak_bytes'] < result['hard_quota_bytes']


def test_account_peak_still_rejects_external_growth(tmp_path, monkeypatch):
    import cleanup_s3_retired_trials as storage
    campaign, _ = campaign_with_retained_dates(tmp_path, monkeypatch, 601)
    inventory = {row['key']: row for row in campaign.capacity_objects}
    monkeypatch.setattr(storage, 'client', lambda name: SimpleNamespace(
        account=lambda: dict(size=500_000_000_000, details=dict(quota=dict(quota=644_245_094_400))),
        head=lambda key: inventory[key]))
    with pytest.raises(ValueError, match='capacity admission'):
        campaign.capacity()


def baseline_campaign(tmp_path, documents):
    campaign=object.__new__(job.Calibration)
    campaign.a=SimpleNamespace(output=tmp_path/'output')
    campaign.identity=dict(content_sha256='a'*64)

    def digest(document):
        return hashlib.sha256(json.dumps(document,sort_keys=True).encode()).hexdigest()

    class Publication:
        def read_json(self,path,*,optional=False,with_sha256=False):
            document=deepcopy(documents.get(path.name))
            if document is None:
                assert optional
                return None
            return (document,digest(document)) if with_sha256 else document

    def publish(name,document):
        documents[name]=deepcopy(document)
        return dict(path=str(campaign.a.output/name),sha256=digest(document))

    campaign.pub=Publication()
    campaign.publish=publish
    return campaign


def test_account_baseline_carries_original_admission_across_resumes(tmp_path):
    documents={'admission.json':dict(account=dict(name='wenjie',size=169_000_000_000),
                                   hard_quota_bytes=644_245_094_400)}
    current=dict(size=250_000_000_000,details=dict(quota=dict(quota=644_245_094_400)))
    campaign=baseline_campaign(tmp_path,documents)
    baseline,reference=campaign.account_capacity_baseline(current,campaign.a.output)
    assert baseline==169_000_000_000
    changed_quota=dict(current,details=dict(quota=dict(quota=644_245_094_399)))
    with pytest.raises(ValueError,match='baseline identity'):
        campaign.account_capacity_baseline(changed_quota,campaign.a.output)
    documents['admission.json']['account']['size']=300_000_000_000
    resumed=baseline_campaign(tmp_path,documents)
    assert resumed.account_capacity_baseline(current,resumed.a.output)==(baseline,reference)


@pytest.mark.parametrize('change',[
    dict(account='wangly'),dict(output_root='foreign'),dict(retained_root='foreign'),
    dict(run_identity_sha256='b'*64),dict(quota_bytes=1),dict(baseline_bytes=-1),
])
def test_account_baseline_rejects_a_foreign_or_invalid_binding(tmp_path,change):
    documents={}
    current=dict(size=169_000_000_000,details=dict(quota=dict(quota=644_245_094_400)))
    campaign=baseline_campaign(tmp_path,documents)
    campaign.account_capacity_baseline(current,campaign.a.output)
    prior=documents['ACCOUNT_CAPACITY_BASELINE.json']
    documents['ACCOUNT_CAPACITY_BASELINE.json']=job.signed(
        {key:value for key,value in prior.items() if key!='content_sha256'} | change)
    resumed=baseline_campaign(tmp_path,documents)
    with pytest.raises(ValueError,match='baseline identity'):
        resumed.account_capacity_baseline(current,resumed.a.output)


def test_account_baseline_detects_content_changes_and_a_missing_certificate(tmp_path):
    documents={}
    current=dict(size=169_000_000_000,details=dict(quota=dict(quota=644_245_094_400)))
    campaign=baseline_campaign(tmp_path,documents)
    _,reference=campaign.account_capacity_baseline(current,campaign.a.output)
    documents['ACCOUNT_CAPACITY_BASELINE.json']['baseline_bytes']+=1
    resumed=baseline_campaign(tmp_path,documents)
    with pytest.raises(ValueError,match='changed'):
        resumed.account_capacity_baseline(current,resumed.a.output)
    documents.pop('ACCOUNT_CAPACITY_BASELINE.json')
    documents['admission.json']=dict(account_baseline_reference=reference)
    resumed=baseline_campaign(tmp_path,documents)
    with pytest.raises(ValueError,match='certificate is missing'):
        resumed.account_capacity_baseline(current,resumed.a.output)


@pytest.mark.parametrize('inflight_grows',[False,True])
def test_capacity_counts_rebuilt_unaccepted_files_then_protects_the_signed_date(tmp_path,monkeypatch,inflight_grows):
    import cleanup_s3_retired_trials as storage
    campaign,receipts=campaign_with_retained_dates(tmp_path,monkeypatch,5)
    root=campaign.a.output

    def row(path,size,etag='stable'):
        return dict(key=path.relative_to(job.MOUNT).as_posix(),bytes=size,etag=etag,
                    modified='stable',uid='1005',mode=str(0o100600))

    day,inflight=campaign.identity['dates'][5:7]
    archive=root/'daily_supports'/('date='+day)/'f40-facts.tar.zst'
    unfinished=root/'daily_supports'/('date='+inflight)/'f40-facts.tar.zst'
    campaign.capacity_objects += [row(archive,70),row(unfinished,70)]
    actual={item['key']:deepcopy(item) for item in campaign.capacity_objects}
    actual[row(archive,0)['key']]=row(archive,80,'rebuilt')
    if inflight_grows:
        actual[row(unfinished,0)['key']]=row(unfinished,90,'inflight')
    sources=root/'structural'/day/'f40_sources.json'
    marker=root/'structural'/day/'receipt.json.gz'
    for path,size in [(sources,5),(marker,1_000),
                      (root/'daily_supports'/('date='+day)/'f40_sources.json',5),
                      (root/'daily_supports'/('date='+day)/'receipt.json',1_000)]:
        actual[row(path,0)['key']]=row(path,size,'published')
    campaign.capacity_registered[str(marker)]=1_000
    receipts.append(job.signed(dict(phase='structural',date=day,artifacts=dict(
        f40_archive=dict(path=str(archive),bytes=80,sha256='a'*64),
        f40_sources=dict(path=str(sources),bytes=5,sha256='b'*64)))))
    monkeypatch.setattr(storage,'client',lambda name:SimpleNamespace(
        account=lambda:dict(size=169_000_000_000,details=dict(quota=dict(quota=644_245_094_400))),
        head=lambda key:actual[key]))

    result=campaign.capacity(completed=6,receipts=receipts)
    assert result['known_write_bytes']==sum(item['bytes'] for item in actual.values())
    actual[row(archive,0)['key']]['etag']='unexpected'
    with pytest.raises(ValueError,match='identity changed'):
        campaign.capacity(completed=6,receipts=receipts)


@pytest.mark.parametrize('change',[dict(uid='1007'),dict(mode='0')])
def test_capacity_checks_unaccepted_file_ownership_and_type(tmp_path,monkeypatch,change):
    import cleanup_s3_retired_trials as storage
    campaign,receipts=campaign_with_retained_dates(tmp_path,monkeypatch,5)
    day=campaign.identity['dates'][5]
    key=(campaign.a.output/'daily_supports'/('date='+day)/'f40-facts.tar.zst').relative_to(job.MOUNT).as_posix()
    prior=dict(key=key,bytes=70,etag='original',modified='stable',uid='1005',mode=str(0o100600))
    campaign.capacity_objects.append(prior)
    actual={item['key']:deepcopy(item) for item in campaign.capacity_objects}
    actual[key].update(change)
    monkeypatch.setattr(storage,'client',lambda name:SimpleNamespace(
        account=lambda:dict(size=169_000_000_000,details=dict(quota=dict(quota=644_245_094_400))),
        head=lambda path:actual[path]))
    with pytest.raises(ValueError,match='ownership, type or size'):
        campaign.capacity(receipts=receipts)
