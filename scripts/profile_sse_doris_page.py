"""Capture one cold formal SSE page and its own session-scoped Doris profile."""
from __future__ import annotations

import argparse
import csv
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid
import urllib.request
import urllib.error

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


def metadata(sql, *, headers=False):
    command=gateway._mysql_command(login_path=gateway.DB_LOGIN_PATH,database=gateway.DB_NAME)
    if headers:
        command=[item for item in command if item!='--skip-column-names']
    with query_slot():
        process=subprocess.run(command,
            input=sql+'\n',text=True,capture_output=True,timeout=30)
    if len(process.stdout)>4<<20:
        raise ValueError('profile metadata exceeded its admitted limit')
    return dict(returncode=process.returncode,stdout=process.stdout,
        diagnostic=gateway._safe_diagnostic(process.stderr) if process.stderr else '')


def fetch_profile(query_id):
    tree=metadata("SHOW QUERY PROFILE '/"+query_id+"';")
    listing=bool(re.match(r'[0-9a-fA-F-]+\tQUERY\t',tree['stdout']))
    result=dict(query_id=query_id,sql_tree_status='summary_listing_only' if listing else 'profile_tree',
        sql_status=tree['returncode'],sql_diagnostic=tree['diagnostic'])
    texts=[] if listing else [tree['stdout']]
    frontend=metadata('SHOW FRONTENDS;',headers=True)
    if frontend['returncode']==0:
        rows=list(csv.DictReader(frontend['stdout'].splitlines(),delimiter='\t'))
        selected=next((row for row in rows if row.get('CurrentConnected','').lower() in ('true','yes','1')),None)
        if selected is None:
            result['http_status']='connected_frontend_unidentified'
        else:
            url='http://'+selected['Host']+':'+selected['HttpPort']+'/api/profile/text?query_id='+query_id
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(url,timeout=15) as response:
                    raw=response.read((4<<20)+1)
                    if len(raw)>4<<20:
                        raise ValueError('profile text exceeded its budget')
                    text=raw.decode()
                    if text.lstrip().startswith('{'):
                        value=json.loads(text)
                        result['http_status']=dict(transport=response.status,business_code=value.get('code'),
                            message=value.get('msg'),detail=value.get('data'))
                        if value.get('code')==0 and isinstance(value.get('data'),str):
                            texts.append(value['data'])
                    else:
                        result['http_status']=dict(transport=response.status)
                        texts.append(text)
            except urllib.error.HTTPError as error:
                result['http_status']=dict(transport=error.code,reason=error.reason)
            except Exception as error:
                result['http_status']=dict(error=str(error))
    else:
        result['http_status']='frontend_metadata_unavailable'
    result['profile_text']='\n'.join(texts)
    result['selected_counters']=[line for text in texts for line in text.splitlines() if re.search(
        r'(?:RowsRead|RawRowsRead|RowsReturned|KeyRange|ZoneMap|Zonemap|Remote.*Bytes|Local.*Bytes|Cache.*Hit)\s*:',line,re.I)]
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date',required=True)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--control',type=Path,required=True)
    parser.add_argument('--metadata-only',action='store_true')
    args=parser.parse_args()
    revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()
    if os.getuid()!=1005 or revision!=args.expected_revision:
        raise ValueError('profile requires wenjie and the published revision')
    if args.metadata_only:
        from run_sse_public340_calibration import check_signed
        source=check_signed(json.loads((args.control/'profile.json').read_text()))
        profiles=[fetch_profile(row['query_id']) for row in source['profiles']]
        result=signed(dict(schema_version='sse-doris-profile-access-summary-v1',revision=revision,
            source_sha256=source['content_sha256'],date=source['date'],sql=source['sql'],
            telemetry=source['telemetry'],retained_rows=source['retained_rows'],profiles=profiles,
            raw_queries_issued=0,scan_counters_observed=any(row['selected_counters'] for row in profiles)))
        durable_json(args.control/'profile-access-summary.json',result)
        print(json.dumps(result),flush=True)
        return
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
        profiles.append(fetch_profile(query_id))
    result['profiles']=profiles
    result['collection_status']='scan_counters_observed' if any(
        p['selected_counters'] for p in profiles) else 'scan_counters_unavailable'
    result=signed(result)
    durable_json(args.control/'profile.json',result)
    print(json.dumps(result),flush=True)


if __name__=='__main__':
    main()
