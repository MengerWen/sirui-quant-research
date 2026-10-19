"""以已完成的真实留出日验收逐页评分，复用订单页及整日参考指标。"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from benchmark_sse_original_v2 import assert_scores,measure
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import write, sha
from sse_original_v2_models import (WORK,REPLAY_WORK,ROOT,SCORING_COLUMNS,ORDER_KEYS,records,load_model,
                                  EstimateScorecard,source_order_page,estimate_page_path,verify_estimate_page)


def run(day,output):
    pa.set_cpu_count(1)
    completed=json.loads((WORK/'estimates.json').read_text())
    prior=next(r for r in completed['days'] if r['market']=='XSHE' and r['date']==day)
    record=next(r for r in records() if r['market']=='XSHE' and r['date']==day)
    model=load_model('XSHE');identity=model.identity();rows=[0]
    if prior['identity']!=identity or prior['source_order_payloads']!=record['payloads']:
        raise ValueError('completed scoring reference identity differs')
    def calculate():
        card=EstimateScorecard(model)
        for number,(item,saved) in enumerate(zip(record['payloads'],prior['payloads'],strict=True)):
            source=source_order_page(record,item)
            names=pq.ParquetFile(source).schema_arrow.names
            columns=[c for c in names if c in set(SCORING_COLUMNS)|set(ORDER_KEYS)|{'stock_complete','episode_complete'}]
            frame=pd.read_parquet(source,columns=columns)
            local=WORK/'XSHE'/day/'own_exchange'/Path(saved['path']).name
            path=estimate_page_path(local,saved['path'],saved)
            estimated=verify_estimate_page(path,frame,identity,saved,input_sha256=item['sha256'])
            rows[0]+=len(estimated);card.add(estimated)
            print(json.dumps(dict(page=number,rows=len(estimated))),flush=True)
        scores,hypothesis=card.finish()
        if [r['stratum'] for r in scores]!=[r['stratum'] for r in prior['scores']]:
            raise AssertionError('scoring strata differ')
        for first,second in zip(prior['scores'],scores):assert_scores(first['metrics'],second['metrics'])
        assert prior['quantity_hypothesis']==hypothesis
        return dict(scoring_seconds=card.seconds,strata=len(scores),reference_equal=True,quantity_hypothesis_equal=True)
    result,timing=measure(calculate)
    result.update(schema='sse-original-v2-complete-day-scoring-benchmark-v1',date=day,rows=rows[0],
                  pages=len(prior['payloads']),timing=timing,completed_reference_seconds=prior['seconds'],
                  completed_reference_scoring_seconds=prior['scoring_seconds'],
                  input_sha256=record['input_sha256'],parameter_sha256=model.parameter_hash,
                  runner_sha256=sha(Path(__file__)))
    write(output,result);print(json.dumps(result),flush=True);return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date',default='2026-01-05');parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();run(args.date,args.output)
