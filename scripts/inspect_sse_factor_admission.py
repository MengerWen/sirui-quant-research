"""用正式公开输入和冻结候选门生成有界描述符，不执行响应或匹配。"""
from __future__ import annotations

from dataclasses import replace
from concurrent.futures import ProcessPoolExecutor
import gzip
import json
import multiprocessing
from pathlib import Path
import threading
import time
import traceback
from unittest.mock import patch

import _bootstrap
from algobench.formal_engine import build_shared_artifacts, ScoreParameters
from algobench.formal_factor_input import parameters_for_input
from algobench.formal_pair_execution import PairExecutionPlan
from algobench.formal_pairing import PairCandidateBatchConfig
from algobench.formal_artifact_graph import Artifact
from algobench.formal_f40_execution import F40Execution, f40_execution
from algobench.formal_f40_stages import _f40_side_groups
from algobench.formal_structural_calibration import build_f40_candidates
from algobench.durable_control import durable_json,durable_bytes
from algobench.artifact_io import publish_file
from algobench.formal_factor_day_overlap import CanonicalFactorPipeline
from snapshot.day_pipeline import SharedCompute
from snapshot.resource_ledger import ResourceLedger
import run_sse_public340_factor_production as production

SCHEMA='sse-input-admission-day-v1'
LIMIT=64*1024**2


class DescribedF40(BaseException):
    def __init__(self, record):
        self.record=record


def count_f40_candidates(episodes,orders,parameters,*,raw_units_per_tick):
    sides=[]
    with f40_execution(F40Execution(candidate_memory_bytes=64*1024**2)):
        for left,right in _f40_side_groups(episodes,orders):
            retained=0
            def count(batch):
                nonlocal retained
                retained+=len(batch['W'])
            empty,_=build_f40_candidates(left,right,parameters,raw_units_per_tick=raw_units_per_tick,
                minimum_weight=parameters.lambda40,candidate_sink=count)
            if len(empty) or retained!=empty.attrs['streamed_candidate_count']:
                raise ValueError('F40描述符未完整消费非物化候选流')
            sides.append(dict(side=str(left.side.iloc[0]) if len(left) else 'empty',
                episodes=len(left),orders=len(right),candidate_edges=int(empty.attrs['full_candidate_count']),
                positive_edges=retained))
    return dict(f40_maximum_side_edges=max((row['positive_edges'] for row in sides),default=0),
        f40_retained_candidates=sum(row['positive_edges'] for row in sides),f40_sides=sides)


def describe_public_input(engine,public,*,day,code):
    """Only the pair summary and F40 candidate stream are consumed."""
    engine=engine.bind_stock_day_kernels(day,code)
    config=engine.config
    artifacts=build_shared_artifacts(public.events,factor_input=public,
        prestate_top_n=config.prestate_top_n,trade_lookback_ms=config.trade_lookback_ms,
        event_replay_mode=config.event_replay_mode,replay_options=config.replay_options,
        pair_candidate_window_seconds=config.pair_candidate_window_seconds,
        pair_candidate_window_events=config.pair_candidate_window_events,
        quantity_gate_fraction=config.quantity_gate_fraction,limit_price_gate_ticks=config.limit_price_gate_ticks,
        response_lookback_seconds=config.response_lookback_seconds,window_spec=config.window_spec,
        pair_execution_plan=PairExecutionPlan(False,False,False,False,False),pair_scoring_mode='stream',
        required_artifacts=(Artifact.PAIRS,),build_pair_stock_context_on_return=False,
        capture_exactness_evidence=False,compute_pair_logical_fingerprint=False,
        collect_pair_replacement_order_ids=False,full_pair_enumeration_audit=True,
        pair_candidate_projected_columns=('replacement_order_id',),
        pair_candidate_batch_config=PairCandidateBatchConfig(max_pairs_per_batch=100_000))
    try:
        if (artifacts.date,artifacts.code)!=(day,code):raise ValueError('描述符股票日身份改变')
        counts=dict(candidate_edges=int(artifacts.pair_candidates.stats.candidate_row_count),
            events=len(artifacts.canonical_events),orders=len(artifacts.lifecycle),
            raw_units_per_tick=int(artifacts.quote_tick_metadata.raw_units_per_tick))
        specification=next(spec for spec in engine.specifications
            if spec.base_logic=='iceberg_like_replenishment')
        params=ScoreParameters.from_mapping(specification.parameters,
            registered_scale=specification.scale,registered_sequence=specification.sequence,
            registered_matching=specification.matching,registered_calibration=specification.calibration,
            registered_logic=specification.logic)
        params=parameters_for_input(params,specification.base_logic,public.options)
        artifacts=replace(artifacts,structural_parameters=engine.structural_parameters)
        def describe(*args,**kwargs):raise DescribedF40(count_f40_candidates(*args,**kwargs))
        from algobench.formal_scorers import _score_f40_staged_paths
        with patch('algobench.formal_f40_stages.match_f40_sources',describe):
            try:_score_f40_staged_paths(artifacts,params)
            except DescribedF40 as result:return dict(counts,**result.record)
        raise RuntimeError('F40正式入口没有经过完整候选描述符')
    finally:
        artifacts.pair_candidates.close()


