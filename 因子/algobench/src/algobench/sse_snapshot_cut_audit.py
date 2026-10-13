"""Exact simultaneous ten-level comparisons at cumulative-trade message cuts."""
from __future__ import annotations
from decimal import Decimal
import json
import numpy as np
import pandas as pd


def queue(value):
    text=str(value).strip()
    if text.startswith('['):parts=json.loads(text)
    else:parts=text.split('|') if text else []
    numbers=[int(Decimal(str(v))) for v in parts if str(v).strip()]
    if any(Decimal(str(v))!=int(Decimal(str(v))) for v in parts if str(v).strip()):raise ValueError('noninteger official queue')
    if len(numbers)>10 or any(v<0 for v in numbers):raise ValueError('invalid official ten-level queue')
    return tuple((numbers+[0]*10)[:10])


def timestamp(day,mdtime):
    digits=f'{int(mdtime):09d}'
    return pd.Timestamp(day+' '+digits[:2]+':'+digits[2:4]+':'+digits[4:6]+'.'+digits[6:])


class SnapshotCutAudit:
    def __init__(self,frame,day):
        self.day=day
        self.snapshots=[];self.targets={}
        self.raw_snapshots=len(frame)
        counts=frame.groupby(list(frame.columns),dropna=False,sort=False).size().rename('multiplicity').reset_index()
        frame=counts.sort_values('mdtime',kind='stable')
        for r in frame.itertuples(index=False):
            error=None
            try:
                quantities=(int(r.numtrades),int(r.totalvolumetrade))
                prices=tuple(queue(getattr(r,c)) for c in ('buypricequeue','buyorderqtyqueue','sellpricequeue','sellorderqtyqueue'))
            except (ValueError,TypeError,ArithmeticError) as exception:
                error=f'{type(exception).__name__}: {exception}';quantities=(-1,-1);prices=None
            item=dict(time=str(timestamp(day,r.mdtime)),cumulative_trades=quantities[0],cumulative_volume=quantities[1],
                      prices=prices,matched=False,field_error=error,multiplicity=int(r.multiplicity),candidate_positions=0,closest=None,best_distance=None)
            if error is None:self.targets.setdefault(quantities,[]).append(len(self.snapshots))
            self.snapshots.append(item)
        self.trades=self.volume=0

    def __call__(self,row,book):
        if row.etype=='trade':self.trades+=1;self.volume+=int(row.qty)
        candidates=self.targets.get((self.trades,self.volume),())
        if not candidates:return
        depth=[]
        for side in ('B','S'):
            prices,qty=book.depth(side,10)
            depth.extend((tuple((prices+[0]*10)[:10]),tuple((qty+[0]*10)[:10])))
        actual=tuple(depth)
        for i in candidates:
            item=self.snapshots[i];item['candidate_positions']+=1
            if actual==item['prices']:item['matched']=True
            difference=[]
            for side,offset in (('B',0),('S',2)):
                for level in range(10):
                    dp=actual[offset][level]-item['prices'][offset][level]
                    dq=actual[offset+1][level]-item['prices'][offset+1][level]
                    if dp or dq:difference.append(dict(side=side,level=level+1,price_delta=dp,quantity_delta=dq))
            distance=(len(difference),sum(abs(d['quantity_delta']) for d in difference),sum(abs(d['price_delta']) for d in difference))
            if item['best_distance'] is None or distance<tuple(item['best_distance']):
                item['best_distance']=distance
                item['closest']=dict(seq=int(row.seq),time=str(row.ts),differences=difference)

    def result(self,*,native_failure=None):
        failures=[];runs=[];current=[]
        def classification(item):
            return ('official_fields_unavailable' if item['field_error'] is not None else
                'native_replay_unavailable' if native_failure and item['cumulative_trades']>=self.trades else
                'missing_trade_interval' if item['candidate_positions']==0 else 'no_simultaneous_ten_level_state')
        for item in self.snapshots:
            if item['matched']:
                if current:runs.append(current);current=[]
            else:
                current.append(item)
                failure={k:v for k,v in item.items() if k not in ('prices','best_distance')}
                failure['classification']=classification(item)
                failures.append(failure)
        if current:runs.append(current)
        sustained=[]
        for run in runs:
            start,end=pd.Timestamp(run[0]['time']),pd.Timestamp(run[-1]['time'])
            classes={classification(x) for x in run}
            sustained.append(dict(first=str(start),last=str(end),seconds=float((end-start).total_seconds()),snapshots=len(run),
                                  classification='native_replay_unavailable' if 'native_replay_unavailable' in classes else
                                    'official_fields_unavailable' if 'official_fields_unavailable' in classes else
                                    'missing_trade_interval' if 'missing_trade_interval' in classes else 'no_simultaneous_ten_level_state',
                                  missing_message_evidence=len(run)>1 and end>start and classes.issubset({'missing_trade_interval','no_simultaneous_ten_level_state'})))
        return dict(date=self.day,snapshots=self.raw_snapshots,unique_frames=len(self.snapshots),
                    matched=sum(x['multiplicity'] for x in self.snapshots if x['matched']),
                    matched_unique=sum(x['matched'] for x in self.snapshots),
                    no_cumulative_interval=sum(x['multiplicity'] for x in self.snapshots if x['candidate_positions']==0 and x['field_error'] is None),
                    official_fields_unavailable=sum(x['multiplicity'] for x in self.snapshots if x['field_error'] is not None),
                    replayed_trades=self.trades,replayed_volume=self.volume,
                    mismatches=failures,sustained=sustained,native_failure=native_failure)
