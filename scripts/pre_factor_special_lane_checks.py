"""Bounded T1 comparison using historical scoring functions and current shared consumers."""
import ast
from contextlib import contextmanager, ExitStack
from dataclasses import replace
from functools import wraps
import hashlib
from pathlib import Path
import subprocess
import time
import traceback
from unittest.mock import patch

import numpy as np
import pandas as pd

from algobench import formal_pairing as pairing, formal_pair_reducers as reducers, formal_scorers as scorers
from algobench.formal_engine import build_shared_artifacts, load_frozen_gate_bundle
from algobench.formal_artifact_graph import Artifact
from algobench.formal_pair_execution import PairExecutionPlan
from algobench.formal_pairing import score_candidate_components, match_candidate_edges
from algobench.formal_price_units import resolve_quote_tick_metadata
from algobench.replay_options import ReplayOptions, NATIVE_SSE_CUTOFF_REPLAY

BEFORE = '68d8b8febbba91c28d66c9aff2ca68ddb7bba8ed'
R = None
ENGINE = None
SELECTED = set()
TINY = None
HISTORICAL = {}
PROVENANCE = {}
IDENTITY = ['cancel_order_id','cancel_seq','replacement_order_id']
MATCH_COLUMNS = IDENTITY+['replacement_submit_seq','abs_delta_t_seconds','edge_score']
PAIR_EXECUTION = PairExecutionPlan(False,False,False,False,False)


def historical_function(module, filename, name):
    source = subprocess.check_output(['git','show',BEFORE+':因子/algobench/src/algobench/'+filename],
        cwd=Path(__file__).resolve().parents[1]).decode('utf-8')
    function = next(n for n in ast.walk(ast.parse(source)) if isinstance(n,ast.FunctionDef) and n.name==name)
    namespace = dict(vars(module))
    exec(compile(ast.Module(body=[function],type_ignores=[]),BEFORE+':'+filename,'exec'),namespace)
    PROVENANCE[name] = dict(revision=BEFORE,file=filename,source_sha256=hashlib.sha256(source.encode()).hexdigest(),
        function_sha256=hashlib.sha256(ast.get_source_segment(source,function).encode()).hexdigest())
    return namespace[name]


def prepare_historical():
    HISTORICAL['frame'] = historical_function(pairing,'formal_pairing.py','score_candidate_components')
    HISTORICAL['array'] = historical_function(reducers,'formal_pair_reducers.py','_score_view_signature_arrays')


@contextmanager
def historical_prices():
    @wraps(HISTORICAL['frame'])
    def frame(*args,**kwargs):
        kwargs.pop('theta_marketability_ticks',None)
        return HISTORICAL['frame'](*args,**kwargs)
    with ExitStack() as stack:
        for module in (pairing,reducers,scorers):
            stack.enter_context(patch.object(module,'score_candidate_components',frame))
        stack.enter_context(patch.object(reducers.PairReducerSink,'_score_view_signature_arrays',HISTORICAL['array']))
        yield