def describe_stock(item,phase,*,on_phase=None,**unused):
    from algobench import formal_sse_production as scoring
    from algobench.formal_sse_clock_stream import clock_source_identity
    from algobench.formal_sse_inputs import stock_event_stream
    from algobench.sse_channel_sequence import ChannelSequenceIndex,EQUITY_CLOCK
    from algobench.sse_phase import reconstruct_eligible,SSEDayExcluded
    from algobench.sse_public_adapter import build_public_input
    state=scoring._WORKER
    basic=dict(date=item.date,code=item.code,input_rows=item.input_rows,
        input_sha256=production.stock_input_identity(item,phase))
    marker=item.trade.attrs.get('sse_trade_side_recovery')
    if marker is not None:basic['input_recovery']=marker
    empty=dict(candidate_edges=0,f40_maximum_side_edges=0,f40_retained_candidates=0,f40_sides=[])
    if phase.excluded or not item.input_rows:
        return dict(basic,**empty,status='excluded' if phase.excluded else 'no_evidence')
    if item.date not in state['clocks']:
        directory=state['clock_root']/item.date
        proof=json.loads((directory/'clock.json').read_bytes())
        state['proofs'][item.date]=proof
        state['clocks'][item.date]={int(channel):ChannelSequenceIndex.load(directory/entry['name'],
            expected_clock=EQUITY_CLOCK,expected_identity=entry['identity']) for channel,entry in proof['indices'].items()}
        while len(state['clocks'])>2:
            old=next(day for day in state['clocks'] if day!=item.date)
            state['clocks'].pop(old);state['proofs'].pop(old)
    if clock_source_identity(item)!=state['proofs'][item.date]['stock_sources'][item.code]:
        raise ValueError('描述符输入与完整频道时钟来源不一致')
    events=stock_event_stream(item.order,item.trade,item.cancel,day=item.date)
    if on_phase:on_phase('descriptor_public_input_begin')
    try:
        replay=reconstruct_eligible(events,window_spec=scoring.production_window(),status=phase,capture_book_state=True)
    except SSEDayExcluded as error:
        return dict(basic,**empty,status='excluded',reason=error.reason)
    public,_=build_public_input(events,window_spec=scoring.production_window(),
        channel_index=state['clocks'][item.date][int(events.channel_no.iloc[0])],phase=phase,reconstruction=replay)
    if on_phase:on_phase('descriptor_candidates_begin')
    result=describe_public_input(state['engine'],public,day=item.date,code=item.code)
    return dict(basic,**result,status='described')


def initialize_descriptor_worker(*args):
    production.initialize_observed_worker(*args)
    from algobench import formal_sse_production as scoring
    scoring._score_stock=describe_stock


