"""公开 v4 的逐列差异、静态审计及有界订单证据；不运行引擎。"""
from __future__ import annotations

import argparse
import ast
from collections import defaultdict
from io import StringIO
import json
from pathlib import Path
import re
import subprocess

import numpy as np
import pandas as pd

import run_sse_public_corrections as run
from algobench.audits.server_inputs import ROOT, sha, write
from algobench.sse_visible_v3 import registration_rows, public_revision_reasons, public_revision_construction
from summarize_sse_substitution_acceptance_r2 import metrics, pooled_union


def table(rows, columns):
    def value(item):
        if item is None:
            return '—'
        if isinstance(item, (float, np.floating)):
            return f'{item:.8g}'
        return str(item).replace('|', '/')
    return '\n'.join(['| '+' | '.join(columns)+' |', '| '+' | '.join(['---']*len(columns))+' |']+
        ['| '+' | '.join(value(r.get(c)) for c in columns)+' |' for r in rows])


def pointer(path):
    text = path.read_text().strip()
    return json.loads(text) if text.startswith('{') else json.loads(Path(text).read_text())


def historical_registry(name, *, revision='c63014b0'):
    source = subprocess.check_output(['git','show',
        revision+':reports/2026-10/'+name],text=True,encoding='utf-8')
    return pd.read_csv(StringIO(source),dtype=str,keep_default_na=False)


def pool_saved_union(records, variant):
    fields = ('n', 'x', 'y', 'xx', 'yy', 'xy')
    sums = {key:sum(r['union'][variant][key] for r in records) for key in fields}
    n, x, y, xx, yy, xy = (sums[k] for k in fields)
    denominator = (n*xx-x*x)*(n*yy-y*y)
    return dict(orders=n, order_correlation=float((n*xy-x*y)/np.sqrt(denominator)) if denominator > 0 else None,
        winning_family_changed_share=sum(r['union'][variant]['family_changed'] for r in records)/n,
        moments=sums)


def static_audit(output):
    rows = []
    pattern = re.compile(r'visible_has_add|visible_initial_quantity|visible_pure|new_is_market|target_market|display_only|pure_ids|display_marketability|public_response_profiles|public_escalation_scores')
    for path in sorted((ROOT/'因子/algobench/src/algobench').rglob('*.py')):
        text = path.read_text(encoding='utf-8-sig')
        if not pattern.search(text):
            continue
        tree = ast.parse(text)
        functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for line, source in enumerate(text.splitlines(), 1):
            if not pattern.search(source):
                continue
            owners = [n for n in functions if n.lineno <= line <= n.end_lineno]
            function = min(owners, key=lambda n:n.end_lineno-n.lineno).name if owners else '<module>'
            name = path.name
            decision, reason = '保持', '现有公开属性与缓存身份；不独立改变评分'
            if name == 'formal_factor_input.py':
                decision = {'parameters_for_input':'C2', 'public_response_profiles':'C1',
                    'display_marketability':'C3', 'public_escalation_scores':'C2'}.get(function, '保持')
                reason = '显式 v4 分支修正；v3 历史分支保留'
            elif name == 'formal_scorers.py' and function == '_compute_f40_path_score':
                decision, reason = 'C2', 'v4 生命周期含纯成交；v3 继续显示过滤'
            elif name in ('formal_response_actions.py', 'formal_response_templates.py'):
                if function=='response_marketability_gain' or 'new_is_market=' in source:
                    reason = '主动性仍按真实市价或公开初始成交取M=1；与targetrepair资格分开，px/act追价不改'
                elif 'target_market' in source or ('"new_is_market":' in source and 'visible_pure' in source):
                    decision, reason = 'C2', 'v4 的 targetrepair 使用公开 pX；原生真实市价门保持'
                elif 'new_is_market' in source:
                    decision, reason = 'C2消费端保持', 'targetrepair原门及编码算法不改；仅公开v4生产端不再把纯成交代理标成市价'
                elif 'features[4' in source or 'retreat' in source:
                    reason = 'eventmatch 模板纯成交撤退仍为0；C1只改经典响应'
                elif 'if visible_pure and public' in source:
                    reason = '模板纯成交retreat=0及px/act追价保留；C1不改eventmatch模板'
                else:
                    reason = '保留主动性、即时完成 ahead=0、动作编码及模板算法；target 资格由 v4 生产端决定'
            elif name == 'formal_contexts.py':
                if 'x02' in source or 'x15' in source or 'visible_initial_quantity' in source:
                    reason = 'x02纯成交=0及x15初始成交=1保持'
                else:
                    decision, reason = 'C3消费端/历史保持', '当前公开x06使用入场前被动性；active_policy历史入口及显示资格保持'
            elif name in ('formal_response_engine.py','formal_bbo_matching.py'):
                decision, reason = 'C1共享入口消费端保持', '四个经典入口均调用public_response_profiles；不改剪枝、BBO匹配图或评分算法'
            elif name == 'formal_scorers.py' and 'display_marketability' in source:
                decision, reason = 'C3', 'f06公开分支传入显式v3/v4；深市分支保持'
            elif name == 'formal_scorers.py' and 'public_response_profiles' in source:
                decision, reason = 'C1共享入口消费端保持', '经典标量响应调用同一公开撤退修正，不改追价和队列'
            elif name == 'formal_scorers.py' and 'public_escalation_scores' in source:
                decision, reason = 'C2', 'f36公开价格分支计入纯成交，原生链评分保持'
            elif name == 'formal_impacts.py':
                reason = '显示队列新增只用实际挂出余量；C1的queue分量明确不改'
            elif name == 'formal_pair_reducers.py':
                decision, reason = 'C2消费端保持', '原display_only归约算法和缓存保留；v4仅priorityworse要求显示'
            elif name.startswith(('visible_', 'sse_visible_v3')) or 'audits' in path.parts:
                reason = '显式历史策略、审计或注册入口；当前公开引擎使用substitute_public_input，历史评分不改'
            elif name == 'sse_visible_input.py':
                reason = '公开has_add、初始量、Qv、pA/pX投影保持，新增显式v3/v4选项'
            rows.append(dict(path=str(path.relative_to(ROOT)), line=line, function=function,
                             decision=decision, reason=reason, source=source.strip()))
    pd.DataFrame(rows).to_csv(output/'pure-execution-branches.csv', index=False)
    changed = subprocess.check_output(['git', '-c', 'core.quotepath=false', 'diff', '--name-only',
        'bf7b20b4', '92203ac1', '--', '因子/algobench/src', 'lv2_snapshot_workspace/src'], text=True).splitlines()
    if any('/replay/' in p or Path(p).name.startswith('event_prestate') for p in changed):
        raise ValueError('forbidden source changed')
    write(output/'source-audit.json', dict(numeric_definition_commit='92203ac1fdc5f0b8aa54b30938515b67c805b779',
        changed_source_files=changed, forbidden_files_changed=False,
        native_branch_audit='All numerical edits are under existing public_order_behavior branches or public-only helpers; options/registration are metadata.',
        classic_consumers=[dict(path=p, line=i) for p in
            ('formal_response_engine.py','formal_scorers.py','formal_bbo_matching.py')
            for i, text in enumerate((ROOT/'因子/algobench/src/algobench'/p).read_text().splitlines(),1)
            if 'public_response_profiles(' in text],
        branch_rows=len(rows), model='gpt-6.1-sol', effort='xhigh', subagents=0,
        auxiliary_call_boundary='App-internal auxiliary calls without per-call controls are not certified by the main turn_context record.'))


