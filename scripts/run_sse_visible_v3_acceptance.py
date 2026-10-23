"""仅wenjie认证缓存上的v3定义验收；不查询、不保存逐订单明细。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import ExitStack
import gzip
import hashlib
import importlib.metadata
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import time
from unittest.mock import patch

import numpy as np
import pandas as pd

import runpy
runpy.run_path(str(Path(__file__).resolve().with_name('_bootstrap.py')))
from algobench.audits.server_inputs import ROOT, OLD, load_raw, sha
from algobench.audits.visibility_reuse import DAY, PARAMETERS, LEGACY
from algobench.audits.visible_factors import read_receipt, save_receipt
from algobench.config import BenchConfig
from algobench.data import events_from_tables
from algobench.formal_engine import load_frozen_gate_bundle
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_panel import _cached_engine
from algobench.historical_baselines import load_hist_baseline_bundle
from algobench.sse_visible_v3 import VisibleV3Policy, public_order_facts, registration_rows
from algobench.sse_visible_v3_parameters import frozen_definition_validation
from algobench.szse_replay import ReplayPlan, ChannelClosureEvidence

TABLES, INDICES = {}, {}
ENGINE = CONFIG = WINDOW = INVENTORY = None
CLOSURES = None
COLUMNS = ()


def closure_evidence(tables):
    """闭合只用窗口内无争议的频道身份；业务输入原封保留。"""
    frames = [frame.loc[pd.to_datetime(frame.data_time).ge(DAY+' 09:30:00')].copy()
              for frame in tables]
    identities = pd.concat([frame[['channel_no','seq']] for frame in frames],ignore_index=True)
    ambiguous = identities.duplicated(['channel_no','seq'],keep=False).to_numpy()
    clean, offset = [], 0
    for frame in frames:
        clean.append(frame.loc[~ambiguous[offset:offset+len(frame)]].copy())
        offset += len(frame)
    evidence = ChannelClosureEvidence.from_tables(*clean,start=DAY+' 09:30:00',cutoff=DAY+' 09:35:00')
    evidence.source_diagnostics.update(witness_rows_excluded_for_duplicate_identity=int(ambiguous.sum()),
        business_input_rows_removed=0, policy='conflicting or repeated identities cannot act as closure witnesses')
    return evidence


def aligned_values(values):
    missing = set(COLUMNS)-set(values)
    if missing:
        raise ValueError('factor output lacks registered columns: '+str(sorted(missing)))
    return np.asarray([values[column] for column in COLUMNS], dtype=float)


def differences(left, right, *, bitwise=False):
    left, right = np.asarray(left, float), np.asarray(right, float)
    equal = ((left.view(np.uint64) == right.view(np.uint64)) | (np.isnan(left) & np.isnan(right))
             if bitwise else np.isclose(left, right, rtol=1e-10, atol=1e-12, equal_nan=True))
    return dict(passed=bool(equal.all()), changed_columns=[column for column, same in zip(COLUMNS, equal) if not same],
                missing_changes=int(np.count_nonzero(np.isfinite(left) != np.isfinite(right))))


def depth_projection(events, facts, plan):
    from algobench.depth_match_panel import project_depth_match_events
    from algobench.depth_match_factors import aggregate_depth_match
    original = project_depth_match_events(events, replay_plan=plan)
    native, native_diag = aggregate_depth_match(original)
    public, public_diag = public_depth_projection(original, events, facts)
    return native, public, dict(native=native_diag, visible=public_diag)


def public_depth_projection(original, events, facts):
    """固定原生盘口证据，重新构造公开 DM 订单投影并归约。"""
    from algobench.depth_match_factors import aggregate_depth_match
    visible = original.copy()
    if len(visible):
        ids = visible.order_key.str.rsplit(':', n=1).str[-1].astype('int64')
        visible = visible.loc[ids.isin(facts.index)].copy()
        ids = visible.order_key.str.rsplit(':', n=1).str[-1].astype('int64')
        selected = facts.reindex(ids)
        visible['Q'] = selected.quantity.to_numpy(np.int64)
        visible['submit_ns'] = pd.to_datetime(selected.first_time).to_numpy(dtype='datetime64[ns]').view('int64')
        valid = visible.A.ge(0).to_numpy()
        initial = selected.initial_quantity.to_numpy(np.int64)
        visible.loc[valid, 'A'] = (initial[valid] > 0).astype(np.int8)
        visible['R2'] = np.where(valid, (initial == visible.D1.to_numpy()+visible.D2.to_numpy())
                                & (visible.D1.to_numpy() > 0) & (visible.D2.to_numpy() > 0)
                                & ~selected.has_add.to_numpy(bool) & selected.complete.to_numpy(bool), -1).astype(np.int8)
        visible['B1'] = (selected.has_add.to_numpy(bool) & (initial == visible.D1.to_numpy())
                         & (visible.D1.to_numpy() > 0)).astype(np.int8)
        visible['E'] = ((initial == visible.D1.to_numpy()) & (initial > 0)
                         & (selected.execution_price.to_numpy() == visible.p1.to_numpy())).astype(np.int8)
        excess = np.zeros(len(visible), np.int8)
        eligible = selected.has_add.to_numpy(bool) & (initial == visible.D1.to_numpy())
        if eligible.any():
            trades = events.loc[events.etype.eq('trade'), ['bid_id', 'ask_id', 'seq']]
            last_trade = pd.concat([trades.groupby(side, sort=False).seq.max()
                for side in ('bid_id', 'ask_id')]).groupby(level=0, sort=False).max().to_dict()
            cancellation = events.loc[events.etype.eq('cancel')]
            cancel_positions = cancellation.groupby('order_id', sort=False).indices
        for position in np.flatnonzero(eligible):
            oid, row = selected.index[position], selected.iloc[position]
            if oid in last_trade and pd.notna(row.initial_end_seq) and last_trade[oid] > row.initial_end_seq:
                continue
            positions = cancel_positions.get(oid)
            if positions is None:
                continue
            cancels = cancellation.iloc[positions]
            cancels = cancels.loc[cancels.seq.ne(row.removed_cancel_seq)]
            if int(cancels.qty.sum()) != int(row.quantity-row.initial_quantity) or cancels.empty:
                continue
            delay = pd.Timestamp(cancels.ts.max())-row.last_initial_time
            excess[position] = int(pd.Timedelta(0) <= delay <= pd.Timedelta(milliseconds=100))
        visible['excess_cancel'] = excess
    public, public_diag = aggregate_depth_match(visible)
    return public, public_diag


def evaluate(events, baselines, plan, *, policy=None, factor_input=None):
    import algobench.formal_engine as module
    import algobench.formal_scorers as scorers
    capture = {'branch_rows': []}
    original = module.build_formal_proxy_bank
    original_context = module.build_order_context_matrix
    original_response = scorers.score_response_factor_bank

    def response_bank(*args, **kwargs):
        sink = kwargs.get('evidence_sink')

        def evidence(fragment):
            if sink is not None:
                sink(fragment)
            table = fragment.table if hasattr(fragment, 'table') else fragment
            frame = table.select(['factor_id','response_order_id','event_branch','action_profile','side_code','score']).to_pandas()
            pure_ids = (policy.pure_ids if policy is not None else
                factor_input.lifecycle.loc[~factor_input.lifecycle.visible_has_add,'order_id']
                if factor_input is not None and factor_input.options.public_order_behavior else ())
            frame['pure'] = frame.response_order_id.isin(pure_ids)
            for keys, group in frame.groupby(['factor_id','event_branch','action_profile','side_code'],sort=False):
                capture['branch_rows'].append(dict(member=keys[0],branch=keys[1],profile=keys[2],side=int(keys[3]),
                    total_score=float(group.score.sum()),pure_score=float(group.loc[group.pure,'score'].sum()),
                    orders=len(group),pure_orders=int(group.pure.sum())))
        kwargs['evidence_sink'] = evidence
        return original_response(*args, **kwargs)

    def contexts(lifecycle, *args, **kwargs):
        capture['lifecycle'] = lifecycle
        return original_context(lifecycle, *args, **kwargs)

    def reduce(**kwargs):
        ids = kwargs['aggregation_context'].order_id
        capture['ids'] = ids.copy()
        capture['scores'] = {name: (value.reindex(ids).to_numpy(float) if hasattr(value, 'reindex') else np.asarray(value, float).copy())
                             for name, value in kwargs['scorer_scores'].items()}
        mechanisms = kwargs['mechanisms']
        capture['union'] = mechanisms.union.copy()
        capture['families'] = mechanisms.family_values.copy()
        return original(**kwargs)

    started, cpu = time.perf_counter(), time.process_time()
    with ExitStack() as stack:
        stack.enter_context(patch.object(module, 'build_formal_proxy_bank', reduce))
        stack.enter_context(patch.object(module, 'build_order_context_matrix', contexts))
        stack.enter_context(patch.object(scorers, 'score_response_factor_bank', response_bank))
        if policy is not None:
            stack.enter_context(policy.activate())
        result = ENGINE.run_stock_day(events, date=DAY, code=str(events.code.iloc[0]),
                                      historical_baselines=baselines, replay_plan=plan,
                                      **(dict(factor_input=factor_input) if factor_input is not None else {}))
    values = result.row.iloc[0].to_dict()
    from algobench.cancel_phase_panel import compute_phase_from_lifecycle
    canonical = (factor_input.events if factor_input is not None else
                 policy.canonical(events) if policy is not None else events)
    for side in ('buy','sell'):
        phase_values, _, _ = compute_phase_from_lifecycle(capture['lifecycle'],canonical,direction=side)
        values.update({name+'__side_'+side:value for name,value in phase_values.items()})
    phases = dict(result.phase_seconds)
    scorers = dict(result.scorer_phase_seconds)
    if result.pair_candidates is not None:
        result.pair_candidates.close()
    return values, capture, dict(wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu,
                                phases=phases, scorers=scorers)


def correlation(a, b):
    valid = np.isfinite(a) & np.isfinite(b)
    if valid.sum() < 2 or np.std(a[valid]) == 0 or np.std(b[valid]) == 0:
        return None
    return float(np.corrcoef(a[valid], b[valid])[0,1])


def compare_union(reference, visible):
    index = pd.Index(reference['ids']).get_indexer(visible['ids'])
    valid = index >= 0
    if not valid.all():
        raise ValueError('公开 union 订单无法与原生订单完整对齐')
    old, new = reference['union'][index[valid]], visible['union'][valid]
    before_families, after_families = reference['families'][index[valid]], visible['families'][valid]
    before_winner = np.where(before_families.max(axis=1)>0.,before_families.argmax(axis=1),-1)
    after_winner = np.where(after_families.max(axis=1)>0.,after_families.argmax(axis=1),-1)
    family_changes = before_winner != after_winner
    from algobench.formal_consensus import FORMAL_SCORER_MEMBER_ORDER, FORMAL_FAMILY_GROUPS
    members = FORMAL_SCORER_MEMBER_ORDER
    from algobench.sse_visible_v3 import EXCLUDED_MEMBERS
    reference_matrix = np.column_stack([reference['scores'][member][index[valid]] for member in members])
    reference_matrix = np.nan_to_num(reference_matrix, nan=0.)
    without = reference_matrix.copy()
    for position, member in enumerate(members):
        if member in EXCLUDED_MEMBERS:
            without[:, position] = 0.
    positive = reference_matrix.max(axis=1) > 0.
    old_member = np.where(positive,reference_matrix.argmax(axis=1),-1)
    reduced_member = np.where(without.max(axis=1)>0.,without.argmax(axis=1),-1)
    family_members = {}
    for family, groups in FORMAL_FAMILY_GROUPS.items():
        names = tuple(name for group in groups for name in group.members)
        before = np.column_stack([reference['scores'][name][index[valid]] for name in names])
        after = np.column_stack([visible['scores'][name][valid] if name not in EXCLUDED_MEMBERS
                                 else np.zeros(int(valid.sum())) for name in names])
        before, after = np.nan_to_num(before,nan=0.), np.nan_to_num(after,nan=0.)
        active = (before.max(axis=1)>0.) | (after.max(axis=1)>0.)
        old_winner = np.where(before.max(axis=1)>0.,before.argmax(axis=1),-1)
        new_winner = np.where(after.max(axis=1)>0.,after.argmax(axis=1),-1)
        excluded = before.copy()
        for position,name in enumerate(names):
            if name in EXCLUDED_MEMBERS:
                excluded[:,position] = 0.
        exclusion_winner = np.where(excluded.max(axis=1)>0.,excluded.argmax(axis=1),-1)
        native_active = before.max(axis=1)>0.
        family_members[family] = dict(eligible=int(active.sum()),changed=int(np.count_nonzero(active & (old_winner!=new_winner))),
            exclusion_eligible=int(native_active.sum()),
            exclusion_changed=int(np.count_nonzero(native_active & (old_winner!=exclusion_winner))))
    return dict(orders=int(valid.sum()), order_correlation=correlation(old, new), family_member_winners=family_members,
        moments=dict(n=len(old),x=float(old.sum()),y=float(new.sum()),xx=float(old@old),yy=float(new@new),xy=float(old@new)),
        family_winner_changed=int(family_changes.sum()),
        family_winner_eligible=int(((before_winner>=0)|(after_winner>=0)).sum()),
        union_changed=int(np.count_nonzero(~np.isclose(old,new,rtol=1e-10,atol=1e-12))),
        exclusion_eligible=int(positive.sum()),
        exclusion_winner_changed=int(np.count_nonzero(positive & (old_member != reduced_member))))


def worker(code):
    started, cpu = time.perf_counter(), time.process_time()
    try:
        raw = [TABLES[table].iloc[INDICES[table].get(code, [])] for table in ('order','trade','cancel')]
        events = events_from_tables(*raw, CONFIG, continuous_only=False, passthrough_vendor_side=True)
        plan = ReplayPlan.from_tables(*raw, day=DAY).with_channel_closures(CLOSURES)
        facts = public_order_facts(plan, raw[1])
        baselines = load_hist_baseline_bundle(ENGINE.config.output_root, date=DAY, code=code,
            window_spec=WINDOW, required_kinds=ENGINE.historical_baseline_kinds)
        native_depth, visible_depth, depth_diag = depth_projection(events, facts, plan)
        import algobench.formal_engine as module
        original_replay = module.build_formal_event_replay
        cached_replay = []

        def replay(*args, **kwargs):
            if not cached_replay:
                cached_replay.append(original_replay(*args, **kwargs))
            return cached_replay[0]

        phases, outputs, audits, union = {}, {}, {}, {}
        from szse_factor_reuse import matching_reuse
        with patch.object(module, 'build_formal_event_replay', replay), matching_reuse() as matching:
            values, original_capture, phases['original'] = evaluate(events, baselines, plan)
            outputs['original'] = aligned_values({**values, **native_depth}).tolist()
            shared_scores = {}
            for variant in ('px','act'):
                policy = VisibleV3Policy(facts, variant=variant, shared_scores=shared_scores)
                values, capture, phases[variant] = evaluate(events, baselines, plan, policy=policy)
                actual = aligned_values({**values, **visible_depth})
                outputs[variant] = actual.tolist()
                union[variant] = compare_union(original_capture, capture)
                checks = {}
                for scenario, placeholder in (('masked',(np.nan,'HIDDEN')), ('placeholder_a',(0.,'M')),
                                               ('placeholder_b',(-987654321.,'UNPUBLISHED'))):
                    masked = VisibleV3Policy(facts, variant=variant, placeholder=placeholder)
                    changed, _, phases[variant+'_'+scenario] = evaluate(events, baselines, plan, policy=masked)
                    checks[scenario] = differences(actual, aligned_values({**changed, **visible_depth}))
                checks['branch_statistics'] = dict(policy.branch_statistics)
                checks['shared_members_reused'] = sorted(policy.reused_members)
                audits[variant] = checks
                checks['winning_branch_contributions'] = capture['branch_rows']
            # M没有原限价；E2只替换实际存在的正限价，不把0编码当经济价格。
            kinds = raw[0].ord_type.map(lambda value: value.decode('ascii') if isinstance(value,bytes) else str(value))
            limits = raw[0].loc[kinds.eq('L') & raw[0].price.gt(0)]
            prices = dict(zip(limits.order_id.astype(int), np.rint(limits.price.to_numpy(float)*10000.)))
            true_prices = {int(oid): float(prices.get(int(oid), row.execution_price))
                           for oid, row in facts.loc[~facts.has_add].iterrows()}
            truth_policy = VisibleV3Policy(facts, variant='px', true_prices=true_prices)
            values, _, phases['px_true_limit'] = evaluate(events, baselines, plan, policy=truth_policy)
            outputs['px_true_limit'] = aligned_values({**values, **visible_depth}).tolist()
            values, _, phases['original_after'] = evaluate(events, baselines, plan)
            default_check = differences(outputs['original'], aligned_values({**values, **native_depth}), bitwise=True)
        replay_frame = cached_replay[0].event_prestate
        state_columns = [name for name in replay_frame if name.startswith(('best_','bid_','ask_'))]
        state_hash = hashlib.sha256(pd.util.hash_pandas_object(
            replay_frame[state_columns].astype(str), index=True).to_numpy().tobytes()).hexdigest()
        passed = default_check['passed'] and all(checks[name]['passed']
            for checks in audits.values() for name in ('masked','placeholder_a','placeholder_b'))
        result = dict(code=code, board='chinext' if code.startswith('3') else 'main',
            status='passed' if passed else 'failed_invariance', values=outputs, audits=audits,
            default_regression=default_check, union=union, phases=phases,
            replay_state_sha256=state_hash, replay_count=1, source_orders=len(raw[0]),
            visible_orders=len(facts), pure_orders=len(true_prices),
            E2_pure_with_native_limit=sum(oid in prices for oid in true_prices),
            E2_without_native_limit=sum(oid not in prices for oid in true_prices),
            depth=depth_diag, matching_reuse=dict(matching))
    except Exception as error:
        import traceback
        result = dict(code=code, status='unavailable', error_type=type(error).__name__, error=str(error),
                      traceback=traceback.format_exc())
    result.update(wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu)
    print(json.dumps({key: result[key] for key in ('code','status','wall_seconds','cpu_seconds')}, ensure_ascii=False), flush=True)
    return result


def prepare(codes=None):
    global ENGINE, CONFIG, WINDOW, INVENTORY, COLUMNS, CLOSURES
    import pyarrow as pa
    import snapshot.bounded_page_io as bounded

    def forbidden(*args, **kwargs):
        raise RuntimeError('v3 acceptance prohibits new Doris queries')
    bounded._read_one = forbidden
    pa.set_cpu_count(1)
    INVENTORY = pd.read_csv(ROOT/'reports/2026-10/2026-10-20-sse-factor-logic-tiers-v2-columns.csv')
    COLUMNS = tuple(INVENTORY.loc[~INVENTORY.logical_factor.isin(['dm03','dm04']), 'column'])
    sample = read_receipt(Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-factor-contract-20261016/G0-sample.json.gz'))
    if sample['status'] != 'passed':
        raise ValueError('certified input receipt has not passed')
    sources = {}
    for table in ('order','trade','cancel'):
        manifest = OLD/'szse-input'/f'{table}-complete.json'
        if not manifest.exists():
            raise FileNotFoundError('STOP_CERTIFIED_CACHE_MISSING: '+str(manifest))
        identity = sha(manifest)
        if identity != sample['sources'][table]['sha256']:
            raise ValueError('certified manifest identity differs: '+table)
        TABLES[table] = load_raw(manifest.parent, table, codes=set(codes) if codes else None)
        INDICES[table] = TABLES[table].groupby('code', sort=False).indices
        sources[table] = dict(path=str(manifest), sha256=identity, rows=len(TABLES[table]))
    CLOSURES = closure_evidence([TABLES[name] for name in ('order','trade','cancel')])
    return initialize_engine(sources)


def prepare_cached_day(day, root):
    """验证明确日期的既存三表，复用冻结引擎作跨日敏感性检查。"""
    global DAY, CLOSURES
    DAY = str(day)
    root = Path(root)
    import pyarrow as pa
    pa.set_cpu_count(1)
    import snapshot.bounded_page_io as bounded
    def forbidden(*args, **kwargs):
        raise RuntimeError('cached cross-day acceptance prohibits new Doris queries')
    bounded._read_one = forbidden
    sources = {}
    for table in ('order','trade','cancel'):
        manifest = root/(table+'-complete.json')
        document = json.loads(manifest.read_text())
        if document.get('date') != DAY or document.get('market') != 'XSHE':
            raise ValueError('cross-day manifest date/exchange differs: '+str(manifest))
        TABLES[table] = load_raw(root,table)
        dates = pd.to_datetime(TABLES[table].data_time).dt.strftime('%Y-%m-%d')
        if not dates.eq(DAY).all():
            raise ValueError('cross-day source contains another date')
        INDICES[table] = TABLES[table].groupby('code',sort=False).indices
        sources[table] = dict(path=str(manifest),sha256=sha(manifest),rows=len(TABLES[table]),
            files=[{k:item[k] for k in ('path','sha256','bytes')} for item in document['files']])
    CLOSURES = closure_evidence([TABLES[name] for name in ('order','trade','cancel')])
    return initialize_engine(sources)


def initialize_engine(sources):
    """固定注册列、R19 与正式窗口；输入来源由调用方完成验证。"""
    global ENGINE, CONFIG, WINDOW, INVENTORY, COLUMNS
    INVENTORY = pd.read_csv(ROOT/'reports/2026-10/2026-10-20-sse-factor-logic-tiers-v2-columns.csv')
    COLUMNS = tuple(INVENTORY.loc[~INVENTORY.logical_factor.isin(['dm03','dm04']), 'column'])
    CONFIG = BenchConfig(raw={'runtime':{'price_scale':10000}}, path=Path(__file__),
        output_root=LEGACY/f'orig-{DAY}', lowlat_src=ROOT/'因子/lowlat/src',
        snapshot_src=ROOT/'lv2_snapshot_workspace/src', config_hash='sse-visible-v3-certified')
    WINDOW = load_formal_evaluation_specs(ROOT/'因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml').factor_windows['open5m_v1']
    with frozen_definition_validation(PARAMETERS) as compatibility:
        gate = load_frozen_gate_bundle(PARAMETERS, window_spec=WINDOW)
        ENGINE = _cached_engine(str(CONFIG.output_root), str(ROOT/'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml'),
            str(PARAMETERS), 'evaluation','sufficient','stream','fused','optimized',WINDOW,False,
            gate.gate.pair_horizon_seconds,gate.gate.event_horizon,gate.gate.quantity_gate_fraction,
            gate.gate.limit_price_gate_ticks,gate.gate.response_lookback_seconds,gate.bundle_sha256)
    identity = dict(sources=sources, parameter_path=str(PARAMETERS), parameter_sha256=sha(PARAMETERS),
        packages={name:importlib.metadata.version(name) for name in ('numpy','pandas','pyarrow','numba','llvmlite')},
        python=os.sys.executable, replay=ENGINE.config.replay_options.metadata(), frozen_definition_compatibility=compatibility,
        code_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(), columns=COLUMNS,
        closure_evidence=CLOSURES.source_diagnostics)
    return identity


def sample_codes(available):
    timing = pd.read_csv(ROOT/'reports/2026-10/2026-10-17-sse-g1-overnight-evidence/timing13.csv',dtype={'code':str})
    activity = pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-factor-error-evidence/Z-stock-day-counts.csv',dtype={'code':str})
    selected = [code for code in timing.code if code in available]
    for code in ('000725','300750','000001','302132'):
        if code in available and code not in selected:
            selected.append(code)
    ranked = activity.loc[activity.code.isin(available)].sort_values(['N','code'])
    for positions in np.array_split(np.arange(len(ranked)),13):
        if len(positions):
            candidate = str(ranked.iloc[positions[len(positions)//2]].code)
            if candidate not in selected:
                selected.append(candidate)
    for position in np.linspace(0, len(ranked)-1, min(len(ranked),60),dtype=int):
        candidate = str(ranked.iloc[position].code)
        if len(selected) >= 30:
            break
        if candidate not in selected:
            selected.append(candidate)
    return selected[:30]


def estimate_full(records, available, read_seconds, workers):
    activity = pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-factor-error-evidence/Z-stock-day-counts.csv',dtype={'code':str})
    ranked = activity.loc[activity.code.isin(available)].sort_values(['N','code'])
    mapping, strata = {}, []
    for number, positions in enumerate(np.array_split(np.arange(len(ranked)),13),1):
        codes = set(ranked.iloc[positions].code)
        mapping.update({code:number for code in codes})
        sample = [record for record in records if record['code'] in codes and record['status']=='passed']
        costs = [record['cpu_seconds'] for record in sample]
        strata.append(dict(stratum=number,population=len(codes),sample_codes=[record['code'] for record in sample],
            mean_cpu_seconds=float(np.mean(costs)) if costs else None,
            maximum_cpu_seconds=max(costs) if costs else None))
    for record in records:
        record['stratum'] = mapping.get(record['code'])
    complete = all(row['mean_cpu_seconds'] is not None for row in strata if row['population'])
    if not complete:
        return None, None, strata
    mean = read_seconds+sum(row['population']*row['mean_cpu_seconds'] for row in strata if row['population'])/workers
    conservative = read_seconds+sum(row['population']*row['maximum_cpu_seconds'] for row in strata if row['population'])/workers
    return mean, conservative, strata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--scope',choices=('pilot','full'),default='pilot')
    parser.add_argument('--workers',type=int,choices=(4,8,16),default=16)
    parser.add_argument('--codes',nargs='+')
    parser.add_argument('--pilot',type=Path)
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('v3 business execution requires wenjie')
    begin = time.perf_counter()
    identity = prepare(args.codes)
    read_seconds = time.perf_counter()-begin
    available = sorted(code for code in INDICES['order'] if str(code).startswith(('00','30')))
    codes = args.codes or (sample_codes(set(available)) if args.scope == 'pilot' else available)
    if args.scope == 'full':
        if args.pilot is None:
            parser.error('full execution requires a pilot receipt')
        pilot = read_receipt(args.pilot)
        if (pilot['status'] != 'passed' or pilot['tested_stocks'] < 30
                or pilot['estimated_full_seconds'] is None or pilot['estimated_full_seconds'] > 3600.):
            raise ValueError('STOP_SPEED_GATE: pilot has not passed one-hour admission')
    warmup_started = time.perf_counter()
    warmup = worker(codes[0])
    warmup_seconds = time.perf_counter()-warmup_started
    if warmup['status'] != 'passed':
        save_receipt(args.output,dict(status='needs_repair',identity=identity,records=[warmup]))
        return 2
    compute = time.perf_counter()
    records = []
    with ProcessPoolExecutor(max_workers=args.workers,mp_context=multiprocessing.get_context('fork')) as pool:
        futures = [pool.submit(worker,code) for code in codes]
        for future in as_completed(futures):
            records.append(future.result())
    wall = time.perf_counter()-compute
    cpu = sum(record['cpu_seconds'] for record in records)
    estimate, conservative, strata = estimate_full(records, set(available), read_seconds+warmup_seconds, 16)
    projection_qualified = not args.codes and len(records) >= 30
    if not projection_qualified:
        estimate = conservative = None
    passed = all(record['status']=='passed' for record in records)
    result = dict(schema='sse-visible-v3-acceptance-v1', date=DAY, scope=args.scope,
        status='passed' if passed else 'needs_repair', identity=identity, sources=identity['sources'],
        workers=args.workers, available_stocks=len(available), tested_stocks=len(records),
        read_seconds=read_seconds, compute_seconds=wall, cpu_seconds=cpu,
        warmup_seconds=warmup_seconds, warmup_cpu_seconds=warmup['cpu_seconds'], estimated_full_workers=16,
        projection_qualified=projection_qualified,
        average_cores=cpu/wall, throughput=len(records)/wall, estimated_full_seconds=estimate,
        conservative_full_seconds=conservative, timing_strata=strata,
        new_queries=0, persisted_order_rows=0, records=sorted(records,key=lambda row:row['code']))
    save_receipt(args.output, result)
    registry = pd.DataFrame(registration_rows(INVENTORY))
    registry.to_csv(args.output.with_suffix('.registration.csv'), index=False)
    print(json.dumps({key:result[key] for key in ('status','tested_stocks','compute_seconds','cpu_seconds','average_cores','estimated_full_seconds')},ensure_ascii=False),flush=True)
    return 0 if passed else 2


if __name__ == '__main__':
    raise SystemExit(main())
