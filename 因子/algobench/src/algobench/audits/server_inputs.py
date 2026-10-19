"""Bounded, recoverable company-server inputs for the XSHG first stage."""
from __future__ import annotations
from dataclasses import asdict, replace
import hashlib
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from algobench.paths import WORKSPACE_ROOT as ROOT, ensure_reuse_paths

# 数据根目录可配置，源码依赖始终跟随当前导入的检出。
_CHECKOUT_ROOT = Path(__file__).resolve().parents[5]
ensure_reuse_paths(
    lowlat_src=_CHECKOUT_ROOT / '因子/lowlat/src',
    snapshot_src=_CHECKOUT_ROOT / 'lv2_snapshot_workspace/src',
    prefer=True,
)
import pandas as pd
from algobench.config import load_config
from algobench.formal_reference import load_formal_universe
from snapshot import bounded_page_io as bounded
from snapshot.io import StreamMetrics, load_table_code_range
from snapshot.query_plan import QueryPlan

OLD = Path('/home/wenjie/hdd-store/outputs/sirui/sse-reconstructed-seq-20261010')
RUN = Path('/home/wenjie/hdd-store/outputs/sirui/sse-stage1-20261011')
TABLES = ('order', 'trade', 'cancel')
SAMPLE = ROOT / 'reports/2026-10/2026-10-10-sse-structural-calibration-plan-evidence/sample-proposal.json'

def sha(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()

def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    def clean(v):
        if isinstance(v,dict):return {str(k):clean(x) for k,x in v.items()}
        if isinstance(v,(list,tuple)):return [clean(x) for x in v]
        if isinstance(v,float) and not math.isfinite(v):return None
        if hasattr(v,'item'):return clean(v.item())
        return v
    tmp.write_text(json.dumps(clean(value), indent=2, allow_nan=False, default=str) + '\n', encoding='utf-8')
    tmp.replace(path)

def cfg():
    return load_config(ROOT / '因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml')

def universe(day, market='XSHG'):
    return load_formal_universe(cfg(), [day], exchanges=(market,))

class Budget:
    def __init__(self, root=RUN):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'budget.json'
        self.lock = threading.RLock()
        self.pending = 0
        self.value = json.loads(self.path.read_text()) if self.path.exists() else {
            m: dict(query_count=0, bytes_read=0, read_rows=0, retained_rows=0,
                    max_queries=n, max_bytes=b)
            for m, n, b in [('XSHG',1200,15_000_000_000),('XSHE',50,2_000_000_000)]}

    def reserve(self, market='XSHG'):
        with self.lock:
            b = self.value[market]
            if b['query_count'] + self.pending >= b['max_queries'] or b['bytes_read'] + (self.pending + 1) * ((64 << 20) + 1) > b['max_bytes']:
                raise RuntimeError('AUTHORIZED_QUERY_BUDGET_EXHAUSTED ' + json.dumps(b))
            self.pending += 1

    def record(self, row, market='XSHG'):
        with self.lock:
            self.pending -= 1
            b = self.value[market]
            for key in ('query_count','bytes_read','read_rows','retained_rows'):
                b[key] += row.get(key, 0)
            with (self.root / 'queries.jsonl').open('a', encoding='utf-8') as f:
                f.write(json.dumps(dict(row, market=market), default=str) + '\n')
            write(self.path, self.value)

    def install(self, stage):
        real = bounded._read_one
        def accounted(spec, **kw):
            self.reserve()
            before = asdict(kw['metrics'])
            started = time.perf_counter()
            status = 'complete'
            try:
                return real(spec, **kw)
            except Exception:
                status = 'failed'
                raise
            finally:
                after = asdict(kw['metrics'])
                delta = {k: after[k]-before[k] for k in after}
                self.record(dict(delta, stage=stage, date=spec.date, table=spec.table,
                                 code_range=spec.code_range, status=status,
                                 call_seconds=time.perf_counter()-started))
        bounded._read_one = accounted

def load_raw(root, table, columns=None, codes=None):
    root = Path(root)
    m = json.loads((root / f'{table}-complete.json').read_text())
    parts = []
    for item in m['files']:
        if codes and not any(item['code_range'][0] <= c <= item['code_range'][1] for c in codes):
            continue
        if sha(item['path']) != item['sha256']:
            raise ValueError('source cache hash mismatch')
        f = pd.read_parquet(item['path'], columns=columns)
        if codes:
            f = f.loc[f.code.astype(str).isin(codes)]
        parts.append(f)
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=columns or m['fields'])