class CandidateComparison:
    """Keep only bounded matching projections, never raw or lifecycle snapshots."""
    def __init__(self,kernels,*,retain_matching=True,require_zero_gap=False):
        self.kernels = kernels
        self.retain_matching = retain_matching
        self.require_zero_gap = require_zero_gap
        self.frames = []
        self.bytes = self.rows = self.positive = self.changed = 0

    def begin(self,*,schema,metadata):
        self.metadata = metadata

    def consume(self,batch):
        self.consume_view(pairing.PairCandidateBatchView.create(batch,metadata=self.metadata))

    def consume_view(self,view):
        names = MATCH_COLUMNS[:-1]+['abs_delta_event_count','qty_log_distance_best',
            'price_gate_lane','price_gate_distance_ticks','replacement_marketability','special_marketability_tick_gap']
        frame = pd.DataFrame({name:view.array(name) for name in names})
        kwargs = dict(theta_wall_seconds=self.kernels['theta_wall_seconds'],theta_events=self.kernels['theta_events'],
            theta_qty=self.kernels['theta_qty'],theta_price_ticks=self.kernels['theta_price_ticks'])
        old = HISTORICAL['frame'](frame,**kwargs)
        new = score_candidate_components(frame,theta_marketability_ticks=self.kernels['theta_marketability_ticks'],**kwargs)
        special = frame.price_gate_lane.eq('special_or_marketable').to_numpy()
        positive = special & frame.special_marketability_tick_gap.gt(0).to_numpy()
        changed = old.edge_score.to_numpy().view(np.uint64)!=new.edge_score.to_numpy().view(np.uint64)
        if np.any(changed & ~positive):
            raise ValueError('T1 changes an edge outside positive special-lane gaps')
        self.rows += len(frame); self.positive += int(positive.sum()); self.changed += int(changed.sum())
        if not self.retain_matching:
            if self.require_zero_gap and positive.any():
                raise ValueError('SSE special lane has positive gaps: '+str(frame.loc[positive,IDENTITY+['special_marketability_tick_gap']].to_dict('records')))
            return
        projection = new[MATCH_COLUMNS].copy()
        projection['old_score'] = old.edge_score.to_numpy()
        self.bytes += int(projection.memory_usage(index=True,deep=True).sum())
        if self.bytes>2*1024**3:
            raise ValueError('changed-stock matching projection exceeds 2 GiB')
        self.frames.append(projection)

    def finish(self,*,stats):
        if self.rows != stats.candidate_row_count:
            raise ValueError('candidate comparison stream inventory differs')

    def abort(self,exc):
        self.frames.clear()

    def result(self):
        changes = {}
        if self.changed:
            if not self.retain_matching:
                raise ValueError('changed scores require a complete matching projection')
            frame = pd.concat(self.frames,ignore_index=True)
            self.frames.clear()
            old_score = frame.pop('old_score').to_numpy(copy=True)
            new_score = frame.pop('edge_score').to_numpy(copy=True)
            for mode in ('local_best','mutual_best','global1to1'):
                frame['edge_score'] = old_score
                left = match_candidate_edges(frame,mode=mode)
                a = set(map(tuple,left[IDENTITY].itertuples(index=False,name=None)))
                del left
                frame['edge_score'] = new_score
                right = match_candidate_edges(frame,mode=mode)
                b = set(map(tuple,right[IDENTITY].itertuples(index=False,name=None)))
                del right
                changes[mode] = dict(stocks=int(a!=b),removed_edges=len(a-b),added_edges=len(b-a),changed_edges=len(a^b))
        else:
            changes = {mode:dict(stocks=0,removed_edges=0,added_edges=0,changed_edges=0)
                for mode in ('local_best','mutual_best','global1to1')}
        return dict(candidate_edges=self.rows,special_positive_gap_edges=self.positive,score_changed_edges=self.changed,
            matching_changes=changes,projection_peak_bytes=self.bytes,
            identical_score_proof=self.changed==0)


def native_inputs(code):
    common = R.a.common
    raw = [common.TABLES[n].iloc[common.INDICES[n].get(code,[])] for n in ('order','trade','cancel')]
    events = common.events_from_tables(*raw,common.CONFIG,continuous_only=False,passthrough_vendor_side=True)
    from algobench.szse_replay import ReplayPlan
    options = R.a.source.REPLAY
    plan = ReplayPlan.from_tables(*raw,day=R.DAY,cancel_classification=options.cancel_classification,
        terminal_closure=options.terminal_closure).with_channel_closures(common.CLOSURES)
    return events, plan


