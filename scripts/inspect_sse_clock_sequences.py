"""Inspect timestamp/sequence ordering in existing company-server observations."""
import argparse
import json
from pathlib import Path
import pandas as pd
import numpy as np


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--start',default='00:00:00')
    a=p.parse_args()
    result={}
    for market in ('sh','sz'):
        frame=pd.read_parquet(a.root/f'{market}-points.parquet')
        frame=frame.loc[frame.data_time.ge(pd.Timestamp('2026-06-30 '+a.start))]
        result[market]={}
        for channel,part in frame.groupby('channel_no'):
            curve=part.groupby('data_time').seq.max().sort_index()
            steps=np.diff(curve.to_numpy())
            neg=steps<0
            positions=np.flatnonzero(neg)[:8]
            result[market][int(channel)]=dict(points=len(curve),negative_steps=int(neg.sum()),
                total_negative_sequence=int(-steps[neg].sum()),largest_negative=int(-steps.min()),
                total_sequence_span=int(curve.iloc[-1]-curve.iloc[0]),
                examples=[dict(time_before=str(curve.index[i]),time_after=str(curve.index[i+1]),
                    sequence_before=int(curve.iloc[i]),sequence_after=int(curve.iloc[i+1])) for i in positions])
    (a.root/f'sequence-ordering-{a.start.replace(":", "")}.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result),flush=True)


if __name__=='__main__': main()
