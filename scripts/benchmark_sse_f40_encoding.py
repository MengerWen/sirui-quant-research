"""在已验收的 F40 派生表上比较 Parquet 字典编码，不读取原始三表。"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import time

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from algobench.artifact_io import ObjectPublication
from algobench.formal_f40_stages import local_f40_sources
from algobench.formal_factor_resources import observe_scope_resources
from benchmark_sse_h2_h3_speed import OUTPUT,CONTROL,HOT,persist
from calibrate_open5m_f40_stages import _load_sources
from run_sse_public340_calibration import Calibration,parse_args,check_signed,signed


def encode(table,dictionary):
    mark,cpu=time.perf_counter(),time.process_time()
    buffer=pa.BufferOutputStream()
    pq.write_table(table,buffer,compression='zstd',use_dictionary=dictionary)
    raw=buffer.getvalue()
    written=time.process_time()-cpu
    decoded=pq.ParquetFile(pa.BufferReader(raw)).read()
    cost=dict(write_cpu_seconds=written,read_cpu_seconds=time.process_time()-cpu-written,
        wall_seconds=time.perf_counter()-mark,bytes=len(raw))
    if not table.schema.equals(decoded.schema,check_metadata=True):
        raise ValueError('F40 encoding changed its schema or metadata')
    pd.testing.assert_frame_equal(table.to_pandas(),decoded.to_pandas(),check_exact=True)
    for name in table.column_names:
        before,after=table[name].combine_chunks(),decoded[name].combine_chunks()
        if pa.types.is_floating(before.type):
            valid=np.asarray(before.is_valid())
            if before.to_numpy(zero_copy_only=False)[valid].tobytes()!=after.to_numpy(zero_copy_only=False)[valid].tobytes():
                raise ValueError('F40 encoding changed floating bits: '+name)
    return cost


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--source',required=True)
    parser.add_argument('--date',default='2025-02-10')
    parser.add_argument('--label',required=True)
    args=parser.parse_args()
    if any(not re.fullmatch('[a-z0-9-]{1,64}',v) for v in (args.source,args.label)):
        parser.error('source and label must be bounded task names')
    if subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()!=args.expected_revision:
        raise ValueError('F40 encoding execution revision differs')
    resources=observe_scope_resources()
    if os.getuid()!=1005 or resources['cpu_cores']!=16 or resources['memory_max_bytes']!=100*1024**3:
        raise ValueError('F40 encoding requires the wenjie sixteen-core/100-GiB guard')
    hot=HOT/args.label;hot.mkdir(exist_ok=False)
    os.environ['SIRUI_F40_TEMP_ROOT']=str(hot)
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    pub=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    root=OUTPUT/args.source
    complete=check_signed(pub.read_json(root/'COMPLETE.json'))
    comparison=pub.read_json(OUTPUT/(args.source+'-comparison.json'))
    if check_signed(pub.read_json(root/'run_identity.json')).get('pair_native_execution') is not None:
        raise ValueError('F40 encoding requires the accepted Python source')
    if (not complete['timing_only'] or complete['formal_601_days_started'] or args.date not in complete['dates']
            or not comparison['passed'] or len(comparison['checks'])!=18):
        raise ValueError('F40 encoding requires a complete accepted bounded source')
    settings=parse_args(['--expected-revision',args.expected_revision,'--output',str(OUTPUT/args.label),
        '--control',str(CONTROL/args.label),'--hot',str(hot),'--dates',args.date,'--timing-only'])
    capacity=Calibration(settings).capacity()
    if capacity['known_write_bytes']+1024**2>capacity['envelope_bytes']:
        raise ValueError('F40 encoding metadata exceeds the timing envelope')
    path,source=_load_sources(root,[args.date],complete['revision'])[args.date]
    ordered=sorted(source['sources'],key=lambda row:(row['orders']+row['passive_trades'],row['code']))
    selected=[ordered[i] for i in sorted({0,len(ordered)//4,len(ordered)//2,3*len(ordered)//4,len(ordered)-2,len(ordered)-1})]
    if sum(row['bytes'] for row in source['sources'])>1024**3:
        raise ValueError('F40 encoding derived input exceeds one GiB')
    records=[]
    with local_f40_sources(path,source) as local:
        for item in selected:
            table=pq.ParquetFile(local/item['file']).read()
            dictionaries=[name for name in table.column_names if pa.types.is_string(table[name].type)]
            for repeat in range(3):
                variants=[('all',True),('strings',dictionaries),('plain',False)]
                if repeat%2:variants.reverse()
                for name,columns in variants:
                    records.append(dict(code=item['code'],repeat=repeat,variant=name,rows=len(table),
                        source_sha256=item['sha256'],**encode(table,columns)))
    result=signed(dict(revision=args.expected_revision,source_revision=complete['revision'],
        source_complete_sha256=complete['content_sha256'],date=args.date,records=records,
        resources=resources,passed=len(records)==9*len(selected),raw_doris_queries=0,
        raw_data_persisted=False,formal_601_days_started=False,purpose='derived_F40_encoding_selection'))
    persist(args.label+'.json',result)
    print(json.dumps(dict(passed=result['passed'],records=len(records),content_sha256=result['content_sha256'])),flush=True)

if __name__=='__main__':main()
