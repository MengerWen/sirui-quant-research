from copy import deepcopy
from types import SimpleNamespace

import pytest

from algobench.formal_model328_manifest import content_hash
from algobench.formal_factor_continuation import validate_corrected344_continuation,attempt_execution


def code(rows):
    return dict(files=rows,sha256=content_hash(rows))


@pytest.fixture
def bound():
    original=dict(schema_version='corrected-344-production-run-v1',canonical_dates=['2026-03-19'],priority_dates=[],
        scientific_identity={'parameters':'frozen'},model_columns=[f'f{i}' for i in range(344)],
        stock_keys_sha256={'2026-03-19':'stocks'},performance_policy='record_only',revision='original',
        resource_configs={'cpu':16},input_preflight_content_sha256='old',
        business_code=code([dict(path='score.py',sha256='a'*64),
            dict(path='scripts/run_corrected344_factor_production.py',sha256='b'*64)]),
        selected_trial={'path':'accepted','sha256':'c'*64})
    execution=deepcopy(original);execution.update(revision='execution',input_preflight_content_sha256='new',
        business_code=code([dict(path='score.py',sha256='a'*64),
            dict(path='scripts/run_corrected344_factor_production.py',sha256='d'*64)]))
    sample=dict(schema_version='szse-model328-complete-process-sample-v1',date='2026-03-19',business_wall_seconds=388.,
        source='model328',role='optimized',fresh_process=True,complete_business_timing=True,
        business_correctness_passed=True,resource_passed=True,profile_instrumented=False,
        columns=original['model_columns'],identity=deepcopy(original))
    return original,execution,sample


def test_execution_only_continuation_retains_the_complete_original_identity(bound):
    original,execution,sample=bound;before=deepcopy(original)
    assert validate_corrected344_continuation(original,execution,read_receipt=lambda _:sample)==execution
    assert original==before
    document=dict(schema_version='corrected-344-production-continuation-v1',attempt='resume',
        receipt_identity_sha256=content_hash(original),execution_identity=execution)
    store=SimpleNamespace(identity=original,read_json=lambda *a,**k:document)
    assert attempt_execution(store,'resume',read_receipt=lambda _:sample)==execution


@pytest.mark.parametrize('fault',['science','stock_keys','resources','scoring_file','missing_file','code_hash','sample_resource','sample_scope','backend'])
def test_changed_science_or_unqualified_evidence_cannot_reuse_receipts(bound,fault):
    original,execution,sample=bound
    if fault=='science':execution['scientific_identity']={}
    elif fault=='stock_keys':execution['stock_keys_sha256']={}
    elif fault=='resources':execution['resource_configs']={'cpu':8}
    elif fault=='scoring_file':
        execution['business_code']['files'][0]['sha256']='e'*64
        execution['business_code']['sha256']=content_hash(execution['business_code']['files'])
    elif fault=='missing_file':
        execution['business_code']['files'].pop(0)
        execution['business_code']['sha256']=content_hash(execution['business_code']['files'])
    elif fault=='code_hash':execution['business_code']['sha256']='wrong'
    elif fault=='backend':execution['business_code']['native_pair_engine']={'enabled':True}
    elif fault=='sample_resource':sample['resource_passed']=False
    else:sample['columns']=sample['columns'][:-1]
    with pytest.raises(ValueError):validate_corrected344_continuation(original,execution,read_receipt=lambda _:sample)