def candidate_only(events,plan,sink,*,value=None,market='XSHE'):
    quote = resolve_quote_tick_metadata(date=R.DAY,code=str(events.code.iloc[0]),exchange=market)
    shared = build_shared_artifacts(events,event_replay_mode='legacy' if value is not None else 'fused',replay_plan=plan,factor_input=value,
        replay_options=ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY,True) if market=='XSHG' else R.a.source.REPLAY,
        window_spec=R.pilot.SPEC if market=='XSHG' else R.a.common.WINDOW,
        pair_candidate_window_seconds=3.11,quantity_gate_fraction=.1,response_lookback_seconds=3.11,
        required_artifacts={Artifact.PAIRS},pair_candidate_sinks=(sink,),pair_execution_plan=PAIR_EXECUTION,
        pair_scoring_mode='stream',quote_tick_metadata=quote,pair_lifecycle_projection=value is not None,pair_direct_preparation=value is not None,
        build_pair_stock_context_on_return=False,compute_pair_logical_fingerprint=False,
        collect_pair_replacement_order_ids=False,full_pair_enumeration_audit=False)
    return shared


def full_scores(events,plan,sink):
    import algobench.formal_engine as engine_module
    from algobench.formal_corrected344_manifest import load_corrected344_manifest
    from algobench.cancel_phase_panel import compute_phase_from_lifecycle
    from algobench.depth_match_panel import project_depth_match_events
    from algobench.depth_match_factors import aggregate_depth_match
    capture = {}
    original = engine_module.build_order_context_matrix
    def contexts(lifecycle,*args,**kwargs):
        capture['lifecycle'] = lifecycle
        return original(lifecycle,*args,**kwargs)
    with patch.object(engine_module,'build_order_context_matrix',contexts):
        after = ENGINE.run_stock_day(events,date=R.DAY,code=str(events.code.iloc[0]),replay_plan=plan,pair_candidate_sinks=(sink,))
        with historical_prices():
            before = ENGINE.run_stock_day(events,date=R.DAY,code=str(events.code.iloc[0]),replay_plan=plan)
    extra = {}
    for side in ('buy','sell'):
        values,_,_ = compute_phase_from_lifecycle(capture['lifecycle'],events,window_spec=R.a.common.WINDOW,direction=side)
        extra.update({name+'__side_'+side:score for name,score in values.items()})
    depth = project_depth_match_events(events,replay_plan=plan,replay_options=R.a.source.REPLAY)
    values,_ = aggregate_depth_match(depth)
    extra.update(values)
    left,right = {**before.row.iloc[0].to_dict(),**extra},{**after.row.iloc[0].to_dict(),**extra}
    columns = []
    for row in load_corrected344_manifest()['features']:
        key = row['original_column']+('__side_'+row['direction'] if row['source'].startswith('cancel_') else '')
        if key not in left or key not in right:
            raise ValueError('corrected344 scoring lacks source column '+key)
        columns.append(dict(column=row['model_column'],before=float(left[key]),after=float(right[key])))
    if len(columns)!=344:
        raise ValueError('full score comparison must contain exactly 344 columns')
    for result in (before,after):
        if result.pair_candidates is not None:
            result.pair_candidates.close()
    return columns,dict(before=dict(before.phase_seconds),after=dict(after.phase_seconds))


def tiny_supports(value,code):
    quote = resolve_quote_tick_metadata(date=R.DAY,code=code,exchange='XSHG')
    result,_,_,variants = R.pilot.collect_structural(value,window_spec=R.pilot.SPEC,
        quote=quote,scales=TINY['pilot_scales'])
    from algobench.formal_public_marketability_calibration import collect_public_marketability
    sample = collect_public_marketability(value,window_spec=R.pilot.SPEC,quote=quote)
    supports = {name:R.pilot.support_identity(run) for name,run in result.supports.items()}
    supports['theta_marketability_ticks'] = R.pilot.support_identity(sample.support)
    variant = {name:R.pilot.support_identity(run) for name,run in variants.items()}
    expected = next(r for r in TINY['structural_records'] if r['code']==code)
    if supports!=expected['support_identity'] or variant!=expected['variant_identity']:
        raise ValueError('tiny supports differ from frozen tiny-r01 identities')
    return dict(supports=supports,variants=variant,exact=True)


