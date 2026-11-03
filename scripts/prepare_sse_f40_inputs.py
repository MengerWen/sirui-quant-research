"""通过完整候选入口准备F40派生输入，并复用原生匹配身份及发布校验。"""
from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

sys.path.insert(0,str(Path.cwd()/'scripts'))
import _bootstrap
import run_sse_public340_factor_production as production
import inspect_sse_factor_admission as admission
from diagnose_sse_stock_memory import MemoryStages,PreparedF40,prepare_f40_inputs
from algobench import formal_sse_production
from algobench.formal_f40_execution import F40Execution,f40_execution
from algobench.formal_pair_shard_execution import PairShardExecution,pair_shard_execution
from algobench import formal_f40_stages
from algobench.formal_artifact_graph import Artifact


def prepare_public_input(engine,public,*,day,code):
    engine=engine.bind_stock_day_kernels(day,code);config=engine.config
    artifacts=admission.build_shared_artifacts(public.events,factor_input=public,
        prestate_top_n=config.prestate_top_n,trade_lookback_ms=config.trade_lookback_ms,
        event_replay_mode=config.event_replay_mode,replay_options=config.replay_options,
        pair_candidate_window_seconds=config.pair_candidate_window_seconds,
        pair_candidate_window_events=config.pair_candidate_window_events,
        quantity_gate_fraction=config.quantity_gate_fraction,limit_price_gate_ticks=config.limit_price_gate_ticks,
        response_lookback_seconds=config.response_lookback_seconds,window_spec=config.window_spec,
        required_artifacts=(Artifact.LIFECYCLE,),capture_exactness_evidence=False)
    try:
        specification=next(spec for spec in engine.specifications
            if spec.base_logic=='iceberg_like_replenishment')
        params=admission.ScoreParameters.from_mapping(specification.parameters,
            registered_scale=specification.scale,registered_sequence=specification.sequence,
            registered_matching=specification.matching,registered_calibration=specification.calibration,
            registered_logic=specification.logic)
        params=admission.parameters_for_input(params,specification.base_logic,public.options)
        from algobench.formal_scorers import _score_f40_staged_paths
        return _score_f40_staged_paths(replace(artifacts,structural_parameters=engine.structural_parameters),params)
    finally:
        if artifacts.pair_candidates is not None:artifacts.pair_candidates.close()


def prepare(args,preflight):
    if len(args.date)!=1 or len(args.code or [])!=1 or args.stock_mode!='candidate' or args.stock_baseline_output:
        raise ValueError('F40派生输入准备仅接受单日单股candidate，不发布因子结果')
    stages=MemoryStages();score=production.score_stock
    def measured(*positional,**keywords):
        return score(*positional,**keywords,on_phase=stages.phase)
    def capture(*positional,**keywords):
        return prepare_f40_inputs(args,preflight,*positional,**keywords)
    settings=F40Execution(stock=args.date[0]+'/'+args.code[0],
        candidate_memory_bytes=preflight['resources']['f40_candidate_memory_mib']*1024**2)
    with patch.object(formal_sse_production,'_score_stock',admission.describe_stock), \
            patch.object(admission,'describe_public_input',prepare_public_input), \
            patch.object(formal_f40_stages,'match_f40_sources',capture), \
            patch.object(production,'score_stock',measured), \
            pair_shard_execution(PairShardExecution(enabled=False)),f40_execution(settings):
        try:production.stock_probe(args,preflight)
        except PreparedF40:return dict(prepared=True,factor_production_accepted=False)
    raise ValueError('完整候选入口没有生成F40派生输入')


def main():
    parser=production.parser(commands=('stock',))
    parser.add_argument('--helper-revision',required=True)
    parser.add_argument('--prepare-f40-only',action='store_true',required=True)
    args=parser.parse_args()
    production.revision(args.expected_revision)
    raw=subprocess.check_output(['git','show',args.helper_revision+':scripts/prepare_sse_f40_inputs.py'],
        cwd=production.ROOT)
    if hashlib.sha256(raw).digest()!=hashlib.sha256(Path(__file__).read_bytes()).digest():
        raise ValueError('F40准备入口与已发布Git对象不一致')
    return prepare(args,production.load_preflight(args))


if __name__=='__main__':main()
