"""固定认证缓存与 v6，核对 DM 订单域、数量及投影差异。"""
from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
import os

import numpy as np
import pandas as pd

import run_sse_visible_substitution as source
from algobench.depth_match_panel import project_depth_match_events
from algobench.depth_match_factors import aggregate_depth_match
from algobench.audits.server_inputs import write


def audit_case(code):
    common=source.common
    raw,events,plan,facts,_=source.stock_inputs(code)
    original=project_depth_match_events(events,replay_plan=plan)
    captured=[]
    def aggregate(frame):
        captured.append(frame)
        return aggregate_depth_match(frame)
    with patch('algobench.depth_match_factors.aggregate_depth_match',aggregate):
        public,public_diag=common.public_depth_projection(original,events,facts)
    visible=captured[0]
    native,native_diag=aggregate_depth_match(original)
    order_ids=original.order_key.str.rsplit(':',n=1).str[-1].astype('int64')
    public_ids=visible.order_key.str.rsplit(':',n=1).str[-1].astype('int64')
    removed=original.loc[~order_ids.isin(public_ids)]
    matched=original.loc[order_ids.isin(public_ids)]
    matched_values,matched_diag=aggregate_depth_match(matched)
    o=matched.set_index('order_key');v=visible.set_index('order_key').reindex(o.index)
    differences={name:int((o[name]!=v[name]).sum()) for name in ('Q','submit_ns','A','E','R2','B1','excess_cancel')}
    removed_ids=order_ids.loc[~order_ids.isin(public_ids)].tolist()
    order=raw[0].set_index('order_id')
    examples=[]
    for oid in removed_ids[:20]:
        classification=plan.classifications.get(int(oid))
        examples.append(dict(order_id=int(oid),source_type=str(order.loc[oid,'ord_type']),
            source_qty=int(order.loc[oid,'qty']),source_time=str(order.loc[oid,'data_time']),
            classification={name:getattr(classification,name,None) for name in (
                'initial_quantity','published_remainder','has_visible_add','terminal_incomplete',
                'removed_cancel_seq','uncertain','ambiguous')} if classification is not None else None))
    return dict(code=code,replay=source.REPLAY.metadata(),
        native_projection_metadata=original.attrs,native=native,public=public,matched_native=matched_values,
        native_diagnostics=native_diag,public_diagnostics=public_diag,matched_native_diagnostics=matched_diag,
        native_orders=len(original),public_orders=len(visible),facts_orders=len(facts),removed_orders=len(removed),
        removed_order_ids=[int(x) for x in removed_ids],removed_examples=examples,
        common_order_field_differences=differences,new_queries=0,raw_rows_persisted=0)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--code',required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if os.environ.get('USER')!='wenjie':parser.error('只能在wenjie运行')
    common=source.common
    identity=common.prepare()
    common.ENGINE.config=replace(common.ENGINE.config,replay_options=source.REPLAY)
    write(args.output,dict(audit_case(args.code),identity=identity))
    print(str(args.output),flush=True)


if __name__=='__main__':
    main()
