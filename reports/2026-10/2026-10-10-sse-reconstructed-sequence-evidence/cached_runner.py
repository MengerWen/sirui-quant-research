"""Run the archived factor experiment with shared, hash-verified channel inputs."""
from __future__ import annotations
from dataclasses import replace
import json
import os
from pathlib import Path
import runpy
import sys
import time

MAIN=Path(__file__).resolve().parents[3]
EXPERIMENT=Path(os.environ['SIRUI_REPO_ROOT'])
sys.path.insert(0,str(EXPERIMENT/'因子/algobench/src'))
sys.path.insert(0,str(EXPERIMENT/'lv2_snapshot_workspace/src'))
sys.path.insert(0,str(Path(__file__).parent))
import algobench
from algobench.paths import ensure_reuse_paths
assert Path(algobench.__file__).resolve().parent==EXPERIMENT/'因子/algobench/src/algobench'
ensure_reuse_paths()
from collect_inputs import load,sha,write
from snapshot import query_plan,scheduler
from snapshot.io import data_time_intervals_fingerprint
from snapshot.query_plan import RawCodeFrames,QueryTelemetry
import pandas as pd

raw=Path(os.environ['SIRUI_R10_RAW'])
receipt=json.loads((raw/'receipt.json').read_text())
for r in receipt['files']:
    if sha(Path(r['path']))!=r['sha256']:raise ValueError('shared raw input changed')
output=Path(sys.argv[sys.argv.index('--output-root')+1]);output.mkdir(parents=True,exist_ok=True)
publication=Path(os.environ['SIRUI_R10_PUBLICATION'])
write(output/'clock_identity.json',dict(clock='sse-reconstructed-seq-v1' if os.environ['SIRUI_R10_MODE']=='R10' else 'native-per-stock-birth',
    kappa_enabled=False,input_receipt_sha256=sha(raw/'receipt.json'),publication_identity_sha256=sha(publication/'identity.json'),
    code_version={str(p.relative_to(MAIN) if p.is_relative_to(MAIN) else p.relative_to(EXPERIMENT)):sha(p) for p in [Path(__file__),
        Path(__file__).parent/'channel_roundtrip.py',EXPERIMENT/'因子/algobench/src/algobench/sse_order_flow.py',
        EXPERIMENT/'因子/algobench/src/algobench/sse_channel_sequence.py']},cache_reuse_roots=[]))

def cached(plan,*,telemetry_sink=None,**kwargs):
    start=time.perf_counter()
    fields={table:load(raw,table).loc[:,list(plan.code_range_spec(table,plan.codes[:1]).columns)] for table in plan.tables}
    selected={table:{str(c):f for c,f in frame.loc[frame.code.isin(plan.codes)].groupby('code',sort=False)} for table,frame in fields.items()}
    rows={t:sum(len(f) for f in group.values()) for t,group in selected.items()}
    counts={t:len(group) for t,group in selected.items()}
    for code in plan.codes:
        tables={t:g.pop(code,pd.DataFrame(columns=fields[t].columns)) for t,g in selected.items()}
        yield RawCodeFrames(plan.date,code,tables['order'],tables['trade'],tables['cancel'])
    if telemetry_sink:
        for table in plan.tables:
            intervals=tuple(plan.data_time_intervals_by_table.get(table,()))
            telemetry_sink(QueryTelemetry(date=plan.date,table=table,code_count=counts[table],
                rows=rows[table],bytes_read=0,first_row_seconds=0.,elapsed_seconds=time.perf_counter()-start,
                peak_rss_bytes=0,planned_tables=plan.tables,data_time_upper_bound=plan.data_time_upper_bound,
                data_time_intervals=intervals,data_time_intervals_fingerprint=data_time_intervals_fingerprint(intervals),
                query_pushdown_fallback=False,read_rows=rows[table],retained_rows=rows[table],discarded_rows=0,
                table_parallelism=1,query_count=0,parser_threads_per_query=4))

query_plan.iter_raw_day_by_code=cached
scheduler.iter_raw_day_by_code=cached
# The archived hook imports this module in workers as well as the parent process.
hook=EXPERIMENT/'因子/algobench/src/algobench/szse_sse_roundtrip.py'
hook.write_text('import sys\nsys.path.insert(0,'+repr(str(Path(__file__).parent))+')\nfrom channel_roundtrip import roundtrip_from_environment\n',encoding='utf-8')
import algobench.szse_sse_roundtrip as szse_sse_roundtrip
from channel_roundtrip import roundtrip_from_environment
szse_sse_roundtrip.roundtrip_from_environment=roundtrip_from_environment
sys.argv=[str(EXPERIMENT/'scripts/run_open5m_raw_bank.py'),*sys.argv[1:]]
try:
    runpy.run_path(sys.argv[0],run_name='__main__')
except SystemExit as error:
    if error.code not in (None,0):raise
log_root=Path(os.environ['SIRUI_R10_ADAPTER_LOG_DIR'])
records=[json.loads(p.read_text()) for p in sorted(log_root.glob('*.json'))]
if len({(r['date'],r['code']) for r in records})!=len(records):
    raise ValueError('duplicate adapter completion identity')
(output/'roundtrip.jsonl').write_text(''.join(json.dumps(r,default=str)+'\n' for r in records),encoding='utf-8')
