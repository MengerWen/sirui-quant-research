"""在已验收的 F40 派生表上比较 Parquet 字典编码，不读取原始三表。"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

import _bootstrap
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
    from sse_f40_exactness import assert_table_bits
    assert_table_bits(table,decoded)
    return cost


def prepared_source(pub,root,day,source,*,parameters=None,execution=None):
    from algobench.formal_f40_stages import PREPARED_SCHEMA
    from calibrate_open5m_f40_stages import _canonical
    if parameters is None:
        stages=check_signed(pub.read_json(root/'f40/f40_stages.json'))
        parameters=next(row['input_parameters'] for row in stages['stages'] if row['stage']=='anchor')
    identity=dict(schema=PREPARED_SCHEMA,facts=source['sources'],
        episode_wall_seconds=parameters['f40_episode_wall_seconds'],
        episode_event_gap=parameters['f40_episode_event_gap'],universe_hash=source['universe_hash'])
    if source.get('calibration_identity') is not None:identity['calibration_identity']=source['calibration_identity']
    if execution is None:
        execution=check_signed(pub.read_json(root/'run_identity.json'))['f40_date_schedule']
    if not execution.get('prepared_use_dictionary',True):identity['use_dictionary']=False
    key=hashlib.sha256(_canonical(identity)).hexdigest()
    path=root/'f40/f40_episode_cache'/('date='+day)/key/'manifest.json'
    manifest=pub.read_json(path)
    if (manifest['identity_sha256']!=key or manifest['source_business_revision']!=source['business_revision']
            or manifest['universe_hash']!=source['universe_hash']
            or {row['code'] for row in manifest['sources']}!={row['code'] for row in source['sources']}):
        raise ValueError('prepared encoding source differs from its accepted facts')
    return path,manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--source',required=True)
    parser.add_argument('--date',default='2025-02-10')
    parser.add_argument('--label',required=True)
    parser.add_argument('--table-kind',choices=('facts','prepared'),default='facts')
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
    if args.table_kind=='prepared':path,source=prepared_source(pub,root,args.date,source)
    ordered=sorted(source['sources'],key=lambda row:(row['orders']+row.get('passive_trades',row.get('episodes',0)),row['code']))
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
        source_complete_sha256=complete['content_sha256'],date=args.date,table_kind=args.table_kind,records=records,
        resources=resources,passed=len(records)==9*len(selected),raw_doris_queries=0,
        raw_data_persisted=False,formal_601_days_started=False,purpose='derived_F40_encoding_selection'))
    persist(args.label+'.json',result)
    print(json.dumps(dict(passed=result['passed'],records=len(records),content_sha256=result['content_sha256'])),flush=True)

if __name__=='__main__':main()
