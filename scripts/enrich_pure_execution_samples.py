"""Add display-clock and bounded follower facts; no factor engines are invoked."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor,as_completed
import json
import multiprocessing
import os
from pathlib import Path
import time

import numpy as np
import pandas as pd
import run_sse_visible_substitution_acceptance as prior
from algobench.audits.visible_factors import read_receipt,save_receipt
from report_pure_execution_review import samples

common = prior.common
STORIES = {}


def worker(code):
    from algobench.event_windows import canonicalize_event_block,split_event_windows
    from algobench.formal_event_replay import build_formal_event_replay
    from _pure_execution_evidence import BookFacts
    start = time.perf_counter()
    raw,events,plan,facts,_ = prior.source.stock_inputs(code)
    prior.validate_stock_day(raw,events,plan,prior.source.REPLAY,common.DAY)
    windows = split_event_windows(canonicalize_event_block(events,window_spec=common.WINDOW))
    replay = build_formal_event_replay(windows,mode='fused',replay_options=prior.source.REPLAY,replay_plan=plan)
    book = BookFacts(raw,events,plan,facts,replay)
    orders = raw[0].set_index('order_id')
    cancels = raw[2].set_index(['order_id','seq'])
    clock_gaps = []
    missing_clock = 0
    for oid,fact in facts.loc[facts.has_add & facts.initial_quantity.gt(0)].iterrows():
        initial = book.trades.get(int(oid),raw[1].iloc[:0])
        initial = initial.loc[initial.seq.le(fact.initial_end_seq)]
        if initial.empty:
            missing_clock += 1
        else:
            clock_gaps.append((pd.Timestamp(initial.data_time.iloc[-1])-pd.Timestamp(orders.loc[oid].data_time)).total_seconds())
    results = []
    for story in STORIES[code]:
        new_time = pd.Timestamp(story['time'])
        opponent_rows = []
        for original in story.get('counterparties',[]):
            item = dict(original)
            oid = int(item['order_id'])
            fact = facts.loc[oid] if oid in facts.index else None
            display = pd.Timestamp(orders.loc[oid].data_time)
            if fact is not None and fact.has_add and fact.initial_quantity>0:
                initial = book.trades.get(oid,raw[1].iloc[:0])
                initial = initial.loc[initial.seq.le(fact.initial_end_seq)]
                display = pd.Timestamp(initial.data_time.iloc[-1]) if len(initial) else None
            item.update(entry_age_seconds=item.pop('resting_seconds'),display_time=str(display),
                displayed_age_seconds=(new_time-display).total_seconds() if display is not None else None,
                ord_type=str(orders.loc[oid].ord_type),
                original_quantity=float(orders.loc[oid].qty))
            opponent_rows.append(item)
        extra = dict(order_id=int(story['order_id']),member=story.get('member'),variant=story.get('variant'),
            counterparties=opponent_rows)
        old = story.get('old_order_id')
        seq = story.get('old_event_seq')
        if old is not None and seq is not None and (old,seq) in cancels.index:
            row = cancels.loc[(old,seq)]
            if isinstance(row,pd.DataFrame):
                row = row.iloc[0]
            extra['old_cancel_time'] = str(row.data_time)
        if 'historical_strength' in story:
            oid = int(story['order_id'])
            stamp = pd.Timestamp(orders.loc[oid].data_time)
            end = stamp+pd.Timedelta(seconds=3.11)
            life = book.life
            price = float(orders.loc[oid].price)*10000.
            display_price = facts.display_price.reindex(life.index)
            behind = display_price.lt(price) if story['side']=='B' else display_price.gt(price)
            alive = (pd.to_datetime(life.submit_ts).le(stamp)&pd.to_datetime(life.terminal_ts).ge(stamp)
                &life.submit_seq.lt(int(orders.loc[oid].seq))
                &(life.terminal_seq.isna()|life.terminal_seq.ge(int(orders.loc[oid].seq)))
                &facts.initial_end_seq.reindex(life.index).lt(int(orders.loc[oid].seq)).fillna(False)
                &life.side.eq(story['side'])&life.order_id.isin(facts.index[facts.has_add])&behind)
            followers = set(life.index[alive])
            future_cancel = raw[2].loc[raw[2].seq.gt(int(orders.loc[oid].seq))&pd.to_datetime(raw[2].data_time).ge(stamp)&pd.to_datetime(raw[2].data_time).le(end)]
            withdrawn = followers&set(future_cancel.order_id)
            future_trade = raw[1].loc[raw[1].seq.gt(int(orders.loc[oid].seq))&pd.to_datetime(raw[1].data_time).ge(stamp)&pd.to_datetime(raw[1].data_time).le(end)]
            filled = followers&(set(future_trade.bid_id)|set(future_trade.ask_id))
            complete = end<pd.Timestamp(common.DAY+' 09:35:00')
            statuses = dict(cancelled=len(withdrawn),filled_without_cancel=len(filled-withdrawn),
                no_cancel_or_trade=len(followers-withdrawn-filled) if complete else None,
                observed_no_cancel_or_trade=len(followers-withdrawn-filled),followup_complete=complete,followers=len(followers))
            extra['follower_actions'] = statuses
            extra.update(displayed_followers=len(followers),cancelled_followers=len(withdrawn),
                no_cancel_followers=len(followers-withdrawn) if complete else None)
        results.append(extra)
    return dict(code=code,stories=results,wall_seconds=time.perf_counter()-start,engine_calls=0,
        display_clocks=dict(partial_displayed_orders=len(clock_gaps)+missing_clock,missing=missing_clock,
            unequal_entry_and_display=sum(gap!=0 for gap in clock_gaps),
            maximum_absolute_gap_seconds=max((abs(gap) for gap in clock_gaps),default=0.)))


def main():
    global STORIES
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    args = parser.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        parser.error('wenjie only')
    selection = json.loads((args.root/'selection.json').read_text())
    records = [read_receipt(args.root/'stocks'/(r['code']+'.json.gz')) for r in selection['selected']]
    if any(r['status']!='completed' for r in records):
        raise ValueError('Enrichment requires completed bitwise-reviewed stocks')
    selected = (samples(records,'samples',('member','price_relation','swept_levels','pX_equals_order_price','hits_aggressor_residual','ord_type'))
        +samples(records,'retreat_samples',('member','variant'))+samples(records,'queue',('side',)))
    for row in selected:
        STORIES.setdefault(row['code'],[]).append(row)
    identity = common.prepare()
    for table in common.TABLES:
        common.TABLES[table] = common.TABLES[table].loc[common.TABLES[table].code.astype(str).isin(STORIES)].copy()
        common.INDICES[table] = common.TABLES[table].groupby('code',sort=False).indices
    with ProcessPoolExecutor(max_workers=min(16,len(STORIES)),mp_context=multiprocessing.get_context('fork')) as pool:
        results = list(pool.map(worker,sorted(STORIES)))
    save_receipt(args.root/'book-enrichment.json.gz',dict(records=results,identity=identity,
        engine_calls=0,scope='bounded selected samples; counterpart display clocks and follower events'))
    certificate = dict(records=[dict(code=r['code'],**r['display_clocks']) for r in results],identity=identity,
        engine_calls=0,scope='all initially executed displayed residual orders in selected stocks')
    (args.root/'display-clock-certificate.json').write_text(json.dumps(certificate,indent=2),encoding='utf-8')
    print(json.dumps(dict(stocks=len(results),stories=sum(len(r['stories']) for r in results),engine_calls=0)),flush=True)


if __name__=='__main__':
    main()