def collect(day, out, fields, *, selected=None, all_codes=True, bounds=(400000,999999), selected_page_width=1, tables=TABLES):
    """Complete nonoverlapping ranges; pages keep actual members in each range."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    if isinstance(selected_page_width, bool) or not isinstance(selected_page_width, int) or not 1 <= selected_page_width <= 512:
        raise ValueError('selected_page_width must be an integer in 1..512')
    seed = sorted(selected or universe(day).code.astype(str).unique())
    seed = [c for c in seed if bounds[0] <= int(c) <= bounds[1]]
    plan = QueryPlan.for_research(day, seed, tables=TABLES, columns_by_table=fields,
                                  data_time_upper_bound=f'{day} 09:35:00')
    started = time.perf_counter()
    for table in tables:
        manifest = out / f'{table}-complete.json'
        if manifest.exists():
            old = json.loads(manifest.read_text())
            if old['date'] != day or old['fields'] != list(fields[table]):
                raise ValueError('raw cache identity mismatch')
            for item in old['files']:
                if sha(item['path']) != item['sha256']:
                    raise ValueError('raw cache payload mismatch')
            continue
        position, width, left, page = 0, 80 if all_codes else selected_page_width, bounds[0] if all_codes else int(seed[0]), 0
        items = []
        while position < len(seed):
            chosen = seed[position:position+width]
            position += len(chosen)
            if all_codes:
                right = bounds[1] if position == len(seed) else (int(chosen[-1])+int(seed[position]))//2
            else:
                left, right = int(chosen[0]), int(chosen[-1])
            kept = tuple(f'{n:06}' for n in range(left, right+1)) if all_codes else tuple(chosen)
            spec = replace(plan.code_range_spec(table, chosen), codes=kept,
                           code_range=(f'{left:06}',f'{right:06}'), data_time_intervals=())
            path = out / f'{table}-page-{page:04}.parquet'
            receipt = path.with_suffix('.json')
            if receipt.exists():
                row = json.loads(receipt.read_text())
                if row['code_range'] != list(spec.code_range) or sha(path) != row['sha256']:
                    raise ValueError('page cache identity mismatch')
            else:
                metrics = StreamMetrics()
                frames = load_table_code_range(spec, arrow_threads=4, metrics=metrics)
                f = pd.concat(list(frames.values()), ignore_index=True) if frames else pd.DataFrame(columns=fields[table])
                f.to_parquet(path, index=False)
                row = dict(path=str(path), sha256=sha(path), bytes=path.stat().st_size,
                           rows=len(f), code_range=list(spec.code_range), metrics=asdict(metrics))
                write(receipt, row)
            items.append(row)
            m = row['metrics']
            limits = [512]
            if m['bytes_read']: limits.append(int((48<<20)*len(chosen)/m['bytes_read']))
            if m['read_rows']: limits.append(int(800000*len(chosen)/m['read_rows']))
            width = max(1, min(limits)) if all_codes else selected_page_width
            left, page = right+1, page+1
        write(manifest, dict(date=day, fields=list(fields[table]), files=items))
    write(out / ('receipt.json' if tuple(tables)==TABLES else '-'.join(tables)+'-receipt.json'), dict(date=day, fields=fields, selected=selected, all_codes=all_codes,selected_page_width=selected_page_width,
                                    seconds=time.perf_counter()-started, code_sha256=sha(Path(__file__))))

def bounded_snapshot_sql(sql, columns, budget, *, stage, day=None):
    """Fixed snapshot schema/read queries with the same account limits as L2."""
    from snapshot import io as gateway
    from sirui_trading_window import ActiveTimer
    budget.reserve()
    metrics = dict(query_count=1, bytes_read=0, read_rows=0, retained_rows=0,
                   stage=stage, date=day, table='snapshot', sql_sha256=hashlib.sha256(sql.encode()).hexdigest())
    raw = None
    started = time.perf_counter()
    try:
        lock_started = time.perf_counter()
        with bounded.query_slot():
            metrics['sql_lock_wait_seconds'] = time.perf_counter()-lock_started
            while (wait := bounded.seconds_until_page_allowed(120.)) > 0:
                time.sleep(min(wait,60.))
            p = subprocess.Popen(['mysql','--login-path=l2','--database=l2','--batch','--quick',
                                  '--skip-column-names','--default-character-set=utf8mb4'],
                                 stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)
            stderr = gateway._StderrDrain(p.stderr)
            stderr.start()
            raw = bounded._BudgetRaw(p.stdout, started=time.perf_counter(), max_bytes=64<<20, max_rows=1_000_000)
            timer = ActiveTimer(120., p.kill)
            timer.daemon = True
            timer.start()
            completed = False
            try:
                p.stdin.write((sql+'\n').encode())
                p.stdin.close()
                data = io.BufferedReader(raw,buffer_size=1<<20).read()
                completed = True
            finally:
                timer.cancel()
                if not completed and p.poll() is None: gateway._terminate_process(p)
                code = p.wait()
                stderr.join()
            if code:
                raise gateway.DorisQueryError(gateway._safe_diagnostic(stderr.text()))
        if not data:
            return pd.DataFrame(columns=columns)
        f = pd.read_csv(io.BytesIO(data), sep='\t', names=columns, dtype=str, quoting=3, keep_default_na=False)
        metrics['retained_rows'] = len(f)
        return f
    finally:
        metrics.update(bytes_read=raw.bytes_read if raw else 0, read_rows=raw.lines if raw else 0,
                       call_seconds=time.perf_counter()-started)
        budget.record(metrics)