def day_identity(args,preflight,day):
    value=dict(schema_version=SCHEMA,execution_revision=args.expected_revision,date=day,
        runtime_sha256=preflight['runtime_sha256'],scope_sha256=preflight['manifest']['scope_sha256'],
        stock_keys_sha256=production.content_hash(preflight['members'][day]),
        phase_catalog_sha256=preflight['phase_catalog_sha256'],incremental_inputs=preflight.get('incremental_inputs'))
    if preflight.get('trade_side_recovery'):value['trade_side_recovery']=preflight['trade_side_recovery']
    return value


def checked_descriptor(value,expected,codes):
    identity=dict(value.get('identity',{}))
    if identity.get('execution_revision')!=expected['execution_revision']:
        if not descriptor_execution_compatible(identity.get('execution_revision'),expected['execution_revision']):
            raise ValueError('描述符计算源码改变，不能跨执行版本复用')
        identity['execution_revision']=expected['execution_revision']
    if (identity!=expected or value.get('schema_version')!=SCHEMA
            or value.get('content_sha256')!=production.content_hash({k:v for k,v in value.items() if k!='content_sha256'})
            or value.get('factor_production_accepted') is not False or value.get('parameters_reestimated') is not False
            or value.get('raw_three_tables_persisted') is not False or value.get('date')!=expected['date']
            or [row['code'] for row in value['stocks']]!=codes):
        raise ValueError('描述符冻结身份、覆盖或内容不一致')
    for row in value['stocks']:
        if (row['status'] not in ('described','excluded','no_evidence')
                or any(type(row[name]) is not int or row[name]<0 for name in
                    ('input_rows','candidate_edges','f40_maximum_side_edges','f40_retained_candidates'))
                or row['f40_maximum_side_edges']>row['f40_retained_candidates']):
            raise ValueError('描述符候选计数或股票状态不一致')
        if row['input_rows'] and (len(row.get('input_sha256',''))!=64
                or any(c not in '0123456789abcdef' for c in row['input_sha256'])):
            raise ValueError('非空描述符缺少完整股票输入身份')
    return value


def descriptor_execution_compatible(source_revision,target_revision):
    """只复用计算源码完全相同的工作量描述符，保留真实执行版本。"""
    import re
    if not all(isinstance(r,str) and re.fullmatch('[0-9a-f]{40}',r) for r in (source_revision,target_revision)):
        return False
    checker=_descriptor_execution_compatible
    cache=getattr(checker,'cache',None)
    if cache is None:cache=checker.cache={}
    key=(source_revision,target_revision)
    if key not in cache:cache[key]=checker(*key)
    return cache[key]


def _descriptor_execution_compatible(source_revision,target_revision):
    import ast
    import subprocess
    if production.revision_scoring_sources_identity(source_revision)!=production.revision_scoring_sources_identity(target_revision):
        changed=subprocess.check_output(['git','-c','core.quotepath=false','diff','--name-only',
            source_revision,target_revision,'--','因子/algobench/src','lv2_snapshot_workspace/src',
            'PLAN/factor_preregister_intraday_open5m_raw_bank_v7.yaml'],cwd=production.ROOT,text=True,encoding='utf-8').splitlines()
        # 取数分片不改变评分；生产仍逐股核对描述符中原始输入的完整SHA。
        unused_training='因子/algobench/src/algobench/ml/cohort_scheduler.py'
        recovery_module='因子/algobench/src/algobench/sse_trade_side_recovery.py'
        collection_module='因子/algobench/src/algobench/formal_factor_collection.py'
        if not set(changed)<={'lv2_snapshot_workspace/src/snapshot/bounded_page_io.py',unused_training,
                recovery_module,collection_module}:return False
        if recovery_module in changed:
            added=subprocess.check_output(['git','-c','core.quotepath=false','diff','--name-only','--diff-filter=A',
                source_revision,target_revision,'--',recovery_module],cwd=production.ROOT,text=True,encoding='utf-8').splitlines()
            if added!=[recovery_module]:return False
        if unused_training in changed:
            added=subprocess.check_output(['git','-c','core.quotepath=false','diff','--name-only','--diff-filter=A',
                source_revision,target_revision,'--',unused_training],cwd=production.ROOT,text=True,encoding='utf-8').splitlines()
            if added!=[unused_training]:return False
            # 新增训练调度模块不在评分依赖中；其导入方若变化，仍会被源码比较拒绝。
            check=subprocess.run(['git','grep','-I','-l','-F','cohort_scheduler',target_revision,'--',
                '因子/algobench/src','lv2_snapshot_workspace/src','因子/lowlat/src',
                'scripts/run_sse_public340_factor_production.py',':(exclude)'+unused_training],
                cwd=production.ROOT,capture_output=True)
            if check.returncode!=1:return False
    paths=['因子/lowlat/src',
        '因子/algobench/configs/sse_quote_tick_rules_v1.yaml']
    if subprocess.check_output(['git','diff','--name-only',source_revision,target_revision,'--',*paths],
            cwd=production.ROOT,text=True):return False
    def calculation_tree(revision):
        raw=subprocess.check_output(['git','show',revision+':scripts/inspect_sse_factor_admission.py'],cwd=production.ROOT)
        tree=ast.parse(raw)
        controls={'checked_descriptor','descriptor_execution_compatible','_descriptor_execution_compatible',
            'plain_input_tree'}
        tree.body=[node for node in tree.body if not isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) or node.name not in controls]
        return plain_input_tree(tree)
    def entry_tree(revision):
        raw=subprocess.check_output(['git','show',revision+':scripts/run_sse_public340_factor_production.py'],cwd=production.ROOT)
        tree=ast.parse(raw)
        tree.body=[node for node in tree.body if not isinstance(node,ast.FunctionDef) or node.name not in {
            'prepare','admission_calendar','trade_side_recovery'}]
        return plain_input_tree(tree)
    return (calculation_tree(source_revision)==calculation_tree(target_revision)
        and entry_tree(source_revision)==entry_tree(target_revision))


