"""同股不同回放版本的精确F40输入复用，只驻留内存。"""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict
import json
from unittest.mock import patch


@contextmanager
def matching_reuse(*, max_bytes=64<<20):
    from algobench import formal_f40_stages as stages
    from algobench.formal_f40_cache import _frame_hash,EPISODE_COLUMNS,ORDER_COLUMNS
    from algobench.formal_f40_execution import current_f40_execution
    original=stages.match_f40_sources
    entries={}
    stats=dict(calls=0,hits=0,misses=0,retained_bytes=0,max_bytes=max_bytes)
    def matching(episodes,orders,parameters,*,raw_units_per_tick):
        stats['calls']+=1
        key=(current_f40_execution().stock,_frame_hash(episodes,EPISODE_COLUMNS),_frame_hash(orders,ORDER_COLUMNS),
             json.dumps(asdict(parameters),sort_keys=True,allow_nan=False),float(raw_units_per_tick))
        if key in entries:
            stats['hits']+=1
            matches,counts=entries[key]
            return matches.copy(deep=True),deepcopy(counts)
        stats['misses']+=1
        matches,counts=original(episodes,orders,parameters,raw_units_per_tick=raw_units_per_tick)
        size=int(matches.memory_usage(index=True,deep=True).sum())+len(json.dumps(counts,default=str).encode())
        if stats['retained_bytes']+size<=max_bytes:
            entries[key]=(matches.copy(deep=True),deepcopy(counts))
            stats['retained_bytes']+=size
        return matches,counts
    with patch.object(stages,'match_f40_sources',matching):
        try:yield stats
        finally:entries.clear()