def tiny_worker(code):
    started,cpu = time.perf_counter(),time.process_time()
    try:
        value,_ = R.public_input(code,projection=False)
        result = dict(code=code,status='passed',tiny_supports=tiny_supports(value,code))
    except Exception as error:
        result = dict(code=code,status='error',error=str(error),traceback=traceback.format_exc(limit=12))
    result.update(worker_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu)
    return result


def worker(code):
    started,cpu = time.perf_counter(),time.process_time()
    try:
        kernels = R.CONFIG['sse_reference' if R.MARKET=='XSHG' else 'szse_reference']['parameters']
        sink = CandidateComparison(kernels,retain_matching=False,require_zero_gap=R.MARKET=='XSHG')
        supports = None
        if R.MARKET=='XSHG':
            value,_ = R.public_input(code,projection=False)
            candidate_only(value.events,None,sink,value=value,market='XSHG')
            if R.DAY=='2026-06-30' and code in {r['code'] for r in TINY['structural_records']}:
                supports = tiny_supports(value,code)
            columns = phases = None
        else:
            events,plan = native_inputs(code)
            if code in SELECTED:
                columns,phases = full_scores(events,plan,sink)
            else:
                candidate_only(events,plan,sink)
                columns = phases = None
            if sink.changed:
                counts = sink.rows,sink.positive,sink.changed
                matching = CandidateComparison(kernels)
                candidate_only(events,plan,matching)
                if counts!=(matching.rows,matching.positive,matching.changed):
                    raise ValueError('matching replay differs from the complete score comparison')
                sink = matching
        result = dict(code=code,status='passed',market=R.MARKET,date=R.DAY,**sink.result(),
            tiny_supports=supports,columns=columns,scoring_phases=phases)
    except Exception as error:
        result = dict(code=code,status='error',error=str(error),traceback=traceback.format_exc(limit=14))
    result.update(worker_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu)
    return result


def initialize_engine(runtime_path):
    from algobench.formal_panel import _cached_engine
    from algobench.formal_corrected344_manifest import DEFAULT_SCOPE
    window = R.a.common.WINDOW
    gate = load_frozen_gate_bundle(runtime_path,window_spec=window)
    return _cached_engine(str(R.HOT/'engine'),str(R.REPO/'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml'),
        str(runtime_path),'evaluation','sufficient','stream','fused','optimized',window,False,
        gate.gate.pair_horizon_seconds,gate.gate.event_horizon,gate.gate.quantity_gate_fraction,
        gate.gate.limit_price_gate_ticks,gate.gate.response_lookback_seconds,gate.bundle_sha256,
        feature_manifest_path=str(DEFAULT_SCOPE),replay_options=R.a.source.REPLAY)