def plain_input_tree(tree):
    """投影未启用方向恢复的路径；其余计算AST须逐项相同。"""
    import ast
    for node in tree.body:
        if isinstance(node,ast.FunctionDef) and node.name=='recovered_inputs':
            expected=ast.parse("def recovered_inputs(items,preflight):\n recovery=preflight.get('trade_side_recovery')\n if recovery is None:return items\n from algobench.sse_trade_side_recovery import recover_stock\n return (recover_stock(item,recovery['policy']) for item in items)\n").body[0]
            if ast.dump(node,include_attributes=False)!=ast.dump(expected,include_attributes=False):
                raise ValueError('未启用方向恢复时的输入恒等合同改变')
    class Plain(ast.NodeTransformer):
        def visit_Call(self,node):
            node=self.generic_visit(node)
            if isinstance(node.func,ast.Name) and node.func.id=='recovered_inputs':return node.args[0]
            if (isinstance(node.func,ast.Attribute) and node.func.attr=='get' and node.args
                    and isinstance(node.args[0],ast.Constant)
                    and node.args[0].value=='trade_side_recovery'):return ast.Constant(None)
            if (isinstance(node.func,ast.Attribute) and node.func.attr=='get' and node.args
                    and isinstance(node.args[0],ast.Constant)
                    and node.args[0].value=='sse_trade_side_recovery'):return ast.Constant(None)
            if (isinstance(node.func,ast.Name) and node.func.id=='getattr' and len(node.args)>1
                    and isinstance(node.args[1],ast.Constant)
                    and node.args[1].value=='trade_side_recovery'):return ast.Constant(None)
            return node
        def visit_Name(self,node):
            if isinstance(node.ctx,ast.Load) and node.id in ('marker','recovery_path'):return ast.Constant(None)
            return node
        def visit_Compare(self,node):
            node=self.generic_visit(node)
            if (len(node.ops)==1 and isinstance(node.left,ast.Constant)
                    and isinstance(node.comparators[0],ast.Constant)):
                left,right=node.left.value,node.comparators[0].value
                operations={ast.Eq:lambda:left==right,ast.NotEq:lambda:left!=right,
                    ast.Is:lambda:left is right,ast.IsNot:lambda:left is not right}
                operation=operations.get(type(node.ops[0]))
                if operation is not None:return ast.Constant(operation())
            return node
        def visit_BoolOp(self,node):
            node=self.generic_visit(node)
            if all(isinstance(x,ast.Constant) for x in node.values):
                values=[bool(x.value) for x in node.values]
                return ast.Constant(any(values) if isinstance(node.op,ast.Or) else all(values))
            return node
        def visit_If(self,node):
            node=self.generic_visit(node)
            if isinstance(node.test,ast.Constant):return node.body if node.test.value else node.orelse
            return node
        def visit_IfExp(self,node):
            node=self.generic_visit(node)
            if isinstance(node.test,ast.Constant):return node.body if node.test.value else node.orelse
            return node
        def visit_Expr(self,node):
            call=node.value
            if (isinstance(call,ast.Call) and isinstance(call.func,ast.Attribute)
                    and call.func.attr=='add_argument' and call.args
                    and isinstance(call.args[0],ast.Constant) and call.args[0].value=='--trade-side-recovery'):
                return None
            return self.generic_visit(node)
        def visit_Assign(self,node):
            node=self.generic_visit(node)
            if any(isinstance(t,ast.Name) and t.id in ('marker','recovery_path') for t in node.targets):return None
            if (any(isinstance(t,ast.Name) and t.id=='columns' for t in node.targets)
                    and isinstance(node.value,ast.Tuple)):
                node.value.elts=[x for x in node.value.elts if not isinstance(x,ast.Constant) or x.value!='input_recovery']
            return node
        def visit_FunctionDef(self,node):
            if node.name=='recovered_inputs':return None
            node=self.generic_visit(node)
            if node.name=='ensure_clock':
                class Inline(ast.NodeTransformer):
                    def visit_Name(self,item):return replacements.get(item.id,item) if isinstance(item.ctx,ast.Load) else item
                replacements={}
                body=[]
                for item in node.body:
                    if isinstance(item,ast.Assign) and len(item.targets)==1 and isinstance(item.targets[0],ast.Name) and item.targets[0].id=='columns':
                        replacements['columns']=item.value
                    else:body.append(Inline().visit(item))
                node.body=body
                for item in ast.walk(node):
                    if isinstance(item,ast.With):
                        body=[]
                        for line in item.body:
                            if isinstance(line,ast.Assign) and len(line.targets)==1 and isinstance(line.targets[0],ast.Name) and line.targets[0].id=='items':
                                replacements['items']=line.value
                            else:body.append(Inline().visit(line))
                        item.body=body
            if node.name in ('stock_input_identity','day_identity') and len(node.body)>=2:
                assign,returned=node.body[-2:]
                if isinstance(assign,ast.Assign) and len(assign.targets)==1 and isinstance(assign.targets[0],ast.Name) and assign.targets[0].id=='value' and isinstance(returned,ast.Return):
                    class Value(ast.NodeTransformer):
                        def visit_Name(self,item):return assign.value if isinstance(item.ctx,ast.Load) and item.id=='value' else item
                    node.body[-2:]=[Value().visit(returned)]
            return node
    return ast.dump(Plain().visit(tree),include_attributes=False)


