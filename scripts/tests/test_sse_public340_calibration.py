from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'scripts'))
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
import run_sse_public340_calibration as job
from algobench.formal_calibration_quantiles import reduce_stock_day


@pytest.mark.parametrize('native', [False, True])
@pytest.mark.parametrize('parser_threads',[1,4])
def test_anchor_uses_formal_native_budget_and_preserves_reference_configuration(tmp_path, monkeypatch, native,parser_threads):
    import benchmark_sse_h2_h3_speed as benchmark
    for name in ('OUTPUT', 'CONTROL', 'HOT'):
        monkeypatch.setattr(benchmark, name, tmp_path/name)
    args=SimpleNamespace(expected_revision='revision',pair_native_build=Path('BUILD.json') if native else None,
        pair_native_threads=4,parser_threads=parser_threads)
    settings=benchmark.anchor_configuration(args,'anchor','2026-06-30',tmp_path/'engineering','a'*64)
    assert settings.timing_only and settings.dates==['2026-06-30']
    assert settings.engineering_kernel_sha256=='a'*64
    assert settings.overlap_days==3 and settings.batch_input_identities and settings.sql_limit==3
    assert settings.parser_threads==parser_threads
    assert settings.resource_ledger.workers==16 and settings.resource_ledger.memory_bytes==64*1024**3
    assert settings.resource_ledger.snapshot()['active_slots']==0
    if native:
        assert settings.pair_native_build==Path('BUILD.json') and settings.pair_native_threads==4
    else:
        assert settings.pair_native_build is None


def test_native_three_day_schedule_keeps_explicit_shared_configuration():
    base=['--output','output','--control','control','--hot','hot','--expected-revision','revision',
        '--pair-native-build','BUILD.json']
    args=job.parse_args([*base,'--overlap-days','3'])
    assert args.overlap_days==3 and args.pair_native_threads==4
    with pytest.raises(SystemExit):
        job.parse_args([*base,'--overlap-days','1'])
    with pytest.raises(SystemExit):
        job.parse_args([*base,'--overlap-days','3','--f40-borrow-sides'])


def test_bounded_two_pass_kernel_override_requires_both_source_fields():
    base=['--output','output','--control','control','--hot','hot','--expected-revision','revision',
          '--dates','2024-10-29','--timing-only']
    assert job.parse_args(base).engineering_kernel is None
    for partial in (['--engineering-kernel','pilot.json'], ['--engineering-kernel-sha256','a'*64]):
        with pytest.raises(SystemExit):
            job.parse_args(base + partial)
    assert job.parse_args(base + ['--engineering-kernel','pilot.json','--engineering-kernel-sha256','a'*64]).engineering_kernel == Path('pilot.json')


@pytest.mark.parametrize('name', ['sse-cpp-calibration-20261122', 'sse-cpp-calibration-20261124'])
def test_bounded_capacity_accounts_for_all_runs_in_the_registered_campaign(name):
    roots=(job.MOUNT/'outputs/sirui'/name, Path('/home/wenjie/.local/state/sirui')/name,
           Path('/tmp')/('wenjie-'+name))
    args=SimpleNamespace(timing_only=True,output=roots[0]/'may',control=roots[1]/'may',hot=roots[2]/'may')
    assert job.capacity_roots(args)==roots
    args.control=roots[1].with_name('sse-h2-h3-speed-20261027')/'may'
    with pytest.raises(ValueError,match='one registered namespace'):
        job.capacity_roots(args)