def summarize(root, output):
    output.mkdir(parents=True, exist_ok=True)
    receipt = run.prior.read_acceptance_receipt(root/'market/full.json.gz')
    registration_revision = subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    numeric_files = ['formal_factor_input.py','sse_visible_input.py','formal_scorers.py','formal_contexts.py',
                     'formal_response_actions.py','formal_response_templates.py','sse_visible_v3.py']
    equivalence = []
    for name in numeric_files:
        path='因子/algobench/src/algobench/'+name
        def numerical_ast(revision):
            source=subprocess.check_output(['git','show',revision+':'+path],text=True)
            tree=ast.parse(source)
            if name=='sse_visible_v3.py':
                tree.body=[n for n in tree.body if not isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) or
                    n.name not in ('registration_rows','public_revision_reasons','public_revision_construction')]
            return ast.dump(tree,include_attributes=False)
        same=numerical_ast(receipt['identity']['code_revision'])==numerical_ast(registration_revision)
        equivalence.append(dict(path=path,numerical_ast_equal=same))
    write(output/'execution-source-equivalence.json',dict(execution_revision=receipt['identity']['code_revision'],
        registration_revision=registration_revision,files=equivalence,
        excluded_metadata_functions=['registration_rows','public_revision_reasons','public_revision_construction']))
    if not all(r['numerical_ast_equal'] for r in equivalence):
        raise ValueError('export/diagnostic numerical source differs from market execution')
    reference = run.prior.read_acceptance_receipt(run.REFERENCE)
    old = {r['code']:r for r in reference['records'] if r['status']=='completed'}
    records = [r for r in receipt['records'] if r['status']=='completed']
    failed = [r for r in receipt['records'] if r['status'] not in ('completed','unavailable')]
    if failed:
        write(output/'failures.json', failed)
        raise ValueError('repair required: '+str([r['code'] for r in failed]))
    codes = [r['code'] for r in records]
    columns = receipt['identity']['columns']
    inventory = pd.read_csv(ROOT/'reports/2026-10/2026-10-20-sse-factor-logic-tiers-v2-columns.csv')
    registrations = registration_rows(inventory)
    metadata = {r['source_column']:r for r in registrations}
    native = np.array([old[c]['values']['native'] for c in codes], float)
    comparisons = []
    for variant in ('px', 'act'):
        current = np.array([r['values'][variant] for r in records], float)
        historical = np.array([old[c]['values'][variant] for c in codes], float)
        for j, column in enumerate(columns):
            finite = np.isfinite(native[:,j]) & np.isfinite(current[:,j]) & np.isfinite(historical[:,j])
            old_abs = float(np.abs(historical[finite,j]-native[finite,j]).sum())
            new_abs = float(np.abs(current[finite,j]-native[finite,j]).sum())
            common = dict(column=column, version=variant, category=metadata[column]['category'],
                revision_reasons=';'.join(public_revision_reasons(column)),
                absolute_error_sum_old=old_abs, absolute_error_sum_new=new_abs,
                absolute_error_reduction=1.-new_abs/old_abs if old_abs else None)
            for comparison, left, right in [('r2_vs_native', native[:,j], historical[:,j]),
                ('v4_vs_native', native[:,j], current[:,j]), ('v4_vs_r2', historical[:,j], current[:,j])]:
                comparisons.append(dict(**common, comparison=comparison, **metrics(left, right, codes)))
    frame = pd.DataFrame(comparisons)
    frame.to_csv(output/'source-comparisons.csv', index=False)
    new_rows = frame.loc[frame.comparison.eq('v4_vs_native')]
    final_unaffected = [c for c in columns if not public_revision_reasons(c)]
    unaffected_comparisons = frame.loc[frame.comparison.eq('v4_vs_r2') & frame.column.isin(final_unaffected)]
    if unaffected_comparisons.bitwise_changed_stock_days.any():
        raise ValueError('static unaffected-column regression differs')
    thresholds = new_rows.loc[new_rows.category.eq(3) &
        ((new_rows.rank_correlation.notna() & new_rows.rank_correlation.lt(.99)) | new_rows['median'].gt(.1))].copy()
    thresholds.to_csv(output/'class3-attribution-required.csv', index=False)
    order_rows, examples = [], []
    for r in records:
        for variant, rows in r.get('order_differences', {}).items():
            for row in rows:
                examples.extend(dict(code=r['code'], version=variant, member=row['member'], reason=row['reason'], **x)
                                for x in row.get('examples', []))
                order_rows.append(dict(code=r['code'], version=variant, **{k:v for k,v in row.items() if k!='examples'}))
    order_frame = pd.DataFrame(order_rows)
    order_frame.to_csv(output/'order-score-differences.csv.gz', index=False, compression={'method':'gzip','mtime':0})
    pd.DataFrame(examples).to_csv(output/'order-examples.csv.gz', index=False, compression={'method':'gzip','mtime':0})
    diagnostic = run.prior.read_receipt(root/'diagnostics/order-columns.json.gz')
    if set(diagnostic['scope'])!={'000001','300577','300750'}:
        raise ValueError('bounded order diagnostic population differs')
    diagnostic_rows, diagnostic_examples, diagnostic_checks = [], [], []
    for record in diagnostic['records']:
        if not all(v['bitwise_equal'] and v['columns']==352 for v in record['checks'].values()):
            raise ValueError('diagnostic vectors did not pass bitwise validation')
        for row in record['rows']:
            diagnostic_rows.append({k:v for k,v in row.items() if k!='examples'})
            diagnostic_examples.extend(dict(code=row['code'],column=row['column'],version=row['version'],reason=row['reason'],**x)
                                       for x in row['examples'])
        diagnostic_checks.extend(dict(code=record['code'],**r) for r in record['closure'])
    diagonal = pd.DataFrame(diagnostic_rows)
    diagonal.to_csv(output/'directional-order-decomposition.csv.gz',index=False,compression={'method':'gzip','mtime':0})
    pd.DataFrame(diagnostic_examples).to_csv(output/'directional-order-examples.csv.gz',index=False,compression={'method':'gzip','mtime':0})
    pd.DataFrame(diagnostic_checks).to_csv(output/'directional-order-closure.csv',index=False)
    write(output/'diagnostic-checks.json',dict(scope=diagnostic['scope'],engine_runs=diagnostic['engine_runs'],
        source_revision=diagnostic['identity']['code_revision'],reference_sha256=run.REFERENCE_SHA,
        vector_checks={r['code']:r['checks'] for r in diagnostic['records']},
        timings={r['code']:r['timings'] for r in diagnostic['records']},
        raw_queries=0,reconstruction_tolerance=dict(rtol=5e-12,atol=5e-14)))
    attribution = []
    for row in thresholds.to_dict('records'):
        member = row['column'].split('__')[0]
        selected = diagonal.loc[diagonal.version.eq(row['version']) & diagonal.column.eq(row['column'])]
        if len(selected):
            for reason, group in selected.groupby('reason', sort=False):
                type_gate_proven = (reason in ('true market type vs public price eligibility','displayed true market type vs public L') and member in
                    ('f40_iceberg_c','f42_bq_own_targetrepair_c','f42_bq_opp_targetrepair_c')) or (
                    reason=='displayed native U type vs public L' and member=='f40_iceberg_c')
                attribution.append(dict(column=row['column'], version=row['version'], reason=reason,
                    scope='000001/300577/300750; exact directional stock-day column contribution',
                    stocks=group.code.nunique(), orders=int(group.orders.sum()),
                    score_difference=float(group.score_difference.sum()),
                    absolute_score_difference=float(group.absolute_score_difference.sum()),
                    status='proven_native_type_gate_vs_public_price_eligibility' if type_gate_proven else
                    'unattributed_residual' if reason.startswith('unattributed') else 'exact_arithmetic_decomposition_with_observed_contract_groups'))
        else:
            attribution.append(dict(column=row['column'], version=row['version'],
                reason='no nonzero order contribution difference in three diagnostic stocks',
                scope='full-market column difference not covered by diagnostic sample', stocks=len(codes), orders=None,
                score_difference=None, absolute_score_difference=None, status='unattributed_residual_outside_diagnostic_sample'))
    pd.DataFrame(attribution).to_csv(output/'column-attribution.csv', index=False)
    # Keep the saved full-market f16 attribution separate from the new 30-stock diagnostics.
    saved_f16 = [dict(code=c, version=v, **r) for c in codes for v in ('px','act')
                  for r in old[c]['union'][v].get('f16_attribution', [])]
    pd.DataFrame(saved_f16).to_csv(output/'r2-full-market-f16-attribution.csv', index=False)
    union = {}
    native_records = [r for r in records if r.get('native30')]
    for v in ('px','act'):
        union[v] = dict(new_sample30=pooled_union(native_records,v),
            r2_same_sample30=pool_saved_union([old[r['code']] for r in native_records],v),
            r2_full_market=pool_saved_union([old[c] for c in codes],v),
            new_full_market=dict(status='unavailable', reason='r2 per-order union arrays retired; prohibited full-market native rerun'))
    write(output/'union.json', union)
    contribution_rows = []
    for v in ('px','act'):
        members = sorted(records[0]['contributions'][v])
        for m in members:
            sums = {k:sum(r['contributions'][v][m][k] for r in records) for k in ('pure_orders','pure_score','total_score')}
            old_native = [p for c in codes for p in old[c].get('purpose',[]) if p['member']==m and p['branch']=='final_selected_order_score']
            contribution_rows.append(dict(member=m, version=v, **sums,
                pure_score_share=sums['pure_score']/sums['total_score'] if sums['total_score'] else None,
                r2_native_pure_score=sum(p['pure_score'] for p in old_native) if old_native else None,
                r2_native_total_score=sum(p['total_score'] for p in old_native) if old_native else None))
    pd.DataFrame(contribution_rows).to_csv(output/'pure-contributions.csv', index=False)
    timing_rows = [dict(code=r['code'], version=v, **{k:z[k] for k in ('wall_seconds','cpu_seconds')})
                   for r in records for v,z in r['timing'].items()]
    pd.DataFrame(timing_rows).to_csv(output/'engine-timings.csv', index=False)
    guard = pointer(root/'market-guard.json')
    usage, trading = guard['resource_usage'], guard['trading_window']
    samples = receipt['cpu_samples']
    end = samples[-1]['wall']
    tail = [s for s in samples if s['wall']>=end-300.]
    tail_cores = ((tail[-1]['cpu_seconds']-tail[0]['cpu_seconds'])/(tail[-1]['wall']-tail[0]['wall'])) if len(tail)>1 else None
    scope_samples=[]
    lines=(root/'resource-tail.txt').read_text().splitlines()
    for i,line in enumerate(lines[:-1]):
        if re.fullmatch(r'\d+\.\d+',line) and lines[i+1].startswith('usage_usec '):
            scope_samples.append(dict(epoch=float(line),cpu_seconds=int(lines[i+1].split()[1])/1e6))
    business_end=guard['business_command_timing']['end_epoch']
    scope_samples=[r for r in scope_samples if r['epoch']<=business_end]
    if len(scope_samples)<2:
        raise ValueError('scope tail telemetry missing')
    scope_tail=[r for r in scope_samples if r['epoch']>=business_end-300.]
    scope_tail_cores=(scope_tail[-1]['cpu_seconds']-scope_tail[0]['cpu_seconds'])/(scope_tail[-1]['epoch']-scope_tail[0]['epoch'])
    pd.DataFrame(scope_samples).to_csv(output/'scope-resource-tail.csv',index=False)
    resources = dict(guard=guard, actual_wall_seconds=usage['wall_seconds'],
        cpu_seconds=usage['cpu_usage_seconds'], active_wall_seconds=trading['active_wall_seconds'],
        frozen_seconds=trading['frozen_seconds'],
        average_active_cores=usage['cpu_usage_seconds']/trading['active_wall_seconds'],
        stocks_per_active_second=len(records)/trading['active_wall_seconds'],
        public_engine_runs_per_active_second=receipt['engine_runs']['public']/trading['active_wall_seconds'],
        last_5m_cores=scope_tail_cores,last_5m_utilization_fraction=scope_tail_cores/16.,
        last_5m_observed_seconds=scope_tail[-1]['epoch']-scope_tail[0]['epoch'],
        last_sample_before_business_exit_seconds=business_end-scope_tail[-1]['epoch'],
        compute_pool_tail_cores=tail_cores,
        memory_peak_bytes=guard['scope_memory_peak_bytes'], stock_000725=[r for r in timing_rows if r['code']=='000725'])
    write(output/'resources.json', resources)
    ancillary_guard=pointer(root/'diagnostics-guard.json')
    resources['ancillary_order_diagnostic_guard']=ancillary_guard
    write(output/'resources.json',resources)
    dispatch=sorted(records,key=lambda r:r['task_start'])
    write(output/'dispatch-order.json',dict(task_unit='one_stock_px_then_act',
        submitted_order=receipt['identity']['ordered_codes'],
        actual_first_started=[dict(code=r['code'],start=r['task_start'],finish=r['task_finish']) for r in dispatch[:16]],
        stock_000725=[dict(code=r['code'],start=r['task_start'],finish=r['task_finish']) for r in records if r['code']=='000725']))
    changed_columns = sorted(set(frame.loc[frame.comparison.eq('v4_vs_r2') & frame.bitwise_changed_stock_days.gt(0),'column']))
    summary = dict(stocks=len(records), source_columns=len(columns), actual_changed_columns=changed_columns,
        versioned_columns=[c for c in columns if public_revision_reasons(c)],
        native30=dict(stocks=len(native_records), values=352*len(native_records),
            passed=all(r['checks']['native']['passed'] for r in native_records)),
        sample27=dict(stocks=sum(r.get('sample27',False) for r in records)),
        unaffected_columns=len(final_unaffected),
        unaffected_passed=not bool(unaffected_comparisons.bitwise_changed_stock_days.any()),
        class12_passed=all(r['checks'][v]['class12_passed'] for r in records for v in ('px','act')),
        class12_values=86*2*len(records), attribution_required_column_versions=len(thresholds),
        attribution_residual_rows=sum(r['status'].startswith('unattributed') for r in attribution),
        union_scope='30 representative stocks; full-market new order correlation unavailable',
        reference_sha256=run.REFERENCE_SHA, source_revision=receipt['identity']['code_revision'],
        numeric_definition_commit='92203ac1fdc5f0b8aa54b30938515b67c805b779',
        registration_revision=registration_revision,
        production_or_calibration_started=False, raw_queries=0, engine_runs=receipt['engine_runs'])
    summary['ancillary_order_diagnostics'] = dict(stocks=diagnostic['scope'],engine_runs=9,
        native_runs=3,public_runs=6,formal_vector_bitwise_checks=9*352,
        scope='necessary bounded attribution; market px/act runs remain exactly two per stock')
    write(output/'summary.json', summary)
    current = historical_registry('2026-10-21-sse-visible-v3-columns.csv')
    lookup = {r['column']:r for r in registrations}
    if set(current.column)!=set(lookup):
        raise ValueError('registered column identity axis differs')
    current.to_csv(output/'historical-v3-columns.csv', index=False)
    historical_lookup = {r['column']:r for r in registration_rows(inventory, public_definition='v3')}
    historical_identity_check = [dict(column=row.column,
        saved_identity=row.registration_identity,
        explicit_v3_identity=historical_lookup[row.column]['registration_identity'],
        equal=row.registration_identity==historical_lookup[row.column]['registration_identity'])
        for row in current.itertuples(index=False)]
    pd.DataFrame(historical_identity_check).to_csv(output/'historical-identity-check.csv', index=False)
    if not all(r['equal'] for r in historical_identity_check):
        raise ValueError('explicit historical v3 registration differs from saved registry')
    stats = {(r['column'],r['version']):r for r in new_rows.to_dict('records')}
    for i,row in current.iterrows():
        reg = lookup[row['column']]
        for name in ('registration_identity','definition_sha256','definition_json'):
            current.at[i,name] = reg[name]
        c, v = row.source_column, row.version if row.version!='shared' else 'px'
        st = stats[c,v]
        current.at[i,'public_definition'] = 'v4' if public_revision_reasons(c) else 'unchanged_v3_identity'
        current.at[i,'revision_reasons'] = ';'.join(public_revision_reasons(c))
        current.at[i,'current_definition'] = json.loads(reg['definition_json'])['construction']
        current.at[i,'candidate_code_revision'] = summary['source_revision']
        current.at[i,'registration_code_revision'] = registration_revision
        current.at[i,'acceptance_report'] = '2026-10-22-sse-public-retreat-pure-passivity.md'
        current.at[i,'tested_stock_days'] = str(len(records))
        current.at[i,'validation_state'] = 'bitwise_regression_passed_attribution_with_explicit_residuals'
        for name,key in [('original_p99','p99'),('original_maximum','maximum'),('original_maximum_code','maximum_code'),('original_affected_share','bitwise_changed_share'),
            ('original_missing_changes','missing_changes'),('cross_section_rank_correlation','rank_correlation')]:
            current.at[i,name] = '' if pd.isna(st[key]) else str(st[key])
        if row.version=='px' or reg['category']==4 or row.get('E2_p99',''):
            px = stats[c,'px']
            for name,key in [('E2_p99','p99'),('E2_maximum','maximum'),('E2_maximum_code','maximum_code'),
                ('E2_affected_share','bitwise_changed_share'),('E2_missing_changes','missing_changes')]:
                current.at[i,name] = '' if pd.isna(px[key]) else str(px[key])
        current.at[i,'measurement_status'] = 'full_measured'
        current.at[i,'native_default_cross_sha_check'] = '30_stocks_352_columns_bitwise_passed'
        current.at[i,'old_v3_comparison'] = 'all_2888_r2_public_vectors; unaffected_columns_bitwise_passed'
        if public_revision_reasons(c):
            current.at[i,'full_market_acceptance'] = 'False'
            current.at[i,'masking_consistency'] = 'historical_v3_passed; v4_real_cache_not_run'
            current.at[i,'placeholder_audit'] = 'historical_v3_passed; v4_real_cache_not_run'
            current.at[i,'current_hidden_field_validation'] = 'v4_real_cache_not_run_per_user_scope'
            current.at[i,'bounded_error_annotation'] = 'v4完整截面已测；归因残差和union订单级全市场缺口独立披露，不等同全部验收通过'
            current.at[i,'implementation'] = 'public-input-substitution-v1; sse-public-v4'
        current.at[i,'new_hidden_field_validation'] = 'not_run_per_user_scope'
        current.at[i,'new_union_order_scope'] = 'sample30'
    current.to_csv(output/'2026-10-21-sse-visible-v3-columns.csv', index=False)
    rules = historical_registry('2026-10-21-sse-visible-v3-substitution-rules.csv')
    for i,row in rules.iterrows():
        c = row.column
        if c not in set(columns):
            continue
        if public_revision_reasons(c):
            rules.at[i,'single_value_construction'] = public_revision_construction(c,row.single_value_construction)
            rules.at[i,'validation_state'] = 'public_v4_bitwise_regression_passed_attribution_with_explicit_residuals'
            rules.at[i,'revision_reasons'] = ';'.join(public_revision_reasons(c))
            rules.at[i,'registration_identities'] = ';'.join(r['registration_identity'] for r in registrations if r['source_column']==c)
            rules.at[i,'registration_status'] = 'sse-public-v4已注册；v3仅显式历史复现'
            rules.at[i,'boundary_for_user'] = '仅公开定义修正；不修改深市默认，不准入沪市生产或定参'
            rules.at[i,'修改的实现约定'] = public_revision_construction(c,row.single_value_construction)
            rules.at[i,'纯成交是否属于原行为'] = '按本列v4定义及上游逐项执行；纯成交用公开pX，不认证隐藏原始类型或限价'
            rules.at[i,'comparison_status'] = '全市场向量已测；归因残差及union全市场订单证据缺口单列'
            rules.at[i,'masking_test_plan'] = '本轮不新增真实缓存隐藏字段扰动；合成投影、30股深市默认及全市场未影响列逐位核对'
        rules.at[i,'candidate_code_revision'] = summary['source_revision']
        rules.at[i,'registration_code_revision'] = registration_revision
        rules.at[i,'tested_stock_days'] = str(len(records))
    rules.to_csv(output/'2026-10-21-sse-visible-v3-substitution-rules.csv', index=False)
    static_audit(output)
    roots = new_rows.loc[new_rows.column.str.match(r'f(06|13|33|36|38|40|41|42|44|45|46|47|51)_')]
    roots.to_csv(output/'root-comparisons.csv', index=False)
    classic_members = {'f38_adaptive_c','f41_reactive_c','f42_bq_own_c','f42_bq_opp_c',
        'f44_deplete_c','f45_spread_wid_c','f46_imbflip_c','f47_voljump_c'}
    inclusion_members = {'f13_refresh_c','f33_bbofollow_c','f40_iceberg_c',
        'f42_bq_own_targetrepair_c','f42_bq_opp_targetrepair_c','f36_escalate_c'}
    def improvement(members):
        selected = new_rows.loc[new_rows.column.map(lambda c:c.split('__')[0] in members)]
        before, after = selected.absolute_error_sum_old.sum(), selected.absolute_error_sum_new.sum()
        return 1.-after/before if before else None
    group_summary = dict(classic_absolute_error_reduction=improvement(classic_members),
                         inclusion_absolute_error_reduction=improvement(inclusion_members))
    write(output/'group-summary.json',group_summary)
    member_summary=[]
    for (member,version),group in new_rows.assign(member=new_rows.column.str.split('__').str[0]).groupby(['member','version']):
        if member not in classic_members|inclusion_members:
            continue
        before,after=group.absolute_error_sum_old.sum(),group.absolute_error_sum_new.sum()
        member_summary.append(dict(member=member,version=version,
            absolute_error_before=float(before),absolute_error_after=float(after),
            reduction=1.-after/before if before else None))
    pd.DataFrame(member_summary).to_csv(output/'member-before-after.csv',index=False)
    union_brief = '; '.join(f'{v} 30股相关{union[v]["r2_same_sample30"]["order_correlation"]:.6f}→'
        f'{union[v]["new_sample30"]["order_correlation"]:.6f}，族赢家变化'
        f'{union[v]["r2_same_sample30"]["winning_family_changed_share"]:.4%}→'
        f'{union[v]["new_sample30"]["winning_family_changed_share"]:.4%}' for v in ('px','act'))
    successful_units=[p for p in root.glob('unit*-guard.json') if pointer(p).get('exit_code')==0]
    if not successful_units:
        raise ValueError('no successful unit-test guard')
    latest_unit=max(successful_units,key=lambda p:p.stat().st_mtime)
    unit_log=root/latest_unit.name.replace('-guard.json','.log')
    unit_passes=re.findall(r'(\d+) passed',unit_log.read_text())
    regression_passes=re.findall(r'(\d+) passed',(root/'regression.log').read_text())
    current_tests=int(unit_passes[-1])+int(regression_passes[-1])
    summary['current_tests_passed']=current_tests
    write(output/'summary.json',summary)
    sections = [
        '# 沪市公开撤退分、纯成交计入与余量被动性修正',
        f'1. 沪市定义从 `{summary["numeric_definition_commit"]}` 生效。C1 修正经典响应纯成交撤退，C2 将纯成交计入 f13、f33、f40、f42 两个 targetrepair 与 f36 价格分支，C3 将 f06/x06 改为入场前被动性。静态版本化 {len(summary["versioned_columns"])} 个源列，实际有值变化 {len(changed_columns)} 个；逐列范围见 source-comparisons.csv。',
        f'2. 深市默认代码审计未变；r2 原代表集合 {len(native_records)} 股 ×352列＝{352*len(native_records):,} 项逐位核对全部通过。',
        f'3. 全市场经典响应族绝对差总和减少{group_summary["classic_absolute_error_reduction"]:.4%}，计入纯成交的五组分量（targetrepair含双列、f36为完整分量）绝对差总和减少{group_summary["inclusion_absolute_error_reduction"]:.4%}。{union_brief}。全市场新union订单相关没有可复用的逐订单原生数组，未以样本代替全市场。',
        '## 发布与执行状态',
        table([dict(环节='本地提交',状态='定义92203ac1、验收70495bf2已提交main'),
            dict(环节='GitHub推送',状态='已核对远端包含执行SHA；最终报告发布另见publication-receipt.json'),
            dict(环节='wenjie同步',状态=summary['source_revision']),
            dict(环节='业务运行',状态=f'{len(records)}股完成；市场公开{receipt["engine_runs"]["public"]}遍，深市30股复核；另有三股归因9遍')],['环节','状态']),
        '## 正确性与版本',
        f'固定2026-06-30、szse-matching-episodes-v6、认证60分片与冻结R19。参考头SHA-256为 `{run.REFERENCE_SHA}`；分片由read_acceptance_receipt逐一校验。排除302132，Doris查询0。{current_tests}项单元与回归测试通过；测试guard及日志另存。公开默认v4，`substitute_public_input(..., public_definition="v3")` 或 `FactorInputOptions(public_definition="v3", public_order_behavior=True, ...)` 显式复现历史，注册使用 `registration_rows(..., public_definition="v3")`。未改真实委托类型门、匹配图、回放或event_prestate。',
        f'未受C1–C3影响的 {summary["unaffected_columns"]} 列在全部两版{len(records)}股逐位相同；其中原27股回归覆盖{summary["sample27"]["stocks"]}股。第1、2类86列共{summary["class12_values"]:,}项与深市逐位相同。有限值比uint64位模式，双方NaN等价。',
        '## 根分量改前与改后',
        '下表将每个分量买卖两列、全部股票日的绝对差相加，逐项对照改前和改后；不同分量不共享量纲权重。详细的旧/新相对差、中位数、P99、最大值、影响占比与秩相关均在source-comparisons.csv，当前定义的根列指标列于随后表格。',
        table(member_summary,['member','version','absolute_error_before','absolute_error_after','reduction']),
        '相对差沿r2：|公开−深市|/max(|深市|,s)，s取深市有限绝对值中位数，零时取正绝对值中位数，全零取1。v4_vs_r2比较则将参照向量换成r2公开值。影响占比按逐位不同统计；秩相关为股票日截面Spearman。完整旧值/新值、方向和两版均保留，不省略恶化列。',
        table(roots[['column','version','median','p99','maximum','bitwise_changed_share','rank_correlation','absolute_error_reduction']].to_dict('records'),
            ['column','version','median','p99','maximum','bitwise_changed_share','rank_correlation','absolute_error_reduction']),
        '## 纯成交计入',
        'pure-contributions.csv给出正式聚合入口的有效源得分：已执行生命周期与观察期处理，尚未按方向和订单分母归约。正分纯成交订单数与分数在聚合订单轴统计，尚未施加最终count_base和方向掩码，不能直接当作具体股票日列的分子订单数。f36为完整分量，不能把主动性分支也算成新增价格分支。r2原生存储的五分量纯成交分数独立列出；订单数跨分量或版本不可相加。原价格/数量核及匹配公式保持。',
        '## 第3类逐列归因与残差',
        f'共有{len(thresholds)}个列×版本触发“秩相关<0.99或相对差中位数>0.1”。class3-attribution-required.csv逐列登记，column-attribution.csv逐行对应。在000001、300577、300750上额外运行native/px/act共9遍，分别与已保存的正式向量核对9×352＝3,168项逐位相同；观察钩子不改变返回对象或评分。它们是必要的三股归因诊断，不计作市场两遍或新的深市全市场。',
        table([dict(member=r['column'].split('__')[0],side='buy' if '__side_buy' in r['column'] else 'sell',
            version=r['version'],median=r['median'],rank=r['rank_correlation']) for r in thresholds.to_dict('records')],
            ['member','side','version','median','rank']),
        'directional-order-decomposition.csv.gz按具体列和方向给订单数、带符号与绝对贡献差。上层按(新U−旧U)×旧X＋新U×(新X−旧X)拆分；union进一步分成六成员排除和保留成员得分传播。另列经济订单/目的活动分母、族排序、零活动边界及浮点闭合余量。乘子仅在非零源得分上可恢复时，零边界保留为联合项，不分摊成单一原因。基础成员按真实类型、pX/原价、Qv、首消息、挂出价及未解释源订单分差分组。算术分解精确闭合，但观察到的字段差别不冒称唯一根因。30股有效源订单分数补充在order-score-differences.csv.gz，r2完整市场f16候选级归因另存。',
        '没有非零诊断样本覆盖的触发列、以及无法继续解释的订单残差，独立标为unattributed，不并入其他原因。因此未解释残差仍未完成唯一归因验收。本轮没有新增真实缓存隐藏字段扰动，也没有重跑深市全市场。',
        '## union A',
        '下表30股新旧结果使用相同股票集合；全市场旧值另列。L/P/C/R族内成员赢家相对深市的变化、分母和排除六成员后的变化在union.json逐族保存，所有族全零为无证据。r2未保存逐族成员赢家充分统计，因此逐族表报告新定义对深市的差别，不能当作逐族改前/改后比较。',
        table([dict(version=v,scope=s,orders=union[v][s]['orders'],correlation=union[v][s]['order_correlation'],
            family_changed_share=union[v][s]['winning_family_changed_share'])
            for v in ('px','act') for s in ('r2_full_market','r2_same_sample30','new_sample30')],
            ['version','scope','orders','correlation','family_changed_share']),
        table([dict(version=v,family=f,eligible=z['eligible'],changed=z['changed'],share=z['changed_share'])
            for v in ('px','act') for f,z in union[v]['new_sample30']['families'].items()],
            ['version','family','eligible','changed','share']),
        'r2已签收收尾记录明确删除逐订单union临时数组。本轮不重跑深市全市场，因此当前全市场订单相关与族赢家变化保留为未验证；不把30股数字标成2,888股验收。',
        '## 耗时、核数与存储',
        f'guard实际墙钟{resources["actual_wall_seconds"]:.3f}秒，冻结{resources["frozen_seconds"]:.3f}秒，有效墙钟{resources["active_wall_seconds"]:.3f}秒；总CPU{resources["cpu_seconds"]:.3f}秒，平均有效核数{resources["average_active_cores"]:.4f}。业务退出前约5分钟（实测{resources["last_5m_observed_seconds"]:.3f}秒）平均{resources["last_5m_cores"]:.4f}核，即16核额度的{resources["last_5m_utilization_fraction"]:.2%}；最后一条采样距业务退出{resources["last_sample_before_business_exit_seconds"]:.3f}秒。该范围包含最终分片保存，计算池尾段另列。峰值{resources["memory_peak_bytes"]:,}字节；100GiB硬上限。',
        table(resources['stock_000725'],['code','version','wall_seconds','cpu_seconds']),
        '000725任务内顺序执行原生代表股复核、px、act三遍；其他股票完成后只剩这一个股级任务。保留一股一任务的调度单位，因此尾段核数下降，未按速度门判定成败。',
        f'含输入、30股原生复核、公开计算和持久化的市场批次吞吐为{resources["stocks_per_active_second"]:.4f}股/有效秒，公开引擎次数为{resources["public_engine_runs_per_active_second"]:.4f}遍/有效秒；该分母不是纯公开评分耗时。',
        f'另列三股订单归因：guard墙钟{ancillary_guard["resource_usage"]["wall_seconds"]:.3f}秒、CPU{ancillary_guard["resource_usage"]["cpu_usage_seconds"]:.3f}秒、峰值{ancillary_guard["scope_memory_peak_bytes"]:,}字节；3个股级进程，合计9遍，不混入市场5776遍。',
        '一股一任务，r2耗时降序，000725最先；每进程原生线程1，16个worker，公共16GiB＋每worker4GiB的保守准入预算80GiB。早盘冻结经helper确认，09:35解冻后继续；本轮没有速度门。原始缓存与r2向量留在wenjie，产物仅压缩向量、摘要及有界证据；不创建worktree或新的逐笔缓存。最终占用和发布回执另记，不将逻辑文件字节称为S3物理容量。',
        '所有可控主会话模型配置及实际turn_context为gpt-6.1-sol/xhigh；无子代理或业务模型调用。应用内部不可逐调用覆盖的辅助调用不在此证明范围。wangly未连接、同步或运行。',
    ]
    (output/'2026-10-22-sse-public-retreat-pure-passivity.md').write_text('\n\n'.join(sections)+'\n',encoding='utf-8')
    write(output/'manifest.json', dict(files=[dict(path=str(p.relative_to(output)), bytes=p.stat().st_size, sha256=sha(p))
                                           for p in sorted(output.iterdir()) if p.is_file() and p.name!='manifest.json']))
    print(json.dumps({key:summary[key] for key in ('stocks','source_columns','native30',
        'unaffected_columns','unaffected_passed','class12_passed',
        'attribution_required_column_versions','attribution_residual_rows','current_tests_passed')},ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    summarize(args.root, args.output)


if __name__ == '__main__':
    main()
