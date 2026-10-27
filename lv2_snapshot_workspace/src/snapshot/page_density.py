"""Run-scoped paging hints containing only completed-day row/byte density."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import threading

from .account_sql import _open_lock
from .storage_policy import assert_allowed_derived_artifact

_LOCAL_LOCK=threading.Lock()


@contextmanager
def _history_lock(path):
    if os.name=='posix':
        import fcntl
        with _open_lock(path.with_suffix(path.suffix+'.lock')) as fd:
            fcntl.flock(fd,fcntl.LOCK_EX)
            yield
    else:
        with _LOCAL_LOCK:
            yield


def density_width(block_size,observations):
    limits=[block_size]
    for item in observations:
        if item['bytes']:
            limits.append(int((48<<20)*item['codes']/item['bytes']))
        if item['rows']:
            limits.append(int(800_000*item['codes']/item['rows']))
    return max(1,min(limits))


class PageDensityHistory:
    def __init__(self,path,shape):
        self.path=assert_allowed_derived_artifact(path,kind='telemetry')
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self.shape_sha256=hashlib.sha256(json.dumps(shape,sort_keys=True,separators=(',',':')).encode()).hexdigest()

    def starting_widths(self,blocks,default,day):
        with _history_lock(self.path):
            if not self.path.exists():
                return [default]*len(blocks),None
            if self.path.is_symlink() or self.path.stat().st_size>65536:
                raise ValueError('paging density history must be bounded metadata')
            value=json.loads(self.path.read_text())
        if (value.get('schema')!='completed-day-page-density-v1'
                or value.get('shape_sha256')!=self.shape_sha256 or value.get('date')==day):
            return [default]*len(blocks),None
        observations=value['blocks']
        if len(observations)!=len(blocks):
            raise ValueError('paging density block coverage differs')
        return [density_width(len(block),items) for block,items in zip(blocks,observations)],value['date']

    def record(self,day,blocks):
        value=dict(schema='completed-day-page-density-v1',shape_sha256=self.shape_sha256,date=day,blocks=blocks)
        payload=json.dumps(value,sort_keys=True,separators=(',',':'))
        if len(payload)>65536:
            raise ValueError('paging density metadata exceeded its budget')
        with _history_lock(self.path):
            temporary=self.path.with_name(self.path.name+f'.{os.getpid()}.{threading.get_ident()}.tmp')
            with temporary.open('x') as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(self.path)