def run(research):
    global R,ENGINE,SELECTED,TINY
    R = research
    prepare_historical()
    cohort,cohort_sha = R.frozen_cohort()
    pub = R.pilot.ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    TINY,tiny_sha = pub.read_json('/home/wenjie/hdd-store/outputs/sirui/sse-marketability-f26-research-20261025/tiny-r01/summary.json',with_sha256=True)
    runtime_path = Path('/tmp/wenjie-pre-factor-method-checks-20261026-special-inputs/runtime_parameters.json')
    if hashlib.sha256(runtime_path.read_bytes()).hexdigest()!=R.CONFIG['szse_reference']['sha256']:
        raise ValueError('frozen corrected344 runtime SHA differs')
    import json
    runtime = json.loads(runtime_path.read_bytes())
    if runtime['parameters']!=R.CONFIG['szse_reference']['parameters']:
        raise ValueError('runtime kernels differ from the frozen six kernels')
    records,timings = [],[]
    for row in cohort['cohorts']:
        R.MARKET = row['market']
        reused = False
        for root in getattr(R,'SPECIAL_RESUME_ROOTS',()):
            path = Path(root)/f'special-lane-{R.MARKET}-{row["date"]}.json'
            prior_result = pub.read_json(path,with_sha256=True,optional=True)
            if prior_result is None:
                continue
            prior,prior_sha = prior_result
            prior_codes = [r['code'] for r in prior['records']]
            expected_codes = set(row['codes'])
            if (prior['config_sha256']!=R.CONFIG_SHA or prior['source']!=row['source']
                    or len(prior_codes)!=len(set(prior_codes))
                    or any(r['status']!='passed' or r['market']!=R.MARKET or r['date']!=row['date'] for r in prior['records'])):
                raise ValueError('special-lane resume differs from the certified completed SSE day')
            if R.MARKET=='XSHG':
                if set(prior_codes)!=expected_codes or any(r['special_positive_gap_edges'] for r in prior['records']):
                    raise ValueError('resumed SSE cohort or special gaps differ')
            else:
                scored = [r for r in prior['records'] if r['columns'] is not None]
                if (len(prior_codes)!=2827 or any(not c.startswith(('00','30')) for c in prior_codes)
                        or {r['code'] for r in scored}!=expected_codes or any(len(r['columns'])!=344 for r in scored)):
                    raise ValueError('resumed SZSE full-market or scoring inventory differs')
                for record in scored:
                    for column in record['columns']:
                        for key in ('before','after'):
                            if column[key] is None:
                                column[key] = float('nan')
            if row['date']=='2026-06-30':
                expected = {r['code']:r for r in TINY['structural_records']}
                supports = {r['code']:r['tiny_supports'] for r in prior['records'] if r['tiny_supports'] is not None}
                if set(supports)!=set(expected).intersection(row['codes']) or any(
                        supports[c]['supports']!=expected[c]['support_identity'] or supports[c]['variants']!=expected[c]['variant_identity']
                        for c in supports):
                    raise ValueError('resumed tiny support identities differ from the frozen reference')
            rows = prior['records']
            records.extend(rows)
            timing = dict(prior['timing'],market=R.MARKET,date=row['date'],reused_from=str(path),source_sha256=prior_sha,
                input_seconds=prior['input_seconds'])
            timings.append(timing)
            R.pilot.save(R.ROOT/path.name,dict(prior,reused_from=str(path),source_sha256=prior_sha))
            reused = True
            break
        if reused:
            continue
        read_at = time.perf_counter()
        if R.MARKET=='XSHG':
            _,source,paths,shared = R.read_sse_day(row['date'],clocks=True)
            codes = row['codes']
        else:
            tables,_,source = R.read_szse_day(row['date'])
            codes = R.prepare_szse_native_day(row['date'],tables)
            from algobench.formal_evaluation_specs import load_formal_evaluation_specs
            R.a.common.WINDOW = load_formal_evaluation_specs(
                R.REPO/'因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml').factor_windows['open5m_v1']
            R.a.source.REPLAY = ReplayOptions(runtime['structural_calibration']['replay_options']['version'],True)
            SELECTED = set(row['codes'])
            from algobench.formal_runtime_corrected344 import local_parameter_sources
            source_paths = {v['sha256']:runtime_path.parent/(name+'.json') for name,v in runtime['source_files'].items()}
            with local_parameter_sources(source_paths):
                ENGINE = initialize_engine(runtime_path)
        if source!=row['source']:
            raise ValueError('special-lane source differs from frozen cohort')
        input_seconds = time.perf_counter()-read_at
        R.pilot.PHASE = 'special-lane-'+R.MARKET+'-'+R.DAY
        rows,timing = R.pilot.checked_pool(worker,codes,workers=16)
        R.pilot.save(R.ROOT/f'special-lane-{R.MARKET}-{R.DAY}.json',dict(records=rows,timing=timing,input_seconds=input_seconds,revision=R.a.revision(),
            config_sha256=R.CONFIG_SHA,source=source))
        records.extend(rows);timings.append(dict(market=R.MARKET,date=R.DAY,input_seconds=input_seconds,**timing))
        if R.MARKET=='XSHG':
            R.release_sse_day(paths,shared)
        else:
            R.a.common.TABLES={}; R.a.common.INDICES={}; R.a.common.CLOSURES=None
            del tables
            R.a.reclaim_worker_memory()
    sse = [r for r in records if r['market']=='XSHG']
    if len(sse)!=72 or sum(r['special_positive_gap_edges'] for r in sse)!=0:
        raise ValueError('SSE special-lane positive gap regression failed')
    tiny = [dict(code=r['code'],**r['tiny_supports']) for r in sse if r['tiny_supports'] is not None]
    missing_tiny = sorted({r['code'] for r in TINY['structural_records']}-{r['code'] for r in tiny})
    if missing_tiny:
        R.MARKET = 'XSHG'
        _,_,paths,shared = R.read_sse_day('2026-06-30',clocks=True)
        R.pilot.PHASE = 'special-lane-tiny-supports'
        rows,timing = R.pilot.checked_pool(tiny_worker,missing_tiny,workers=16)
        tiny.extend(dict(code=r['code'],**r['tiny_supports']) for r in rows)
        timings.append(dict(market='XSHG',date=R.DAY,phase='tiny-additional-supports',**timing))
        R.pilot.save(R.ROOT/'tiny-additional-supports.json',dict(records=rows,timing=timing))
        R.release_sse_day(paths,shared)
    if len(tiny)!=5:
        raise ValueError('tiny support inventory differs')
    scored = [r for r in records if r['columns'] is not None]
    if len(scored)!=16 or any(len(r['columns'])!=344 for r in scored):
        raise ValueError('corrected344 comparison stock-day inventory differs')
    changed = []
    for i,column in enumerate(scored[0]['columns']):
        pairs = [(r['columns'][i]['before'],r['columns'][i]['after']) for r in scored]
        differences = [(a,b) for a,b in pairs if not (a==b or np.isnan(a) and np.isnan(b))]
        if differences:
            changed.append(dict(column=column['column'],stock_days=len(differences),
                maximum_absolute_difference=max((abs(a-b) for a,b in differences if np.isfinite(a) and np.isfinite(b)),default=None),
                missingness_changes=sum(np.isfinite(a)!=np.isfinite(b) for a,b in differences)))
    totals = []
    for row in cohort['cohorts']:
        selected = [r for r in records if r['market']==row['market'] and r['date']==row['date']]
        totals.append(dict(market=row['market'],date=row['date'],stocks=len(selected),
            **{name:sum(r[name] for r in selected) for name in ('candidate_edges','special_positive_gap_edges','score_changed_edges')},
            matching_changes={mode:{key:sum(r['matching_changes'][mode][key] for r in selected)
                for key in ('stocks','removed_edges','added_edges','changed_edges')} for mode in ('local_best','mutual_best','global1to1')}))
    result = dict(before_revision=BEFORE,after_revision=R.a.revision(),historical_functions=PROVENANCE,
        config_sha256=R.CONFIG_SHA,cohort_sha256=cohort_sha,tiny_reference_sha256=tiny_sha,
        runtime_sha256=R.CONFIG['szse_reference']['sha256'],totals=totals,
        changed_columns=changed,scored_stock_days=16,columns_per_stock_day=344,timings=timings,
        tiny=tiny,
        doris_queries=0)
    R.pilot.save(R.ROOT/'special-lane-summary.json',result)
    return dict(sse_stock_days=72,szse_scored_stock_days=16,changed_columns=len(changed),tiny_supports_exact=True,doris_queries=0)
