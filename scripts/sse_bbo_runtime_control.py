"""在候选批边界调整已验收执行方式，并记录一次真实主线程分析。"""
from contextlib import nullcontext
import cProfile
import hashlib
import json
from pathlib import Path
import pstats
from unittest.mock import patch

from algobench import formal_bbo_matching as original
from algobench.durable_control import durable_json


class RuntimeBboControl:
    def __init__(self,control,*,profile_first=False,label='side'):
        self.root=Path(control)
        self.path=self.root/'bbo-execution.json'
        self.profile_first=profile_first
        self.profiled=False
        self.maximum_workers=None
        self.minimum_workers=1
        self.applied=None
        self.profile_path=None
        self.label=label

    def bind(self,grid):
        self.maximum_workers=grid.event_workers
        self.minimum_workers=getattr(grid,'minimum_event_workers',1)

    def summary(self):
        return dict(maximum_admitted_workers=self.maximum_workers,applied=self.applied,
            minimum_admitted_workers=self.minimum_workers,
            first_batch_profile=str(self.profile_path) if self.profile_path else None)

    def consume(self,grid,calculate):
        if self.maximum_workers is None:
            self.bind(grid)
        raw=self.path.read_bytes() if self.path.exists() else None
        if raw is not None and len(raw)>4096:
            raise ValueError('BBO执行配置超出4KiB边界')
        values=json.loads(raw) if raw is not None else dict(
            event_workers=self.maximum_workers,range_index_enabled=True)
        if set(values)!={'event_workers','range_index_enabled'}:
            raise ValueError('BBO执行配置只接受worker数和范围索引开关')
        workers=values['event_workers']
        if type(workers) is not int or not self.minimum_workers<=workers<=self.maximum_workers:
            raise ValueError('BBO执行worker超过本轮已准入数量')
        if type(values['range_index_enabled']) is not bool:
            raise ValueError('BBO范围索引开关必须是bool')
        applied=dict(values,configuration_sha256=hashlib.sha256(raw).hexdigest() if raw is not None else None)
        if grid.event_workers!=workers and hasattr(grid,'close_workers'):
            grid.close_workers()
        grid.event_workers=workers
        grid.prefer_direct_ranges=not values['range_index_enabled']
        if self.applied!=applied:
            self.applied=applied
            self.root.mkdir(parents=True,exist_ok=True)
            durable_json(self.root/('bbo-execution-applied-'+self.label+'.json'),self.summary())
            print(json.dumps(dict(event='bbo_execution_applied',**applied)),flush=True)
        dispatch=(nullcontext() if values['range_index_enabled'] else
            patch.object(original,'_INDEXED_MIN_CANDIDATES',2**63-1))
        with dispatch:
            if not self.profile_first or self.profiled:
                return calculate()
            profiler=cProfile.Profile()
            try:
                return profiler.runcall(calculate)
            finally:
                self.profiled=True
                try:
                    self._save_profile(profiler,applied)
                except Exception as error:
                    print(json.dumps(dict(event='bbo_profile_capture_error',error=repr(error))),flush=True)

    def _save_profile(self,profiler,applied):
        rows=[dict(file=k[0],line=k[1],function=k[2],primitive_calls=v[0],calls=v[1],
            self_seconds=v[2],cumulative_seconds=v[3]) for k,v in pstats.Stats(profiler).stats.items()]
        record=dict(main_thread_only=True,production_batch=True,execution=applied,
            self_time=sorted(rows,key=lambda x:x['self_seconds'],reverse=True)[:80],
            cumulative_time=sorted(rows,key=lambda x:x['cumulative_seconds'],reverse=True)[:80])
        self.profile_path=self.root/('first-bbo-batch-profile-'+self.label+'.json')
        durable_json(self.profile_path,record)
        durable_json(self.root/('bbo-execution-applied-'+self.label+'.json'),self.summary())
        print(json.dumps(dict(event='bbo_first_batch_profile_complete',path=str(self.profile_path))),flush=True)