def restore_clock(args,day,reference):
    from algobench.sse_channel_sequence import ChannelSequenceIndex,EQUITY_CLOCK
    expected=args.output/'clocks'/day/'clock.json'
    if reference['path']!=str(expected):raise ValueError('描述符时钟引用越出当前结果根')
    pub=production.publication();proof,digest=pub.read_json(expected,with_sha256=True)
    if digest!=reference['sha256'] or proof['date']!=day:raise ValueError('描述符时钟保留源改变')
    directory=args.hot/'clocks'/day;directory.mkdir(parents=True,exist_ok=True)
    for entry in proof['indices'].values():
        name=entry['name']
        if Path(name).name!=name:raise ValueError('时钟分量路径越出日期根')
        remote=expected.parent/name
        production.stage_parameter(pub,remote,directory/name,entry['sha256'],maximum_bytes=512*1024**2)
        metadata=remote.with_suffix(remote.suffix+'.json')
        production.stage_parameter(pub,metadata,directory/metadata.name,pub.readback_sha256(metadata),maximum_bytes=8*1024**2)
        ChannelSequenceIndex.load(directory/name,expected_clock=EQUITY_CLOCK,expected_identity=entry['identity'])
    production.stage_parameter(pub,expected,directory/'clock.json',reference['sha256'],maximum_bytes=4*1024**2)
    return proof