def test_fixed_interval_uses_each_formal_stage_input(tmp_path, monkeypatch):
    import hashlib
    import json
    from contextlib import nullcontext
    from dataclasses import asdict
    import calibrate_open5m_f40_stages as stages
    from algobench.formal_calibration_quantiles import WeightedSupportRun

    dates = ['2024-10-29', '2024-10-30']
    archive = ROOT/'reports/2026-10/2026-10-29-sse-17e9a303-formal-calibration-evidence/runtime_parameters.json'
    original = json.loads(archive.read_bytes())['structural_calibration']['f40_stages']
    expected = {row['stage']: (row['input_parameters'], row['theta40_L_input']) for row in original['stages']}
    source_path = tmp_path/'source.json'
    source_path.write_text('{}')
    seen = {}
    def collect(*, day, stage, parameters, theta_length, **kwargs):
        seen[day, stage] = asdict(parameters), theta_length
        names = next(row['quantiles'] for row in original['stages'] if row['stage'] == stage)
        support = WeightedSupportRun(np.array([2.]), np.array([1.]), 1)
        return {name: support for name in names}, {'date': day, 'stage': stage}

    monkeypatch.setattr(stages, '_load_sources',
        lambda *args: {day: (source_path, {'business_revision': 'source'}) for day in dates})
    monkeypatch.setattr(stages, '_matching_pool', lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr(stages, '_day_stage', collect)
    result = stages.calibrate_f40_stages(output_root=tmp_path, dates=dates, revision='test',
        dates_sha256='dates', workers=1, fixed_stages=original, input_cache_bytes=0)
    assert seen == {(day, name): inputs for day in dates for name, inputs in expected.items()}
    assert result['fixed_stage_inputs_sha256'] == original['content_sha256']
    assert {row['stage']: (row['input_parameters'], row['theta40_L_input']) for row in result['stages']} == expected
    assert all(set(row['daily_receipt_hashes'])==set(dates) for row in result['stages'])
    with pytest.raises(ValueError,match='consecutive'):
        stages.fixed_interval_stage_inputs(original, ['2024-10-29', '2024-10-31'])
    edited = dict(original, dates=dates)
    with pytest.raises(ValueError):
        stages.fixed_interval_stage_inputs(edited, dates)
    edited['stages'] = list(reversed(original['stages']))
    edited['content_sha256'] = hashlib.sha256(stages._canonical({k:v for k,v in edited.items() if k != 'content_sha256'})).hexdigest()
    with pytest.raises(ValueError):
        stages.fixed_interval_stage_inputs(edited, dates)


def test_fixed_stage_benchmark_accepts_an_interval_with_a_full_source():
    base = ['--output','output','--hot','hot','--control','control','--expected-revision','revision',
            '--fixed-stage-inputs']
    source = ['--engineering-kernel','runtime.json','--engineering-kernel-sha256','a'*64]
    bounded = base + source + ['--timing-only','--dates','2024-10-29']
    assert job.parse_args(bounded).fixed_stage_inputs
    interval = bounded + ['2024-10-30', '2024-10-31']
    assert job.parse_args(interval).fixed_stage_inputs
    with pytest.raises(SystemExit):
        job.parse_args(interval + ['--reuse-fixed-day-inputs'])
    assert job.parse_args(interval + ['--share-fixed-stock-preparation','--overlap-days','2']).share_fixed_stock_preparation
    assert job.parse_args(bounded + ['--reuse-fixed-day-inputs']).reuse_fixed_day_inputs
    assert job.parse_args(bounded + ['--share-fixed-stock-preparation']).share_fixed_stock_preparation
    native = ['--pair-native-build','BUILD.json','--frozen-structural-pair-math']
    assert job.parse_args(bounded + ['--reuse-fixed-day-inputs', *native]).frozen_structural_pair_math
    assert job.parse_args(bounded + ['--share-fixed-stock-preparation', *native]).frozen_structural_pair_math
    shared = job.parse_args(bounded + ['--share-fixed-stock-preparation',
        '--structural-pruned-min-rows','500000', *native])
    assert shared.share_fixed_stock_preparation and shared.structural_pruned_min_rows == 500_000
    args = job.parse_args(bounded + ['--reuse-fixed-day-inputs','--f40-borrow-sides', *native])
    campaign = object.__new__(job.Calibration)
    campaign.a = args
    assert args.f40_borrow_sides and campaign.native_options(f40=True) is None
    with pytest.raises(SystemExit):
        job.parse_args(bounded + native)
    with pytest.raises(SystemExit):
        job.parse_args(bounded + ['--reuse-fixed-day-inputs','--overlap-days','2'])
    for incompatible in (['--reuse-fixed-day-inputs'], ['--profile-daily-only']):
        with pytest.raises(SystemExit):
            job.parse_args(bounded + ['--share-fixed-stock-preparation', *incompatible])
    for incomplete in (['--timing-only','--dates','2024-10-29'], source + ['--dates','2024-10-29']):
        with pytest.raises(SystemExit):
            job.parse_args(base + incomplete)


def test_fixed_stock_days_publish_both_receipts_and_resume_each_phase(monkeypatch):
    campaign = object.__new__(job.Calibration)
    campaign.a = SimpleNamespace(overlap_days=1)
    campaign.fixed_day_input = None
    campaign.fixed_stock_inputs = {'theta': 2.}
    campaign.fixed_stock_results = None
    campaign.precollected_structural = {}
    dates = ['2024-10-29','2024-10-30','2024-10-31']
    members = {day: ['600000'] for day in dates}
    stored = {('kernel',dates[1]): {'date':dates[1],'phase':'kernel'},
              ('structural',dates[2]): {'date':dates[2],'phase':'structural'}}
    calls = []

    def collect(phase,day,codes,catalog,scales):
        paired = campaign.fixed_stock_scales is not None
        calls.append((phase,day,paired))
        receipt = dict(phase=phase,date=day,input_content_sha256=day,
            timing={'compute':{'reused_from_phase':'kernel'} if paired and phase=='structural' else {}})
        if not getattr(campaign.a,'defer_acceptance',False):
            stored[phase,day] = receipt
        return receipt

    def publish(path, receipt):
        phase, day, _ = path.parts
        assert (phase,day) not in stored
        stored[phase,day] = receipt

    campaign.fixed_stock_scales = None
    monkeypatch.setattr(job, 'STATE', {})
    monkeypatch.setattr(campaign,'accepted',lambda phase,day:stored.get((phase,day)))
    monkeypatch.setattr(campaign,'collect_day',collect)
    monkeypatch.setattr(campaign,'publish',publish)
    kernels = list(campaign.iter_days('kernel',dates,members,{},None))
    structural = list(campaign.iter_days('structural',dates,members,{},campaign.fixed_stock_inputs))
    assert calls == [('kernel',dates[0],True),('structural',dates[0],True),
                     ('kernel',dates[2],False),('structural',dates[1],False)]
    assert [row['date'] for row in kernels] == [row['date'] for row in structural] == dates
    assert len(stored) == 6
    assert campaign.fixed_stock_results is None and campaign.fixed_stock_scales is None


@pytest.mark.parametrize('frozen_math', [False, True])
def test_fixed_day_input_reuse_only_borrows_the_current_kernel_inputs(tmp_path, monkeypatch, frozen_math):
    campaign = object.__new__(job.Calibration)
    campaign.a = SimpleNamespace(hot=tmp_path, reuse_fixed_day_inputs=True,
        frozen_structural_pair_math=frozen_math, pair_native_build=tmp_path / 'BUILD.json' if frozen_math else None,
        pair_native_threads=4)
    campaign.fixed_day_input = (dict(tables=[{'retained_rows': 2}], cpu_seconds=1.0),
                                dict(wall_seconds=1.0))
    raw = object()
    clocks = object()
    day = '2024-10-29'
    monkeypatch.setattr(job, 'STATE', dict(day=day, phase='kernel', phases={'600839': None},
                                         raw=raw, clocks=clocks))
    monkeypatch.setattr(job.adapter, 'scope_sample', lambda: {'wall': 1.0})
    monkeypatch.setattr(job, 'load_memory_day', lambda *a, **k: pytest.fail('fixed day fetched again'))
    with pytest.raises(ValueError, match='stock pool'):
        campaign.prepare_day('structural', day, ['600171'], None, {})
    timing, clock, _ = campaign.prepare_day('structural', day, ['600839'], None, {'scale': 1.0})
    assert timing['reused_from_phase'] == clock['reused_from_phase'] == 'kernel'
    assert timing['tables'] == [{'retained_rows': 2}]
    assert timing['cpu_seconds'] == clock['wall_seconds'] == 0.0
    assert campaign.fixed_day_input is None
    assert job.STATE['raw'] is raw and job.STATE['clocks'] is clocks
    assert job.STATE['hot'] == tmp_path / 'structural' / day
    assert job.STATE['scales'] == {'scale': 1.0}
    assert job.STATE['frozen_structural_pair_math'] is frozen_math
    assert job.STATE['pair_native_options'] == campaign.native_options()


def test_six_f40_dates_use_the_existing_shared_cpu_budget():
    from calibrate_open5m_f40_stages import stage_workers
    args=job.parse_args(['--output','output','--control','control','--hot','hot',
        '--expected-revision','revision','--f40-day-concurrency','6','--f40-anchor-concurrency','6'])
    assert args.f40_day_concurrency==args.f40_anchor_concurrency==6
    assert stage_workers('anchor',16,6)==10
    assert stage_workers('match_1',16,6)==16


def test_fixed_day_can_use_selective_native_kernel_and_frozen_structural_scoring(tmp_path):
    source = job.REPO/'因子/algobench/configs/sse_pair_dispatch_v1.json'
    policy = tmp_path/'policy.json'
    policy.write_bytes(source.read_bytes())
    argv = ['--output','output','--control','control','--hot','hot','--expected-revision','revision',
            '--timing-only','--dates','2024-10-29','--engineering-kernel','upstream.json',
            '--engineering-kernel-sha256','a'*64,'--fixed-stage-inputs','--reuse-fixed-day-inputs',
            '--pair-native-build','structural.json','--frozen-structural-pair-math',
            '--pair-dispatch-policy',str(policy),'--pair-dispatch-build','kernel.json']
    args = job.parse_args(argv)
    assert args.pair_dispatch_build == Path('kernel.json')
    assert args.pair_native_build == Path('structural.json')

    config = job.json.loads(policy.read_bytes())
    config['minimum_workload']['structural'] = 10
    policy.write_text(job.json.dumps(config), encoding='utf-8')
    with pytest.raises(SystemExit):
        job.parse_args(argv)


def test_native_calibration_binds_library_and_bounded_stock_execution(monkeypatch):
    import algobench.formal_pair_native as native
    campaign=object.__new__(job.Calibration)
    campaign.a=SimpleNamespace(pair_native_build=Path('/tmp/sse-native/BUILD.json'),pair_native_threads=4)
    monkeypatch.setattr(native,'current_native_library',lambda:SimpleNamespace(identity={'library_sha256':'a'*64}))
    identity=campaign.native_identity()
    assert identity['library']['library_sha256']=='a'*64
    assert identity['stock_execution']['threads']==4
    assert identity['f40_execution']['threads']==1
    assert identity['f40_execution']['maximum_workspace_bytes']==1024*1024**2
    assert identity['stock_execution']['maximum_state_bytes']==2*1024**3
    assert identity['parent_stock_reservation_bytes']==4*1024**3
    assert not native.current_pair_native_execution().enabled


def test_stock_worker_receives_native_configuration_and_existing_ledger(monkeypatch):
    import algobench.formal_pair_native as native
    ledger=object()
    options=dict(enabled=True,fused_stock=True,build_manifest='/tmp/sse-native/BUILD.json',threads=4)
    monkeypatch.setattr(job,'STATE',dict(pair_native_options=options,resource_ledger=ledger))
    observed=[]
    def collect(kind,function,code):
        settings=native.current_pair_native_execution()
        observed.append((settings.enabled,settings.fused_stock,settings.ledger,settings.threads))
        return dict(code=code,status='passed')
    monkeypatch.setattr(job,'profile_worker_call',collect)
    assert job.measured_stock_worker('600584')['status']=='passed'
    assert observed==[(True,True,ledger,4)]
    assert not native.current_pair_native_execution().enabled


@pytest.mark.parametrize('rows, prune', [(999_999, False), (1_000_000, True)])
def test_heavy_stock_structure_uses_the_pruned_window_backend(monkeypatch, tmp_path, rows, prune):
    from algobench.formal_pair_native import current_pair_native_execution

    class ObservedBackend(Exception):
        pass

    def capture(*args, **kwargs):
        assert current_pair_native_execution().enabled is not prune
        raise ObservedBackend

    monkeypatch.setattr(job, 'STATE', {'structural_pruned_min_rows': 1_000_000})
    monkeypatch.setattr(job, 'collect_structural', capture)
    options = dict(enabled=True, fused_stock=True, build_manifest=str(tmp_path/'BUILD.json'))
    with job.stock_pair_math(options, frozen=True), pytest.raises(ObservedBackend):
        job.collect_stock_support({'rows': {'order': rows}}, object(), SimpleNamespace(code='600930'),
                                  'structural', hot=tmp_path, scales={})


def test_worker_function_profile_accumulates_calls_without_changing_results(tmp_path,monkeypatch):
    import pstats
    def counted(value):
        return value+1
    monkeypatch.setattr(job,'STATE',{'function_profile_root':tmp_path})
    monkeypatch.setattr(job,'WORKER_PROFILES',{})
    assert job.profile_worker_call('stock',counted,2)==3
    assert job.profile_worker_call('stock',counted,4)==5
    stats=pstats.Stats(str(next(tmp_path.glob('stock-*.pstats'))))
    assert sum(value[1] for key,value in stats.stats.items() if key[2]=='counted')==2


def test_daily_codec_preserves_receipt_bytes_and_keeps_phase_projection_fixed(tmp_path):
    import gzip,json
    campaign=object.__new__(job.Calibration)
    campaign.a=SimpleNamespace(control=tmp_path/'control',output=tmp_path/'output')
    campaign.receipt_bytes={}
    observed={}
    def publish(local,target):
        observed['raw']=local.read_bytes()
        return dict(path=str(target),bytes=len(observed['raw']),sha256=job.sha(local))
    campaign.publish_file=publish
    record=job.signed(dict(id=2**54+1,value=-0.,reason='沪市',missing=None))
    ref=campaign.publish(Path('kernel/2025-02-10/receipt.json'),record)
    expected=(json.dumps(record,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode()
    assert gzip.decompress(observed['raw'])==expected and ref['path'].endswith('receipt.json.gz')
    assert campaign.receipt_bytes[('kernel','2025-02-10')]==ref['bytes']
    assert job.storage_forecast(100,5,10,49)==274


@pytest.mark.parametrize('codec,suffix',[('json','.json'),('gzip-v1','.json.gz')])
def test_daily_receipt_reader_uses_the_immutable_run_codec(codec,suffix):
    from algobench.formal_sse_calibration_records import read_day_receipt
    class Publication:
        def read_json(self,path,**kwargs):
            if path.name=='run_identity.json':
                return {'daily_control_codec':codec}
            assert path.as_posix().endswith('kernel/2025-02-10/receipt'+suffix)
            return {'passed':True}
    assert read_day_receipt(Publication(),Path('/owned'),'kernel','2025-02-10')=={'passed':True}


def test_verified_fresh_run_dispatches_without_probing_absent_daily_receipts():
    campaign=object.__new__(job.Calibration)
    campaign.a=SimpleNamespace(overlap_days=1)
    campaign.fixed_stock_inputs=None
    campaign.fresh_day_checkpoints=True
    def unexpected(*args):
        raise AssertionError('verified empty phase has no checkpoint to read')
    campaign.accepted=unexpected
    campaign.collect_day=lambda phase,day,*args:dict(phase=phase,date=day)
    assert list(campaign.iter_days('kernel',['2025-02-10'],{'2025-02-10':['600000']},{},None))==[
        dict(phase='kernel',date='2025-02-10')]


def test_scientific_receipt_rejects_nested_mutation():
    record = job.signed(dict(supports={'600000':{'observations':1,'sha256':'a'*64}}))
    assert job.check_signed(record) is record
    record['supports']['600000']['observations']=2
    with pytest.raises(ValueError,match='changed'):
        job.check_signed(record)


def test_gap_monitor_uses_the_accepted_special_lane_and_counts_only_positive():
    sink=job.SpecialGapSink()
    view=SimpleNamespace(array=lambda name: {
        'price_gate_lane':np.array(['ordinary_limit','special_or_marketable','special_or_marketable','special_or_marketable']),
        'special_marketability_tick_gap':np.array([2.,0.,1.,-1.])}[name])
    sink.consume_view(view)
    assert sink.count==1 and sink.retained_bytes()==0


def test_d7_stops_on_error_and_rejects_duplicate_coverage():
    with pytest.raises(ValueError,match='D7'):
        job.validate_stock_rows([dict(code='600000',status='error',error='unknown reference')],['600000'])
    with pytest.raises(ValueError,match='coverage'):
        job.validate_stock_rows([dict(code='600000',status='passed')]*2,['600000','600001'])


def test_d8_selects_rank_451_only_after_all_first_pass_receipts():
    rows=[dict(date=f'day-{i:03}',timing=dict(raw_rows=601-i),content_sha256=str(i)) for i in range(601)]
    result=job.select_full_period_p75(rows)
    assert result['rank']==451 and result['date']=='day-150' and result['raw_rows']==451
    assert result==job.select_full_period_p75(list(reversed(rows)))
    with pytest.raises(ValueError,match='601'):
        job.select_full_period_p75(rows[:-1])


def test_determinism_check_uses_one_worker_and_reversed_sixteen_worker_order(tmp_path,monkeypatch):
    from copy import deepcopy
    codes=['600000','600001']
    rows=[dict(code=code,status='passed',support_identity={'x':{'sha256':'a'*64}}) for code in codes]
    calls=[]
    def run(function,order,**kwargs):
        calls.append((kwargs['max_workers'],list(order)))
        return deepcopy(rows),{'wall_seconds':0.}
    monkeypatch.setattr(job.adapter,'pool_run',run)
    monkeypatch.setattr(job,'STATE',{'hot':tmp_path})
    proof=job.check_day_determinism(codes,rows)
    assert proof['passed'] and calls==[(1,codes),(16,list(reversed(codes)))]
    def changed(function,order,**kwargs):
        other=deepcopy(rows);other[0]['support_identity']['x']['sha256']='b'*64
        return other,{'wall_seconds':0.}
    monkeypatch.setattr(job.adapter,'pool_run',changed)
    with pytest.raises(ValueError,match='determinism differs'):
        job.check_day_determinism(codes,rows)


def test_daily_profile_mode_cannot_start_a_formal_or_multiple_date_campaign():
    common=['--output','output','--control','control','--hot','hot','--expected-revision','a'*40,
        '--profile-daily-only','--dates','2025-02-10']
    with pytest.raises(SystemExit):
        job.parse_args(common)
    assert job.parse_args(common+['--timing-only']).profile_daily_only
    with pytest.raises(SystemExit):
        job.parse_args(common+['2025-02-11','--timing-only'])


def test_daily_pack_keeps_every_stock_and_dual_variant_support(tmp_path):
    campaign=object.__new__(job.Calibration)
    campaign.a=SimpleNamespace(expected_revision='a'*40)
    runs=[reduce_stock_day(np.array(values)) for values in ([1.,1.,2.],[4.,8.])]
    rows=[dict(code=code,supports={'f85.two_sided_best_depth':run},variants={'px':run,'act':run})
        for code,run in zip(('600000','688000'),runs)]
    pack=campaign.make_pack(rows,['600000','688000','600001'],'2026-06-30')
    assert set(pack['stock_supports']['f85.two_sided_best_depth'])=={'600000','688000'}
    assert pack['coverage']['f85.two_sided_best_depth']['missing_stock_days']==1
    assert set(pack['stock_metadata'])=={'600000','600001','688000'}
    path=tmp_path/'day.arrow'
    job.day_runner._write_day_pack_arrow(pack,path)
    restored, selected=job.reducer._selected_runs(path,'lambda42_act',kinds=('support','stock'))
    assert len(selected)==3
    assert restored['stock_metadata']==pack['stock_metadata']
    assert all(run.values.dtype==np.float64 for _,_,run in selected)


def test_original_h2_structural_config_has_only_market_specific_changes():
    import yaml
    base=ROOT/'因子/algobench/configs'
    source=yaml.safe_load((base/'formal_real_data_calibration_open5m_corrected_344_v7.yaml').read_text(encoding='utf8'))
    target=yaml.safe_load((base/'formal_real_data_calibration_sse_public_340_v1.yaml').read_text(encoding='utf8'))
    source['universe']['exchange']='XSHG'
    source['structural_calibration'].pop('source_gap_registry')
    from algobench.replay_options import NATIVE_SSE_CUTOFF_REPLAY
    source['structural_calibration'].update(replay_version=NATIVE_SSE_CUTOFF_REPLAY,
        schema_version='sse-public340-structural-calibration-v1',feature_scope_identity={'content_sha256':job.SCOPE})
    assert source==target


def test_workload_selection_pairs_distinct_cold_dates_across_strata():
    import pandas as pd
    from benchmark_sse_h2_h3_speed import select_workload
    days=pd.bdate_range('2024-01-02',periods=601).strftime('%Y-%m-%d')
    frame=pd.DataFrame(dict(date=days,code=['600000']*601,volume=np.arange(1,602)*100,num_trades=np.arange(1,602)))
    result=select_workload(frame,days[:10])
    assert result['proxy']=='num_trades'
    assert len(set(result['dates']+result['sql_grade_3_dates']))==6
    assert result['selected'][-1]['probability']==.9
    assert not set(result['dates'])&set(days[:10])
    assert result['full_proxy_total']==sum(range(1,602))


def test_speed_comparison_rejects_signed_zero_and_changed_value_types():
    from benchmark_sse_h2_h3_speed import same_bits
    assert not same_bits({'x':0.},{'x':-0.})
    assert not same_bits({'x':1},{'x':1.})
    assert not same_bits([1,2],[2,1])
    assert same_bits({'x':[1,2.]},{'x':[1,2.]})


def test_speed_estimate_counts_complete_day_cycle_and_handoff_idle_time():
    from benchmark_sse_h2_h3_speed import steady_effective_cores,proportional_backtest
    samples=[dict(active_seconds=t,cpu_seconds=cpu) for t,cpu in
        [(0.,0.),(2.,32.),(4.,64.),(6.,68.),(8.,72.),(10.,104.),(12.,136.),(14.,168.)]]
    times=[dict(started_active_seconds=0.,ended_active_seconds=7.,compute_started_active_seconds=2.),
        dict(started_active_seconds=1.,ended_active_seconds=9.,compute_started_active_seconds=4.5),
        dict(started_active_seconds=8.,ended_active_seconds=14.,compute_started_active_seconds=10.5)]
    measured=steady_effective_cores(samples,times,inflight=3)
    assert measured['seconds']==6. and measured['cpu_seconds']==47.
    assert measured['effective_cores']==47./6.
    assert measured['cycle_boundaries']==[4.5,10.5]
    assert proportional_backtest([1.,2.,3.],[3.,6.,9.])['maximum_absolute_relative_error']==0.


def test_overlapping_cycle_contains_whole_interior_day_and_counts_cpu_once():
    from benchmark_sse_h2_h3_speed import steady_effective_cores
    samples=[dict(active_seconds=float(t),cpu_seconds=4.*t) for t in range(17)]
    times=[dict(compute_started_active_seconds=a,ended_active_seconds=b)
        for a,b in ((1.,4.),(2.,10.),(4.,12.),(8.,16.))]
    measured=steady_effective_cores(samples,times,inflight=3)
    assert measured['cycle_intervals']==[[2.,12.]]
    assert measured['seconds']==10. and measured['cpu_seconds']==40.
    assert len(measured['cycles'])==2 and measured['effective_cores']==4.


def test_speed_estimate_rejects_unobserved_cycle_boundaries():
    from benchmark_sse_h2_h3_speed import steady_effective_cores
    samples=[dict(active_seconds=t,cpu_seconds=t*4) for t in (0.,2.,4.)]
    times=[dict(compute_started_active_seconds=t,ended_active_seconds=t+2) for t in (1.,3.,5.)]
    with pytest.raises(ValueError,match='sample'):
        steady_effective_cores(samples,times,inflight=3)


def test_followup_projection_counts_resolvers_and_keeps_one_pool_startup():
    from benchmark_sse_h2_h3_speed import project_followup,inventory_page_reserve
    timings={'f40':dict(seconds=20.,cpu_seconds=100.,stages={'episode':dict(
        startup_wall_seconds=2.,startup_cpu_seconds=3.)}),
        'runtime_build_and_resolve':dict(seconds=4.,cpu_seconds=2.)}
    result=project_followup(timings,2,10)
    assert result['f40']['forecast_wall_seconds']==92.
    assert result['f40']['forecast_cpu_seconds']==488.
    assert result['runtime_build_and_resolve']['forecast_wall_seconds']==20.
    reserve=inventory_page_reserve(100,200,2.,.1,3)
    assert reserve['projected_inventory_pages']==21
    assert reserve['extra_wall_seconds']>0 and reserve['extra_cpu_seconds']>0


@pytest.mark.parametrize('change',['etag','modified','uid','mode','bytes','absent'])
def test_registered_capacity_inventory_detects_changed_accepted_objects(change):
    from copy import deepcopy
    from cleanup_wangly_s3 import StorageError
    root=job.MOUNT/'outputs/sirui/sse-h2-h3-speed-20261027'
    key=(root/'reference/value.json').relative_to(job.MOUNT).as_posix()
    original=dict(key=key,bytes=7,etag='original',modified='Tue, 27 Oct 2026 04:00:00 GMT',
        uid='1005',mode=str(0o100600))
    class Objects:
        def head(self,requested):
            assert requested==key
            if change=='absent':raise StorageError(404,'NoSuchKey')
            result=deepcopy(original)
            result[change]=8 if change=='bytes' else '1007' if change=='uid' else '0' if change=='mode' else 'changed'
            return result
    with pytest.raises((ValueError,StorageError)):
        job.reconcile_capacity_inventory(Objects(),root,[original],{})


def test_registered_capacity_inventory_measures_new_and_republished_objects_without_listing():
    root=job.MOUNT/'outputs/sirui/sse-h2-h3-speed-20261027'
    paths=[root/'reference/value.json',root/'candidate/new.json']
    def identity(path,etag='original'):
        return dict(key=path.relative_to(job.MOUNT).as_posix(),bytes=7,etag=etag,
            modified='Tue, 27 Oct 2026 04:00:00 GMT',uid='1005',mode=str(0o100600))
    class Objects:
        def head(self,key):
            return identity(job.MOUNT/key,'published')
    registered={str(path):7 for path in paths}
    result=job.reconcile_capacity_inventory(Objects(),root,[identity(paths[0])],registered,
        changed={str(paths[0])})
    assert result==sorted([identity(path,'published') for path in paths],key=lambda row:row['key'])


def test_registered_capacity_inventory_rejects_foreign_namespace():
    root=job.MOUNT/'outputs/sirui/sse-h2-h3-speed-20261027'
    with pytest.raises(ValueError,match='escapes'):
        job.reconcile_capacity_inventory(object(),root,[],{str(job.MOUNT/'outputs/sirui/other/value.json'):7})


def test_capacity_matches_unaccepted_structural_outputs_to_the_current_run():
    campaign = job.MOUNT/'outputs/sirui/sse-cpp-calibration-20261124'
    run = campaign/'resumed'
    accepted = run/'daily_supports/date=2025-07-15/f40-facts.tar.zst'
    pending = run/'daily_supports/date=2025-07-17/f40-facts.tar.zst'
    day_pack = run/'structural/2025-07-17/day_pack.arrow'
    keys = (accepted, pending, day_pack, run/'structural/2025-07-15/receipt.json.gz',
            run/'kernel/2025-07-17/receipt.json.gz',
            campaign/'sibling/daily_supports/date=2025-07-17/f40-facts.tar.zst')
    prior = [dict(key=path.relative_to(job.MOUNT).as_posix()) for path in keys]
    assert job.unaccepted_capacity_paths(run, prior, ['2025-07-15', '2025-07-16', '2025-07-17']) == {
        str(pending), str(day_pack),
    }


@pytest.mark.parametrize('transient',[False,True])
@pytest.mark.parametrize('bounded_slice',[False,True])
def test_capacity_directory_discovery_covers_nested_prefixes_and_resumes_failed_children(tmp_path,monkeypatch,transient,bounded_slice):
    import cleanup_wangly_s3 as storage
    from cleanup_wangly_s3 import StorageError
    original=storage.tree_inventory
    slices=[]
    def inventory(*args,**kwargs):
        if bounded_slice and not slices:kwargs['max_pages']=1
        result=original(*args,**kwargs)
        slices.append(result['complete'])
        return result
    monkeypatch.setattr(storage,'tree_inventory',inventory)
    prefix='outputs/sirui/sse-h2-h3-speed-20261027/'
    calls={}
    class Objects:
        def page(self,current,*,token=None,delimiter=None,limit=1000):
            assert token is None and delimiter=='/' and limit==100
            calls[current]=calls.get(current,0)+1
            if transient and current==prefix+'a/' and calls[current]==1:
                raise StorageError(0,'TimeoutError')
            children=[prefix+'a/',prefix+'b/'] if current==prefix else [prefix+'a/nested/'] if current==prefix+'a/' else []
            names=['control.json'] if current==prefix else ['value.npz'] if current.endswith(('nested/','b/')) else []
            return dict(rows=[dict(key=current+name,bytes=7,etag='etag',modified='date') for name in names],
                children=children,complete=True,next_token=None)
    rows=job.discover_calibration_artifacts(Objects(),prefix,tmp_path)
    assert [row['key'] for row in rows]==[prefix+'a/nested/value.npz',prefix+'b/value.npz',prefix+'control.json']
    assert calls[prefix]==1 and calls[prefix+'a/']==(2 if transient else 1)
    assert slices[-1] and (not bounded_slice or slices[0] is False)
    assert not list(tmp_path.iterdir())


def test_capacity_directory_discovery_rejects_a_partial_permission_failure(tmp_path):
    from cleanup_wangly_s3 import StorageError
    class Objects:
        def page(self,*args,**kwargs):raise StorageError(403,'AccessDenied')
    with pytest.raises(ValueError,match='inventory incomplete'):
        job.discover_calibration_artifacts(Objects(),'outputs/sirui/sse-h2-h3-speed-20261027/',tmp_path)


@pytest.mark.parametrize('native_complete', [True, False])
def test_bounded_capacity_discovery_uses_only_a_complete_native_list(tmp_path, monkeypatch, native_complete):
    import cleanup_wangly_s3 as storage

    prefix = 'outputs/sirui/sse-cpp-calibration-20261124/'
    publication = object()
    expected = dict(key=prefix+'receipt.json', bytes=19, etag='etag', modified='date')
    calls = []

    def native(objects, requested, out, **options):
        assert requested == prefix and options['publication'] is publication
        calls.append('native')
        out.mkdir()
        storage.write_json(out/'page-00001.json', {'rows': [expected if native_complete else
            dict(expected, key=prefix+'partial.json')]})
        return {'complete': native_complete, 'objects': 1}

    class Objects:
        def page(self, requested, *, delimiter, **kwargs):
            assert requested == prefix and delimiter == '/'
            calls.append('tree')
            return dict(rows=[expected], children=[], complete=True, next_token=None)

    monkeypatch.setattr(storage, 'mc_inventory', native)
    rows = job.discover_calibration_artifacts(Objects(), prefix, tmp_path, publication=publication)
    assert rows == [expected]
    assert calls == (['native'] if native_complete else ['native', 'tree'])
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('incomplete_child', [False, True])
def test_campaign_capacity_discovery_lists_run_prefixes_independently(tmp_path, monkeypatch, incomplete_child):
    import cleanup_wangly_s3 as storage

    prefix = 'outputs/sirui/sse-cpp-calibration-20261124/'
    children = [prefix+'a/', prefix+'b/']
    root_row = dict(key=prefix+'coverage.json', bytes=7, etag='e', modified='date')
    children_rows = {key: dict(root_row, key=key+'receipt.json') for key in children}
    native_requests = []
    tree_requests = []

    def native(objects, requested, out, **options):
        native_requests.append(requested)
        out.mkdir()
        complete = not (incomplete_child and requested == children[-1])
        row = children_rows[requested] if complete else dict(root_row, key=requested+'partial.json')
        storage.write_json(out/'page-00001.json', {'rows': [row]})
        return dict(complete=complete, objects=1)

    class Objects:
        def page(self, requested, *, delimiter, **kwargs):
            assert delimiter == '/'
            if requested == prefix:
                return dict(rows=[root_row], children=children, complete=True, next_token=None)
            tree_requests.append(requested)
            return dict(rows=[children_rows[requested]], children=[], complete=True, next_token=None)

    monkeypatch.setattr(storage, 'mc_inventory', native)
    rows = job.discover_calibration_artifacts(Objects(), prefix, tmp_path,
                                             publication=object(), campaign=True)
    assert sorted(native_requests) == children
    assert tree_requests == (children[-1:] if incomplete_child else [])
    assert rows == sorted([root_row, *children_rows.values()], key=lambda row: row['key'])
    assert not list(tmp_path.iterdir())


def test_campaign_capacity_discovery_uses_directory_listing_after_four_native_timeouts(tmp_path, monkeypatch):
    import cleanup_wangly_s3 as storage

    prefix = 'outputs/sirui/sse-cpp-calibration-20261124/'
    children = [prefix + f'run-{index}/' for index in range(6)]
    expected = [dict(key=child+'receipt.json', bytes=7) for child in children]
    native_requests = []

    def native(objects, requested, out, **options):
        native_requests.append(requested)
        return dict(complete=False, objects=0, error_kind='TimeoutExpired')

    class Objects:
        def page(self, requested, *, delimiter, **kwargs):
            assert delimiter == '/'
            if requested == prefix:
                return dict(rows=[], children=children, complete=True, next_token=None)
            row, = [row for row in expected if row['key'].startswith(requested)]
            return dict(rows=[row], children=[], complete=True, next_token=None)

    monkeypatch.setattr(storage, 'mc_inventory', native)
    assert job.discover_calibration_artifacts(Objects(), prefix, tmp_path,
        publication=object(), campaign=True) == expected
    assert sorted(native_requests) == children[:4]
    assert not list(tmp_path.iterdir())


def test_checkpoint_compatibility_preserves_every_consumed_scorer_body():
    source='def score_response_template():\n return 1\ndef score_aggressive_burst():\n return 2\n'
    template=source.replace('return 1','return 3')
    changed=source.replace('return 2','return 3')
    assert job.calibration_scorer_ast(source)==job.calibration_scorer_ast(template)
    assert job.calibration_scorer_ast(source)!=job.calibration_scorer_ast(changed)


def test_coordinator_checkpoint_rejects_science_changes_and_ignores_clock_only_fields():
    source='def stock_worker(code):\n row={"quantity":1}\n return row\n'
    timed=source.replace(' return row',' mark=clock()\n row["d9_seconds"]=clock()-mark\n return row')
    assert job.coordinator_scientific_ast(source)==job.coordinator_scientific_ast(timed)
    assert job.coordinator_scientific_ast(source)!=job.coordinator_scientific_ast(source.replace(':1',':2'))


def test_external_cpu_and_memory_lease_is_released_on_failure(tmp_path):
    from snapshot.resource_ledger import ResourceLedger
    ledger=ResourceLedger(str(tmp_path/'ledger'),16,64*1024**3)
    with pytest.raises(RuntimeError,match='failed publication'):
        with job.resource_lease(ledger,4,2*1024**3):
            assert ledger.snapshot()['active_slots']==4
            raise RuntimeError('failed publication')
    assert ledger.snapshot()['active_slots']==0
    assert ledger.snapshot()['reserved_bytes']==0


@pytest.mark.parametrize('identity_error',[False,True])
def test_identity_workers_can_use_the_full_ledger_after_clock_tables_are_released(tmp_path,monkeypatch,identity_error):
    from snapshot.resource_ledger import ResourceLedger
    ledger=ResourceLedger(str(tmp_path/'ledger'),16,64*1024**3)
    raw=SimpleNamespace(table_frames={name:{'600000':job.pd.DataFrame({'channel_no':[1]})} for name in job.FIELDS})
    campaign=object.__new__(job.Calibration)
    campaign.a=SimpleNamespace(control=tmp_path/'control',hot=tmp_path/'hot',overlap_days=6,
        parser_threads=1,profile_daily_only=False,batch_input_identities=True,resource_ledger=ledger)
    campaign.pub=object();campaign.config=object();campaign.native_options=lambda:None
    campaign.prepared_mysql = dict(path='driver', sha256='a'*64)
    campaign.identity = dict(prepared_mysql=campaign.prepared_mysql)
    monkeypatch.setitem(sys.modules,'resource',SimpleNamespace(RUSAGE_CHILDREN=-1,getrusage=lambda who:(0.,0.)))
    monkeypatch.setattr(job,'STATE',{})
    monkeypatch.setattr(job,'DAY_CONTEXT',{})
    monkeypatch.setattr(job,'record_day_read',lambda *args:False)
    from snapshot import native_doris_prepared
    connection = object()
    def prepared_factory(path, *, expected_sha256):
        assert path == 'driver' and expected_sha256 == 'a'*64
        return connection
    monkeypatch.setattr(native_doris_prepared, 'prepared_mysql_factory', prepared_factory)
    def load_day(*args, popen_factory, **kwargs):
        assert popen_factory is connection
        return raw, {'tables': []}
    monkeypatch.setattr(job, 'load_memory_day', load_day)
    monkeypatch.setattr(job,'read_day',lambda *args,**kwargs:{})
    monkeypatch.setattr(job.pa,'set_cpu_count',lambda count:None)
    monkeypatch.setattr(job.pa,'set_io_thread_count',lambda count:None)
    monkeypatch.setattr(job.adapter,'DAY',job.adapter.DAY)
    monkeypatch.setattr(job.adapter,'channel_worker',job.ORIGINAL_CHANNEL_WORKER)
    monkeypatch.setattr(job.adapter,'phase_statuses',lambda *args:{'600000':object()})
    monkeypatch.setattr(job.adapter,'scope_sample',lambda:{})
    def clocks(*args,**kwargs):
        assert ledger.snapshot()['reserved_bytes']==4*1024**3
        return {},{'wall_seconds':1.}
    monkeypatch.setattr(job.adapter,'channel_indices',clocks)
    def identities(function,tables,**kwargs):
        assert function is job.batch_identity_worker
        assert ledger.snapshot()['active_slots']==0
        assert ledger.snapshot()['reserved_bytes']==0
        with ledger.acquire(16,64*1024**3):
            assert all(job.STATE['identity_frames'][name]['600000'] is raw.table_frames[name]['600000'] for name in tables)
        if identity_error:raise RuntimeError('identity worker failed')
        return [dict(code=name,status='completed',identities={'600000':name}) for name in tables],{}
    monkeypatch.setattr(job.adapter,'pool_run',identities)
    if identity_error:
        with pytest.raises(RuntimeError,match='identity worker failed'):
            campaign.prepare_day('kernel','2025-02-10',['600000'],{'days':{'2025-02-10':{}}},None)
        assert 'identity_frames' not in job.STATE
    else:
        campaign.prepare_day('kernel','2025-02-10',['600000'],{'days':{'2025-02-10':{}}},None)
        assert job.STATE['input_identities']=={name:{'600000':name} for name in job.FIELDS}
    assert ledger.snapshot()['active_slots']==0 and ledger.snapshot()['reserved_bytes']==0
    assert job.adapter.channel_worker is job.ORIGINAL_CHANNEL_WORKER


def _delayed_day_receipt(task):
    import time
    phase,day,codes=task
    time.sleep(.2 if day=='2026-06-01' else .01)
    return dict(date=day,phase=phase,stocks=codes)


@pytest.mark.skipif(sys.platform!='linux',reason='formal day owners use Linux fork')
def test_two_inflight_days_deliver_canonical_receipts_with_a_shared_lifetime(tmp_path,monkeypatch):
    campaign=object.__new__(job.Calibration)
    campaign.a=SimpleNamespace(overlap_days=2,hot=tmp_path)
    campaign.identity={'content_sha256':'a'*64}
    campaign.accepted=lambda phase,day:None
    published=[]
    campaign.publish=lambda name,value:published.append((str(name),value))
    monkeypatch.setattr(job,'collect_day_process',_delayed_day_receipt)
    days=['2026-06-01','2026-06-02','2026-06-03']
    records=list(campaign.iter_days('kernel',days,{day:['600000'] for day in days},{},None))
    assert [row['date'] for row in records]==days
    pipeline=published[-1][1]
    assert pipeline['peak_days']==2
    assert pipeline['delivered']==days and pipeline['unaccepted']==[]


@pytest.mark.skipif(sys.platform=='win32',reason='certified native numeric adapter runs on Linux')
def test_native_candidate_gap_and_d9_monitor_use_public_v5_input():
    sys.path.insert(0,str(ROOT/'因子/algobench/tests'))
    from dataclasses import replace
    from test_sse_order_flow import tables,book
    from test_sse_public_adapter import adapt_tables,WINDOW
    raw=tables(book()+[(4,'09:30:00',10,'B',100,9.98),(6,'09:30:02',11,'B',100,9.98)],[],
        [(5,'09:30:01',10,'B',100)])
    value,_=adapt_tables(raw,calibration_projection=True)
    quote=job.resolve_quote_tick_metadata(date='2026-06-30',code='600000',exchange='XSHG')
    sink=job.SpecialGapSink()
    summary=job.collect_kernels(value,window_spec=replace(WINDOW,market='XSHG'),quote=quote,
        config=job.kernel_config(method_version=3),diagnostic_sinks=(sink,))
    assert summary['candidate_edge_count']>0 and sink.count==0
    scales=dict.fromkeys(job.kernel_config(method_version=3).scale_names,1.)
    telemetry={}
    job.collect_structural(value,window_spec=replace(WINDOW,market='XSHG'),quote=quote,scales=scales,
        telemetry_out=telemetry,method_version=3)
    assert telemetry['accepted_pair_rows']==telemetry['special_gap_audited_rows']>0
    assert telemetry['special_positive_gap_edges']==0
    counts=job.monitor_censoring(value,scales)
    assert job.sum_censoring_counts([counts])['passed']

@pytest.mark.parametrize('enabled',[False,True])
@pytest.mark.parametrize('failed',[False,True])
def test_channel_task_restores_gc_state_after_completion_or_failure(monkeypatch,enabled,failed):
    import gc
    prior=gc.isenabled()
    (gc.enable if enabled else gc.disable)()
    def worker(channel):
        assert not gc.isenabled()
        if failed:raise ValueError('clock failed')
        return channel
    monkeypatch.setattr(job,'ORIGINAL_CHANNEL_WORKER',worker)
    monkeypatch.setattr(job,'STATE',{})
    try:
        if failed:
            with pytest.raises(ValueError,match='clock failed'):job.ledger_channel_worker(3)
        else:assert job.ledger_channel_worker(3)==3
        assert gc.isenabled()==enabled
    finally:(gc.enable if prior else gc.disable)()

@pytest.mark.parametrize('failed',[False,True])
def test_raw_memory_leases_release_unused_capacity_and_retain_live_inputs(failed):
    import multiprocessing
    from algobench.formal_worker_memory import SharedByteBudget
    context=multiprocessing.get_context('spawn')
    budget=SharedByteBudget(8,context);stop=context.Event()
    with job.raw_day_lease(budget,stop,6) as resize:
        assert budget.used.value==6
        resize(3)
        with job.raw_day_lease(budget,stop,4):assert budget.used.value==7
        assert budget.used.value==3
        with pytest.raises(ValueError):resize(4)
        assert budget.used.value==3
        if failed:
            with pytest.raises(RuntimeError):
                with job.raw_day_lease(budget,stop,4):raise RuntimeError('load failed')
    assert budget.used.value==0 and budget.peak.value==7
    stop.set()
    with pytest.raises(RuntimeError,match='D7'):
        with job.raw_day_lease(budget,stop,4):pass
    assert budget.used.value==0


def test_raw_admission_preserves_the_day_limit_while_expanding_the_window():
    assert job.raw_day_limit(3)==16*1024**3//3
    assert job.raw_day_limit(4)==job.raw_day_limit(6)==4*1024**3


@pytest.mark.parametrize('scope_bytes',[2*1024**3,33*1024**3])
def test_f40_stage_admission_precedes_pools_and_preserves_quantiles(tmp_path,monkeypatch,scope_bytes):
    from contextlib import contextmanager
    import calibrate_open5m_f40_stages as stages
    import algobench.formal_worker_memory as memory
    from algobench.formal_calibration_quantiles import WeightedSupportRun

    dates=['2026-06-29','2026-06-30']
    manifests={}
    for day in dates:
        path=tmp_path/(day+'.json');path.write_text('{}')
        manifests[day]=path,dict(business_revision='source')
    events=[]
    records=[]
    @contextmanager
    def pool(*args,**kwargs):
        events.append('pool')
        yield None
    names=dict(episode=('episode_wall_seconds','episode_event_gate'),
        anchor=('search_wall_seconds','search_event_gate','price_upper_ticks'),
        cost=('lambda40',),match_1=('theta40_L',))
    def collect(*,day,stage,**kwargs):
        support=WeightedSupportRun(np.array([1.+dates.index(day)]),np.array([1.]),1)
        return {name:support for name in names[stage]},dict(date=day,stage=stage)
    monkeypatch.setattr(stages,'_load_sources',lambda *args:manifests)
    monkeypatch.setattr(stages,'_matching_pool',pool)
    monkeypatch.setattr(stages,'_day_stage',collect)
    arguments=dict(dates=dates,revision='run',dates_sha256='dates',workers=4,
                   day_concurrency=2,input_cache_bytes=0)
    baseline=stages.calibrate_f40_stages(output_root=tmp_path/'baseline',**arguments)
    events.clear()
    def reclaim():
        events.append('reclaim')
        return dict(resident_before_bytes=26*1024**3,resident_after_bytes=1024**3,
                    reclaimed=True,reclaim_seconds=.01)
    monkeypatch.setattr(memory,'reclaim_worker_memory',reclaim)
    def freeze():
        events.append('freeze')
        return dict(frozen_core_objects=42,core_freeze_seconds=.01)
    monkeypatch.setattr(memory,'freeze_shared_runtime',freeze)
    monkeypatch.setattr(job.adapter,'scope_sample',lambda:dict(memory_bytes=scope_bytes))
    campaign=object.__new__(job.Calibration)
    def publish(path,record):
        events.append('publish');records.append((path,record))
    campaign.publish=publish
    if scope_bytes>=32*1024**3:
        with pytest.raises(MemoryError,match='F40 stage scope'):
            stages.calibrate_f40_stages(output_root=tmp_path/'bounded',
                stage_admission=campaign.admit_f40_stage,**arguments)
        assert events==['reclaim','freeze','publish'] and not records[0][1]['admitted']
    else:
        actual=stages.calibrate_f40_stages(output_root=tmp_path/'bounded',
            stage_admission=campaign.admit_f40_stage,**arguments)
        assert actual['parameters']==baseline['parameters']
        assert actual['theta40_L']==baseline['theta40_L']
        assert [row['quantiles'] for row in actual['stages']]==[row['quantiles'] for row in baseline['stages']]
        assert events==['reclaim','freeze','publish','pool']+['reclaim','publish','pool']*3
        assert records[0][1]['shared_core_freeze']['frozen_core_objects']==42
        assert all(row[1]['shared_core_freeze'] is None for row in records[1:])
        assert [row[1]['stage'] for row in records]==list(names)
        assert all(row[1]['admitted'] for row in records)
