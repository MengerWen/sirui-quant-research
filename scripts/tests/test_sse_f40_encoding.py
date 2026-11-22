import pyarrow as pa
import pytest
from benchmark_sse_f40_encoding import encode


@pytest.mark.parametrize('edges,expected',[(1,{}),(801112065,dict(required_slots=49,capacity_slots=48,feasible=False))])
def test_admission_probe_uses_the_existing_memory_estimator(edges,expected,tmp_path):
    from algobench.formal_f40_execution import F40Execution,f40_execution
    from probe_sse_f40_admission import memory_request
    with f40_execution(F40Execution(matching_lock=str(tmp_path/'graph.lock'),matching_memory_bytes=48*1024**3)):
        assert memory_request(edges)==expected
    assert not list(tmp_path.iterdir())


def test_borrowed_csr_reserves_graph_component_indices_sort_and_node_scratch(tmp_path,monkeypatch):
    from contextlib import nullcontext
    from algobench import formal_calibration_assignment_native as assignment, formal_f40_execution as policy
    from algobench.formal_f40_streaming import _memory_slot
    requests = []
    def record(path, *, required, capacity):
        requests.append((required,capacity))
        return nullcontext()
    monkeypatch.setattr(policy, 'weighted_file_slots', record)
    with policy.f40_execution(policy.F40Execution(matching_lock=str(tmp_path/'graph.lock'),matching_memory_bytes=48*1024**3)):
        for active in (None, object()):
            monkeypatch.setattr(assignment, 'current_calibration_assignment', lambda: active)
            with _memory_slot(2_524_000_000,nodes=250_000,largest_row=100_000):
                pass
    assert requests == [(151,48),(48,48)]


@pytest.mark.parametrize('dictionary',[True,False,['kind']])
def test_f40_encoding_retains_large_ids_nulls_float_bits_and_source_metadata(dictionary):
    table=pa.table(dict(kind=['order','trade',None,'order'],order_id=[2**53+1,2**63-1,None,17],
        price=pa.array([0.,-0.,float('nan'),None],type=pa.float64()),
        time=pa.array([0,1,None,2],type=pa.timestamp('ns')))).replace_schema_metadata({b'f40_source':b'identity'})
    cost=encode(table,dictionary)
    assert cost['bytes']>0 and cost['write_cpu_seconds']>=0 and cost['read_cpu_seconds']>=0

@pytest.mark.parametrize('change',['float','null','schema','metadata','integer'])
def test_f40_scientific_bits_reject_changed_values_masks_or_metadata(change):
    from sse_f40_exactness import assert_table_bits
    left=pa.table(dict(price=[0.,1.],order_id=[2**53+1,None])).replace_schema_metadata({b'f40_source':b'source'})
    right=left
    if change=='float':right=right.set_column(0,'price',pa.array([-0.,1.]))
    elif change=='null':right=right.set_column(1,'order_id',pa.array([2**53+1,0]))
    elif change=='schema':right=right.set_column(0,'price',pa.array([0.,1.],type=pa.float32()))
    elif change=='metadata':right=right.replace_schema_metadata({b'f40_source':b'other'})
    else:right=right.set_column(1,'order_id',pa.array([2**53+2,None]))
    with pytest.raises(ValueError):assert_table_bits(left,right)


def test_stage_receipt_requires_its_own_complete_source_binding():
    import hashlib
    from calibrate_open5m_f40_stages import _canonical
    from sse_f40_exactness import validate_stage_binding
    source=dict(date='2025-02-10',universe_hash='universe',sources=[dict(code='600000',sha256='fact')],no_evidence_codes=[])
    identity=dict(schema_version='stage',stage='cost',facts_sha256=hashlib.sha256(_canonical(source)).hexdigest(),parameters={})
    receipt={**identity,'identity_sha256':hashlib.sha256(_canonical(identity)).hexdigest()}
    validate_stage_binding(receipt,source)
    with pytest.raises(ValueError):validate_stage_binding(receipt,{**source,'sources':[]})
    with pytest.raises(ValueError):validate_stage_binding({**receipt,'identity_sha256':'changed'},source)


@pytest.mark.parametrize('change',[None,'facts','parameters','count','stage'])
def test_single_day_profile_requires_verified_matching_stage(change):
    import hashlib
    from calibrate_open5m_f40_stages import _canonical
    from algobench.formal_f40_stages import STAGE_SCHEMA
    from profile_sse_f40_stocks import validate_signed_day_stage
    source=dict(date='2024-11-20',universe_hash='universe',
        sources=[dict(code='600000',sha256='fact')],no_evidence_codes=[])
    identity=dict(schema_version=STAGE_SCHEMA,stage='match_1',
        facts_sha256=hashlib.sha256(_canonical(source)).hexdigest(),parameters=dict(lambda40=1.))
    receipt=dict(identity,
        identity_sha256=hashlib.sha256(_canonical(identity)).hexdigest(),completed_stocks=1)
    if change=='facts':source['sources']=[]
    elif change=='parameters':receipt['parameters']=dict(lambda40=2.)
    elif change=='count':receipt['completed_stocks']=2
    elif change=='stage':receipt['stage']='cost'
    if change:
        with pytest.raises(ValueError):validate_signed_day_stage(receipt,source)
    else:validate_signed_day_stage(receipt,source)


