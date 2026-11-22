from pathlib import Path
import sys
from types import SimpleNamespace
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import factor_computation_sse_phases as phases


def frame():
    return pd.DataFrame(dict(nescsecurityid=['600000.SH']*3,
        mdtime=['93000000', '93003000', '93003000'], tradingphasecode=['3', '2', '2']))


def test_q1_comparison_preserves_multiplicity_and_normalizes_source_types():
    current = frame()
    reference = pd.concat([current.iloc[[0]].assign(mdtime='92500000'), current], ignore_index=True)
    reference = reference.rename(columns={'nescsecurityid':'code'})
    reference['code'] = reference.code.str[:6]
    reference['mdtime'] = reference.mdtime.astype('int64')
    reference['tradingphasecode'] = reference.tradingphasecode.astype('float64')
    result = phases.compare_q1(current.iloc[::-1], reference)
    assert result['rows'] == 3 and result['codes'] == 1
    with pytest.raises(ValueError, match='differs'):
        phases.compare_q1(current.drop_duplicates(), reference)
    with pytest.raises(ValueError, match='differs'):
        phases.compare_q1(current.assign(tradingphasecode='3'), reference)


@pytest.mark.parametrize('column,value', [('mdtime',None),('tradingphasecode',None),
    ('tradingphasecode','unknown'),('tradingphasecode',3.5),('nescsecurityid','000001.SZ')])
def test_unknown_phase_fields_are_not_defaulted(column, value):
    source = frame()
    source[column] = source[column].astype(object)
    source.loc[0,column] = value
    with pytest.raises((ValueError, TypeError)):
        phases.canonical_phase(source)


def test_conflicting_keys_fail_but_identical_rows_remain():
    source = frame(); source.loc[2,'tradingphasecode'] = '3'
    with pytest.raises(ValueError, match='conflicting'):
        phases.canonical_phase(source)
    assert len(phases.canonical_phase(frame())) == 3


def test_phase_coverage_records_missing_securities_without_default_values():
    canonical = phases.canonical_phase(frame())
    record = phases.projection_summary(canonical, ['600000','600001'])
    assert record['missing_codes'] == ['600001'] and record['excluded_codes'] == ['600000']
    with pytest.raises(ValueError, match='complete date'):
        phases.projection_summary(canonical.iloc[:0], ['600000'])
    with pytest.raises(ValueError, match='unrequested'):
        phases.projection_summary(canonical, ['600001'])


def test_capacity_uses_retained_plus_weighted_remaining_dates():
    result = phases.checked_forecast([{'bytes':1000}]*5)
    assert result['forecast_bytes'] == 5000 + 1000*596*1.25
    assert result['admitted']
    assert not phases.checked_forecast([{'bytes':2_000_000}]*5)['admitted']


def test_read_day_rechecks_accepted_bytes_and_stock_coverage(tmp_path, monkeypatch):
    import shutil
    canonical = phases.canonical_phase(frame())
    source = tmp_path/'source.parquet'; canonical.to_parquet(source,index=False)
    entry = dict(schema_version=phases.SCHEMA, date='2024-01-02',
        path=str(phases.OUTPUT/'2024-01-02/phases.parquet'), sha256=phases.sha(source),
        **phases.projection_summary(canonical,['600000','600001']))
    def stage(path, target, *, expected_sha256, maximum_bytes):
        assert expected_sha256 == phases.sha(source) and source.stat().st_size <= maximum_bytes
        shutil.copyfile(source,target)
    publication = SimpleNamespace(stage_verified=stage)
    prior = tmp_path/('read-'+entry['date']+'.parquet')
    prior.write_bytes(b'earlier interrupted attempt')
    assert phases.read_day(publication,entry,scratch=tmp_path).equals(canonical)
    with pytest.raises(ValueError, match='coverage'):
        phases.read_day(publication,dict(entry,missing_codes=[]),scratch=tmp_path)
    assert prior.read_bytes()==b'earlier interrupted attempt'
    assert not list(tmp_path.glob('phase-read-*'))


def test_interrupted_publish_never_overwrites_a_different_object(tmp_path):
    source = tmp_path/'phase';source.write_bytes(b'phase')
    calls=[]
    publication=SimpleNamespace(upload=lambda *args:calls.append(args), readback_sha256=lambda _:phases.sha(source))
    objects=SimpleNamespace(head=lambda _:dict(bytes=5))
    target=phases.OUTPUT/'2024-01-02/phases.parquet'
    phases.publish_day(publication,objects,source,target,phases.sha(source))
    assert not calls
    objects.head=lambda _:dict(bytes=6)
    with pytest.raises(ValueError,match='different size'):
        phases.publish_day(publication,objects,source,target,phases.sha(source))
    assert not calls