def write_descriptor(args,day,value):
    value['content_sha256']=production.content_hash({k:v for k,v in value.items() if k!='content_sha256'})
    raw=gzip.compress(json.dumps(production.cleaned(value),ensure_ascii=False,separators=(',',':'),
        allow_nan=False).encode('utf-8'),mtime=0)
    if len(raw)>4*1024**2:raise ValueError('单日候选描述符超过4MiB')
    prefix=(args.output/'admission').relative_to(production.MOUNT).as_posix()+'/'
    total=0;token=None
    objects=production.client('wenjie')
    for _ in range(16):
        page=production.capacity_page(args,objects,prefix,token)
        total+=sum(row['bytes'] for row in page['rows'])
        if page['complete']:break
        token=page['next_token']
    else:raise ValueError('描述符对象数超过完整日期规模')
    if total+len(raw)>LIMIT:raise ValueError('全期候选描述符超过64MiB')
    relative=Path('admission')/(day+'.json.gz');local=args.control/relative
    durable_bytes(local,raw)
    digest=publish_file(local,args.output/relative,object_publication=production.publication(),prepare_parent=False)
    return dict(path=str(args.output/relative),sha256=digest,bytes=len(raw))


def inspect(args,preflight):
    from algobench.sse_phase import phase_statuses
    days=list(production.selected_dates(args))
    if (args.workers!=16 or args.code or args.skip_date or len(days)>4
            or not set(days)<=set(preflight['dates'])):
        raise ValueError('候选描述符使用16核、完整股票池和预检内最多四日')
    resources=production.observe_scope_resources()
    if resources['cpu_cores']!=16 or resources['memory_max_bytes']!=100*1024**3:
        raise ValueError('候选描述符需要正式16核100GiB guard')
    first=production.counter()
    pub=production.publication();references={};pending=[]
    for day in days:
        expected=day_identity(args,preflight,day);path=args.output/'admission'/(day+'.json.gz')
        present=pub.read_json(path,optional=True,with_sha256=True)
        if present is None or present==(None,None):pending.append(day);continue
        value,digest=present;checked_descriptor(value,expected,preflight['members'][day])
        restore_clock(args,day,value['clock'])
        references[day]=dict(path=str(path),sha256=digest,bytes=pub.object_size(path))
    profile=preflight['resources'];failures=[];lock=threading.Lock()
    for offset in range(0,len(pending),2):
        batch=pending[offset:offset+2]
        trace=args.control/'admission-workers'/args.attempt/f'{offset//2:03}'
        trace.mkdir(parents=True,exist_ok=True)
        ledger=ResourceLedger(str(args.hot/'admission-ledger'/args.attempt/f'{offset//2:03}'),16,80*1024**3)
        with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('forkserver'),
            initializer=initialize_descriptor_worker,initargs=(trace,True,preflight['runtime_path'],
                preflight['sources'],args.hot/'clocks',ledger,profile['production_pair_sharding'],
                64*1024**2,(),profile.get('worker_reclaim_threshold_mib',1536)*1024**2,
                preflight.get('additional_stock_metadata'))) as executor:
            shared=SharedCompute(executor,workers=16,memory_bytes=80*1024**3,resource_ledger=ledger)
            pipeline=CanonicalFactorPipeline(max_days=2,unsigned_backlog=2);pipeline.admission=shared
            def capture(error,day,stage):
                with lock:
                    if failures:return
                    failure=dict(date=day,stage=stage,error_type=type(error).__name__,message=str(error),
                        traceback=traceback.format_exc(),epoch=time.time(),
                        **production.worker_failure_context(executor,trace))
                    failures.append(failure)
                    relative=Path('admission-failures')/(args.attempt+'.json')
                    durable_json(args.control/relative,failure)
                    try:production.save(args,relative,failure)
                    except Exception as secondary:
                        print(json.dumps(dict(event='sse_descriptor_failure_publication_error',
                            error_type=type(secondary).__name__)),flush=True)
            def collect(day,tail):
                try:
                    clock=production.ensure_clock(args,preflight,day,shared)
                    options=dict(root=Path(preflight['phase_root'])) if preflight.get('phase_root') else {}
                    codes=preflight['members'][day]
                    phases=phase_statuses(production.read_day(pub,preflight['phases'][day],scratch=args.hot,**options),codes)
                    queries=[]
                    rows,dispatch=production.collect_stock_rows(dict(preflight,stock_results={},tail_inventory=None,admission_inventory=None),
                        shared,day,codes,phases,clock,queries,tail)
                    columns=('code','status','reason','input_rows','input_sha256','input_recovery','candidate_edges',
                        'f40_maximum_side_edges','f40_retained_candidates','f40_sides','events','orders')
                    stocks=[]
                    for row in sorted(rows,key=lambda row:row['code']):
                        if not row['input_rows']:
                            row.update(candidate_edges=0,f40_maximum_side_edges=0,f40_retained_candidates=0,f40_sides=[])
                        stocks.append({key:row[key] for key in columns if key in row})
                    clock_path=args.output/'clocks'/day/'clock.json'
                    value=dict(schema_version=SCHEMA,date=day,identity=day_identity(args,preflight,day),stocks=stocks,
                        factor_production_accepted=False,parameters_reestimated=False,raw_three_tables_persisted=False,
                        clock=dict(path=str(clock_path),sha256=pub.readback_sha256(clock_path)),
                        queries=queries,dispatch=dispatch,
                        worker_cpu_seconds=sum(row['cpu_seconds'] for row in rows),
                        worker_wall_seconds=sum(row['wall_seconds'] for row in rows))
                    value['content_sha256']=production.content_hash(value)
                    checked_descriptor(value,day_identity(args,preflight,day),codes)
                    return value
                except BaseException as error:
                    capture(error,day,'stock_description')
                    raise
            current=None
            try:
                for result in pipeline.map(batch,collect):
                    if result.error is not None:raise result.error
                    value=result.value;current=value['date'];references[current]=write_descriptor(args,current,value)
                    if production.staging_bytes(args.hot)>production.HOT_LIMIT:
                        raise ValueError('候选描述符的热时钟及暂存超过8GiB')
                    production.save(args,Path('admission-progress')/(args.attempt+'.json'),
                        dict(dates=sorted(references),references=references,measurement=production.delta(first)))
                    print(json.dumps(dict(event='sse_admission_day',date=current,stocks=len(value['stocks']),
                        maximum_candidates=max(row['candidate_edges'] for row in value['stocks']),
                        maximum_f40_side_edges=max(row['f40_maximum_side_edges'] for row in value['stocks']))),flush=True)
                    current=None
            except BaseException as error:
                capture(error,current,'descriptor_publication' if current else 'pipeline_wait')
                raise
    for day,reference in references.items():
        value,digest=pub.read_json(Path(reference['path']),with_sha256=True)
        if digest!=reference['sha256']:raise ValueError('描述符完整回读身份改变')
        checked_descriptor(value,day_identity(args,preflight,day),preflight['members'][day])
        if pub.readback_sha256(Path(value['clock']['path']))!=value['clock']['sha256']:
            raise ValueError('热释放前的频道时钟保留源改变')
        released=production.release_clock_hot_files(args,day)
        production.save(args,Path('admission-hot-release')/(day+'.json'),dict(date=day,
            descriptor=reference,files=released,released_logical_bytes=sum(row['bytes'] for row in released),
            factor_production_accepted=False,restore_source=value['clock']))
    return production.save(args,Path('admission-complete')/(args.attempt+'.json'),dict(passed=True,
        dates=days,references=references,measurement=production.delta(first),factor_production_accepted=False))


def main(argv=None):
    args=production.parser(commands=('inspect',)).parse_args(argv)
    production.revision(args.expected_revision)
    preflight=production.load_preflight(args)
    return inspect(args,preflight)


if __name__=='__main__':main()