def test_prepared_source_uses_explicit_single_day_parameters_without_full_period_complete(tmp_path):
    import hashlib
    from calibrate_open5m_f40_stages import _canonical
    from algobench.formal_f40_stages import PREPARED_SCHEMA
    from benchmark_sse_f40_encoding import prepared_source
    source=dict(date='2024-11-20',business_revision='source',universe_hash='universe',
        sources=[dict(code='600000')])
    parameters=dict(f40_episode_wall_seconds=2.,f40_episode_event_gap=3)
    identity=dict(schema=PREPARED_SCHEMA,facts=source['sources'],episode_wall_seconds=2.,
        episode_event_gap=3,universe_hash='universe',use_dictionary=False)
    key=hashlib.sha256(_canonical(identity)).hexdigest()
    expected=tmp_path/'f40/f40_episode_cache/date=2024-11-20'/key/'manifest.json'
    manifest=dict(identity_sha256=key,source_business_revision='source',universe_hash='universe',sources=source['sources'])
    class Publication:
        def read_json(self,path):
            assert path==expected
            return manifest
    path,actual=prepared_source(Publication(),tmp_path,'2024-11-20',source,
        parameters=parameters,execution=dict(prepared_use_dictionary=False))
    assert path==expected and actual==manifest


def test_fact_comparison_resolves_archives_from_their_durable_receipts(tmp_path,monkeypatch):
    from contextlib import contextmanager
    import pyarrow.parquet as pq
    import algobench.formal_f40_stages as f40
    from sse_f40_exactness import compare_fact_sources
    receipts=[];sources=[];folders={};seen=[]
    table=pa.table(dict(kind=['order','trade'],value=[-0.,1.])).replace_schema_metadata({b'f40_source':b'same'})
    for side,dictionary in [('left',True),('right',False)]:
        root=tmp_path/side;root.mkdir()
        path=root/'stock.parquet';pq.write_table(table,path,use_dictionary=dictionary)
        archive=root/'durable/archive.tar.zst';manifest=archive.parent/'f40_sources.json'
        control=root/'control/f40_sources.json'
        receipts.append(dict(artifacts=dict(f40_sources=dict(path=str(control),sha256='control'),
            f40_archive=dict(path=str(archive),sha256=side))))
        sources.append(dict(sources=[dict(file='stock.parquet',code='600000',bytes=path.stat().st_size,sha256=side)],archive=dict(sha256=side)))
        folders[manifest]=root
    @contextmanager
    def local(path,source):
        seen.append(path)
        yield folders[path]
    class Publication:
        def readback_sha256(self,path):
            return 'control' if 'control' in str(path) else ('left' if 'left' in str(path) else 'right')
        def read_json(self,path):return sources[0 if 'left' in str(path) else 1]
    monkeypatch.setattr(f40,'local_f40_sources',local)
    proof=compare_fact_sources(Publication(),receipts,sources,tmp_path)
    assert proof==dict(method='decoded_arrow_scientific_bits',stocks=1)
    assert set(seen)==set(folders)


@pytest.mark.parametrize('numpy_integer',[False,True])
def test_formal_admission_probe_retains_integer_type_before_allocation(monkeypatch,numpy_integer):
    import json
    import numpy as np
    import calibrate_open5m_f40_stages as stages
    from algobench.formal_f40_execution import F40Execution,f40_execution
    from probe_sse_f40_admission import formal_requests
    def worker(task):
        from algobench.formal_f40_execution import weighted_file_slots
        required=np.int64(2) if numpy_integer else 2
        with weighted_file_slots('not-opened',required=required,capacity=48):
            raise AssertionError('graph allocation must not start')
    monkeypatch.setattr(stages,'_collect_f40_stage_with_resources',worker)
    with f40_execution(F40Execution(matching_memory_bytes=48*1024**3)):
        rows=formal_requests(('path',{},{}))
    assert rows==[dict(required_slots=2,capacity_slots=48,
        required_type='int64' if numpy_integer else 'int',capacity_type='int',
        graph_memory_bytes=48*1024**3)]
    json.dumps(rows)


@pytest.mark.parametrize('change',[None,'identity','coverage','oversize'])
def test_exclusive_day_recovery_binds_probe_and_enforces_account_envelope(change):
    from recover_sse_f40_day import recovery_memory_plan
    inputs=dict(identity=dict(content_sha256='run'),parameter_receipt_sha256='parameters',
        prepared=dict(identity_sha256='prepared',sources=[dict(bytes=100*1024**2)]))
    proof=dict(date='2025-07-16',source_run_identity_sha256='run',
        parameter_receipt_sha256='parameters',source_manifest_identity='prepared',
        selection_offset=0,next_maximum_possible_edges=200000000,
        stocks=[dict(sides=[dict(edges=2523898249)])])
    if change=='identity':proof['source_run_identity_sha256']='other'
    if change=='coverage':proof['next_maximum_possible_edges']=3000000000
    if change in ('identity','coverage'):
        with pytest.raises(ValueError):recovery_memory_plan(proof,inputs,day='2025-07-16')
        return
    if change=='oversize':proof['stocks'][0]['sides'][0]['edges']=3000000000
    plan=recovery_memory_plan(proof,inputs,day='2025-07-16')
    assert plan['admitted']==(change is None)
    assert plan['workers']==1 and plan['matching_memory_bytes']==0
    if change is None:assert plan['graph_and_solver_array_bytes']==100955929960
