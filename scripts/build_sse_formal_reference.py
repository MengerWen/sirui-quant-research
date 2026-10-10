"""Build XSHG PIT reference only; no factor computation or scoring."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
import pandas as pd
from algobench.anchors.sse_reference import build_reference


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--calendar',type=Path,required=True)
    p.add_argument('--start',default='2024-01-02')
    p.add_argument('--end',default='2026-06-30')
    p.add_argument('--days',nargs='+')
    p.add_argument('--pilot-codes',action='store_true')
    a=p.parse_args()
    calendar=pd.read_parquet(a.calendar).date.astype(str)
    days=a.days or sorted(calendar.loc[calendar.between(a.start,a.end)].unique())
    if set(days).difference(calendar): raise ValueError('requested date is not in the accepted calendar')
    result=build_reference(a.root,days,revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
        source_calendar=a.calendar,ranges=(('600000','600079'),('688000','688079')) if a.pilot_codes else None)
    print(json.dumps({k:v for k,v in result.items() if k not in ('months','telemetry')}),flush=True)


if __name__=='__main__': main()
