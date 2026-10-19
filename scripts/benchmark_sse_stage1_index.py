"""Measure fresh Q_equity index construction from retained channel inputs."""
from pathlib import Path
import time
import numpy as np
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import OLD, RUN, TABLES, load_raw, sha, write
from algobench.sse_channel_sequence import build_channel_index,ChannelSequenceIndex,EQUITY_CLOCK


def main():
    day='2026-06-30';root=OLD/('sse-input-'+day);out=RUN/'index-benchmark';out.mkdir(exist_ok=True)
    started=time.perf_counter();frames={t:load_raw(root,t) for t in TABLES};read_seconds=time.perf_counter()-started
    records=[]
    for ch in range(1,7):
        before=time.perf_counter()
        index=build_channel_index(frames['trade'],frames['order'],frames['cancel'],day=day,channel_no=ch,clock=EQUITY_CLOCK)
        build_seconds=time.perf_counter()-before
        retained=ChannelSequenceIndex.load(RUN/f'integrity/equity-{day}-channel-{ch}.npz',expected_clock=EQUITY_CLOCK)
        if not all(np.array_equal(getattr(index,k),getattr(retained,k)) for k in ['births','residuals','observed']):
            raise ValueError('fresh channel arrays differ from accepted observation source')
        before=time.perf_counter();path=out/f'channel-{ch}.npz';index.save(path)
        records.append(dict(channel_no=ch,build_seconds=build_seconds,save_seconds=time.perf_counter()-before,
            bytes=path.stat().st_size,arrays_equal=True,stock_messages=len(index.observed),identity=index.identity))
    write(out/'manifest.json',dict(date=day,clock=EQUITY_CLOCK,new_queries=0,cached_read_seconds=read_seconds,
        build_seconds=sum(r['build_seconds'] for r in records),save_seconds=sum(r['save_seconds'] for r in records),
        seconds=time.perf_counter()-started,records=records,scientific_sha256=sha(Path(__file__)),
        sources=[dict(table=t,path=str(root/(t+'-complete.json')),sha256=sha(root/(t+'-complete.json'))) for t in TABLES]))


if __name__=='__main__':main()
