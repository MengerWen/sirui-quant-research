"""合成对照：相同成交与挂单状态是否足以确定现有因子；不使用外部行情。"""
import json
import sys
import pandas as pd
sys.path.insert(0, '/home/wenjie/src/sirui-quant-research/因子/algobench/src')
from algobench.depth_match_factors import score_depth_match
from algobench.depth_match_registry import NAMES

# 两种合法限价在卖一成交完，成交后盘口和公开主动成交记录完全相同。
p1, p2 = 100000, 100100
visible = dict(side='B', qty=1000, execution_price=p1, residual_qty=0,
               initial_ask_levels=[[p1,1000],[p2,2000]],
               final_ask_levels=[[p2,2000]])
base = dict(channel_no=1, seq=3, submit_ns=pd.Timestamp('2026-06-30 09:30:01').value,
            side=1,Q=1000,D1=1000,D2=2000,p1=p1,p2=p2,A=1,E=1,excess_cancel=0,
            lag_D1=900,lag_p1=p1,lag_observable=True,state_reason='observed')
answers=[]
for limit_price in (p1,p2):
    projection=pd.DataFrame([dict(base,R2=int(limit_price>=p2),B1=int(limit_price<p2))])
    scores,_=score_depth_match(projection)
    answers.append(dict(limit_price_i=limit_price,visible=visible,
                        scores=dict(zip(NAMES,map(float,scores[0])))))
different=[name for name in NAMES if answers[0]['scores'][name]!=answers[1]['scores'][name]]
assert answers[0]['visible']==answers[1]['visible']
assert len(different)==2
print(json.dumps(dict(kind='synthetic_identifiability_check',same_visible_state=True,
                      different_original_factor_columns=different,cases=answers),ensure_ascii=False))
