"""通过完整候选入口准备F40派生输入，并复用原生匹配身份及发布校验。"""
from __future__ import annotations

import hashlib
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
            patch.object(admission,'count_f40_candidates',capture), \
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
