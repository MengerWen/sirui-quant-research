import copy
import json
from pathlib import Path

import pytest

from algobench.formal_factor_execution_compatibility import certify_comparison, validate_compatibility
from algobench.formal_model328_manifest import content_hash


def samples():
    source=dict(date='2026-03-19',columns=['f1','f2'],business_correctness_passed=True,resource_passed=True,
        fresh_process=True,complete_business_timing=True,profile_instrumented=False,
        identity=dict(revision='old',scientific_identity={'runtime':'fixed'},resource_configs={'cores':16},
            business_code={'sha256':'old-code'}))
    target=copy.deepcopy(source)
    target['identity'].update(revision='new',business_code={'sha256':'new-code'})
    comparison=dict(status='accepted',date=source['date'],compared_columns=2,values_exact=True,
        nan_positions_exact=True,old_scientific_evidence_sha256='audit')
    return source,target,comparison


def certificate():
    source,target,comparison=samples()
    return certify_comparison(source,target,comparison,source_reference={'sha256':'source'},target_reference={'sha256':'target'})


def validate(document, **changes):
    source,target,_=samples()
    args=dict(source_revision='old',target_revision='new',target_business_code=target['identity']['business_code'],
        scientific_identity={'runtime':'fixed'},resources={'cores':16},source_sample_sha256='source',
        read_reference=lambda ref:source if ref['sha256']=='source' else target)
    args.update(changes)
    return validate_compatibility(document,**args)


def test_execution_revision_changes_require_bound_full_comparison():
    assert validate(certificate())['identity']['revision']=='new'
    for changes in (dict(target_revision='unverified'),dict(source_revision='other'),
        dict(target_business_code={'sha256':'changed'}),dict(scientific_identity={'runtime':'changed'}),
        dict(resources={'cores':8}),dict(source_sample_sha256='other')):
        with pytest.raises(ValueError):validate(certificate(),**changes)


def test_exact_comparison_binds_both_execution_resource_profiles_and_rejects_other_changes():
    root=Path(__file__).resolve().parents[3]
    source,target,comparison=samples()
    before=json.loads((root/'因子/algobench/configs/szse_model328_resources_speed_v6.json').read_text())
    after=json.loads((root/'因子/algobench/configs/szse_model328_resources_incremental_v1.json').read_text())
    source['identity']['resource_configs']=before
    target['identity']['resource_configs']=after
    refs={'source':source,'target':target}
    document=certify_comparison(source,target,comparison,
        source_reference={'sha256':'source'},target_reference={'sha256':'target'})
    assert document['resource_configs']==after and document['source_resource_configs']==before
    assert document['execution_resource_change']['changed_paths']
    assert validate_compatibility(document,source_revision='old',target_revision='new',
        target_business_code=target['identity']['business_code'],scientific_identity={'runtime':'fixed'},
        resources=after,source_sample_sha256='source',read_reference=lambda ref:refs[ref['sha256']]) is target
    for changes in ({'cpu_cores':32},{'memory_gib':128},{'stock_scoring_mode':'reference'},
            {'bounded_day_overlap':3},{'unregistered_science_option':True}):
        changed=copy.deepcopy(target);changed['identity']['resource_configs'].update(changes)
        with pytest.raises(ValueError):
            certify_comparison(source,changed,comparison,
                source_reference={'sha256':'source'},target_reference={'sha256':'target'})


@pytest.mark.parametrize('field', ['values_exact','nan_positions_exact'])
def test_rehashing_a_failed_comparison_does_not_make_it_accepted(field):
    document=certificate();document['comparison'][field]=False
    document['content_sha256']=content_hash({k:v for k,v in document.items() if k!='content_sha256'})
    with pytest.raises(ValueError):validate(document)


def test_changed_sample_cannot_reuse_accepted_comparison():
    source,target,_=samples();target['identity']['business_code']['sha256']='replaced'
    with pytest.raises(ValueError):
        validate(certificate(),read_reference=lambda ref:source if ref['sha256']=='source' else target)


def test_complete_comparison_rejects_signed_zero_and_preserves_nan_positions(tmp_path):
    import pandas as pd
    import numpy as np
    from algobench.formal_factor_performance_contract import compare_complete_days
    samples=[]
    for name,value in [('left',0.),('right',-0.)]:
        path=tmp_path/(name+'.parquet')
        pd.DataFrame({'date':['2026-07-01']*2,'code':['000001','000002'],'factor':[value,np.nan]}).to_parquet(path,index=False)
        samples.append(dict(date='2026-07-01',columns=['factor'],artifacts=[dict(role='panel',path=str(path))]))
    with pytest.raises(ValueError,match='floating bits'):
        compare_complete_days(*samples,old_evidence=lambda _:dict(exactness=True))
    frame=pd.read_parquet(samples[1]['artifacts'][0]['path']);frame.loc[0,'factor']=0.
    frame.to_parquet(samples[1]['artifacts'][0]['path'],index=False)
    assert compare_complete_days(*samples,old_evidence=lambda _:dict(exactness=True))['values_exact']
