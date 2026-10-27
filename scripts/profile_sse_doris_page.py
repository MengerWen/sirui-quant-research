"""Capture one cold formal SSE page and its own session-scoped Doris profile."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid

import _bootstrap
from algobench.audits.server_inputs import Budget
from algobench.durable_control import durable_json
from algobench.formal_sse_inputs import context_plan
from snapshot import io as gateway
from snapshot.account_sql import query_slot
from run_sse_public340_calibration import record_day_read, signed, REPO


class PrefixWriter:
    def __init__(self,stream,prefix):
        self.stream,self.prefix=stream,prefix

    def write(self,value):
        prefix,self.prefix=self.prefix,b''
        self.stream.write(prefix)
        return self.stream.write(value)

    def close(self):
        self.stream.close()


def metadata(sql):
    with query_slot():
        process=subprocess.run(gateway._mysql_command(login_path=gateway.DB_LOGIN_PATH,database=gateway.DB_NAME),
            input=sql+'\n',text=True,capture_output=True,timeout=30)
    if len(process.stdout)>4<<20:
        raise ValueError('profile metadata exceeded its admitted limit')
    return dict(returncode=process.returncode,stdout=process.stdout,
        diagnostic=gateway._safe_diagnostic(process.stderr) if process.stderr else '')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date',required=True)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--control',type=Path,required=True)
    args=parser.parse_args()
    revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()
    if os.getuid()!=1005 or revision!=args.expected_revision:
        raise ValueError('profile requires wenjie and the published revision')
    args.control.mkdir(parents=True,exist_ok=False)
    budget=Budget(args.control/'query-budget')
    budget.value['XSHG'].update(max_queries=3,max_bytes=150_000_000)
    budget.install('sse-one-cold-page-doris-profile')
    plan=context_plan(args.date)
    spec=plan.code_range_spec('order',plan.code_range_pages()[0])
    marker='sse_profile_'+uuid.uuid4().hex
    if not record_day_read(args.control.parent/'cold-read-ledger.json',args.date):
        raise ValueError('profile date has already been read by this task')
    launched=[]
    def profiled_process(command,**kwargs):
        if len(launched)>=2:
            raise ValueError('Doris profiling is limited to two formal SQL pages')
        process=subprocess.Popen([*command,'--comments'],**kwargs)
        process.stdin=PrefixWriter(process.stdin,
            ('SET enable_profile=true; SET profile_level=2; /* '+marker+' */\n').encode())
        launched.append(process.pid)
        return process
    metrics=gateway.StreamMetrics()
    result=dict(schema_version='sse-cold-page-doris-profile-v1',revision=revision,date=args.date,
        sql=gateway.build_select_sql(spec),marker=marker,session_settings=dict(enable_profile=True,profile_level=2))
    try:
        frames=gateway.load_table_code_range(spec,popen_factory=profiled_process,metrics=metrics,arrow_threads=4)
        result.update(page_status='passed',retained_rows=sum(len(frame) for frame in frames.values()))
        del frames
    except Exception as error:
        result.update(page_status='failed',error=str(error))
    result['telemetry']=asdict(metrics)
    result['profiled_sql_processes']=len(launched)
    observed=metadata('SHOW QUERY PROFILE;')
    result['profile_list_status']={key:value for key,value in observed.items() if key!='stdout'}
    own=[line for line in observed['stdout'].splitlines() if marker in line]
    result['own_profile_rows']=own
    if not own:
        time.sleep(.5)
        observed=metadata('SHOW QUERY PROFILE;')
        own=[line for line in observed['stdout'].splitlines() if marker in line]
        result['own_profile_rows']=own
    profiles=[]
    for row in own[:2]:
        query_id=row.split('\t')[0]
        if not re.fullmatch('[0-9a-fA-F-]{16,80}',query_id):
            raise ValueError('unrecognized own profile identifier')
        tree=metadata("SHOW QUERY PROFILE '/"+query_id+"';")
        profiles.append(dict(query_id=query_id,tree=tree,
            selected_counters=[line for line in tree['stdout'].splitlines() if re.search(
                'RowsRead|RawRowsRead|RowsReturned|KeyRange|ZoneMap|Zonemap|Remote|LocalBytes|Cache|Hit|data_time',line,re.I)]))
    result['profiles']=profiles
    result['collection_status']='profile_tree_observed' if any(
        p['tree']['returncode']==0 and p['tree']['stdout'] for p in profiles) else 'profile_unavailable'
    result=signed(result)
    durable_json(args.control/'profile.json',result)
    print(json.dumps(result),flush=True)


if __name__=='__main__':
    main()
