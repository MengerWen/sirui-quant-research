"""Bounded shared Arrow inputs and continuous stock dispatch for forward checks."""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import time

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.arrow_stocks import stock_row_runs
from algobench.formal_exactness import canonical_table_frame
from sirui_trading_window import active_monotonic
from algobench.audits.server_inputs import sha, write
from sse_original_v2_models import admitted_workers, estimate_page_path
from sse_original_v2_pages import normalized

SCHEMA = 'sse-forward-shared-arrow-input-v1'


def prepare_page(job):
    source, digest, columns, directory, selected = job
    source = Path(source)
    if sha(source) != digest:
        raise ValueError('forward source page checksum differs')
    token = hashlib.sha256(json.dumps([digest, columns, SCHEMA,selected]).encode()).hexdigest()
    target = Path(directory) / (token + '.arrow')
    receipt = target.with_suffix('.json')
    started = active_monotonic()
    if receipt.exists() and target.exists():
        prior = json.loads(receipt.read_text())
        if (prior['source_sha256'] == digest and prior['input_columns'] == columns and prior['selected_codes']==selected
                and prior['schema'] == SCHEMA and sha(target) == prior['sha256']):
            return dict(prior, reused=True, seconds=active_monotonic()-started)
    table = pq.ParquetFile(source).read(columns=columns, use_threads=False)
    values = table['code'].combine_chunks().dictionary_encode()
    if values.null_count:
        raise ValueError('forward input has a null stock code')
    names = [normalized(code) for code in values.dictionary.to_pylist()]
    codes = pa.array(names).take(values.indices)
    table = table.set_column(table.schema.get_field_index('code'), 'code', codes)
    if selected is not None:
        table = table.filter(pc.is_in(table['code'],value_set=pa.array(selected)))
    runs = stock_row_runs(table)
    row_bytes = max(1, (table.nbytes + max(1,len(table))-1)//max(1,len(table)))
    temporary = target.with_suffix('.arrow.tmp')
    target.parent.mkdir(parents=True, exist_ok=True)
    with pa.OSFile(str(temporary), 'wb') as stream:
        with pa.ipc.new_file(stream, table.schema) as writer:
            writer.write_table(table)
    temporary.replace(target)
    result = dict(schema=SCHEMA, source_sha256=digest, input_columns=columns, selected_codes=selected, columns=list(table.column_names),
                  path=str(target), sha256=sha(target), bytes=target.stat().st_size,
                  rows=len(table), row_bytes=row_bytes, runs=runs)
    write(receipt, result)
    return dict(result, reused=False, seconds=active_monotonic()-started)


def prepare_inputs(manifests, models, model_work, directory, fields, *, workers=16,selected_codes=None):
    jobs = []
    labels = []
    schemas = {}
    for label in ('order', 'trade', 'cancel'):
        schemas[label] = manifests[label]['fields']
        for item in manifests[label]['files']:
            if selected_codes is not None and not any(item['code_range'][0]<=c<=item['code_range'][1] for c in selected_codes):continue
            labels.append(label)
            jobs.append((item['path'], item['sha256'], None, str(directory),selected_codes))
    for model in models:
        label = model['alternative']
        schemas[label] = ['code', *fields]
        for item in model['payloads']:
            local = Path(model_work)/'XSHG'/model['date']/label/Path(item['path']).name
            source = estimate_page_path(local, item['path'], item)
            labels.append(label)
            jobs.append((str(source), item['sha256'], ['code', *fields], str(directory),selected_codes))
    admitted, events = admitted_workers(workers, per_worker_bytes=1536*1024**2, fixed_bytes=2<<30)
    started = active_monotonic()
    with ProcessPoolExecutor(max_workers=admitted) as pool:
        pages = list(pool.map(prepare_page, jobs, chunksize=1))
    stocks = {label:{} for label in schemas}
    for label, page in zip(labels, pages, strict=True):
        for code, ranges in page['runs'].items():
            stocks[label].setdefault(code, []).append(dict(path=page['path'], ranges=ranges,
                bytes=sum(n for _,n in ranges)*page['row_bytes']))
    return stocks, schemas, dict(seconds=active_monotonic()-started,
        pages=len(pages), reused_pages=sum(p['reused'] for p in pages),
        shared_bytes=sum(p['bytes'] for p in pages), workers=admitted, resource_admission=events)


@lru_cache(maxsize=96)
def mapped_table(path):
    stream = pa.memory_map(path, 'r')
    return stream, pa.ipc.open_file(stream).read_all()


def stock_frame(pieces, columns, *, estimates=False):
    if not pieces:
        return pd.DataFrame(columns=[c for c in columns if not estimates or c!='code'])
    slices = []
    for piece in pieces:
        _, table = mapped_table(piece['path'])
        slices.extend(table.slice(start,n) for start,n in piece['ranges'])
    table = slices[0] if len(slices)==1 else pa.concat_tables(slices)
    if estimates:
        table = table.drop(['code'])
    return canonical_table_frame(table, arrow_int64_lists=estimates, use_threads=False)


def shared_stock(job):
    day, code, pieces, schemas, identity, out, submitted = job
    pa.set_cpu_count(1)
    started, cpu = active_monotonic(), time.process_time()
    tables = tuple(stock_frame(pieces[name], schemas[name]) for name in ('order','trade','cancel'))
    estimates = {name:stock_frame(pieces[name], schemas[name], estimates=True)
                 for name in schemas if name not in ('order','trade','cancel')}
    decoded = active_monotonic()
    from sse_original_v2_forward import forward_stock
    result = forward_stock((day, code, tables, estimates, identity, out))
    return result, dict(code=code, rows=sum(len(t) for t in tables),
        estimate_rows={k:len(v) for k,v in estimates.items()},
        queue_seconds=max(0,started-submitted), decode_seconds=decoded-started,
        matching_and_receipt_seconds=active_monotonic()-decoded,
        cpu_seconds=time.process_time()-cpu)


def run_stocks(day, codes, stocks, schemas, identity, out, *, workers=16):
    admitted, events = admitted_workers(workers, per_worker_bytes=1<<30, fixed_bytes=2<<30)
    jobs = []
    for code in codes:
        pieces = {name:by_code.get(code,[]) for name,by_code in stocks.items()}
        size = (32<<20) + 8*sum(p['bytes'] for values in pieces.values() for p in values)
        if size > (16<<30):
            raise MemoryError('one forward stock exceeds the bounded compute queue')
        jobs.append((size, code, pieces))
    # Large stocks start first; stock-local event order and integer totals do not depend on dispatch order.
    jobs.sort(key=lambda item:(-item[0],item[1]))
    results, timings, pending = [], [], {}
    reserved, peak = 0, 0
    iterator = iter(jobs)
    next_job = next(iterator,None)
    started, waiting = active_monotonic(), 0.
    with ProcessPoolExecutor(max_workers=admitted) as pool:
        while next_job is not None or pending:
            while next_job is not None and len(pending)<2*admitted and reserved+next_job[0] <= (16<<30):
                size, code, pieces = next_job
                future = pool.submit(shared_stock,(day,code,pieces,schemas,identity,str(out),active_monotonic()))
                pending[future] = size
                reserved += size
                peak = max(peak,reserved)
                next_job = next(iterator,None)
            before = active_monotonic()
            ready,_ = wait(pending,return_when=FIRST_COMPLETED)
            waiting += active_monotonic()-before
            for future in ready:
                reserved -= pending.pop(future)
                result,timing = future.result()
                results.append(result)
                timings.append(timing)
            if len(results)//100 != (len(results)-len(ready))//100:
                print(json.dumps(dict(date=day,computed_stocks=len(results),remaining=len(codes)-len(results))),flush=True)
    return results, dict(seconds=active_monotonic()-started, workers=admitted,
        resource_admission=events, reserved_queue_peak_bytes=peak, parent_wait_seconds=waiting,
        worker_cpu_seconds=sum(t['cpu_seconds'] for t in timings),
        worker_decode_seconds=sum(t['decode_seconds'] for t in timings),
        worker_matching_and_receipt_seconds=sum(t['matching_and_receipt_seconds'] for t in timings), stocks=timings)
