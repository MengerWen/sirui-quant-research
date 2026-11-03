"""从scope外按固定分钟节拍记录成本，不进入模型或数据路径。"""
import argparse
import json
import shlex
import subprocess
import time

DEFAULT_CONTROL='/home/wangly/.local/state/sirui/szse344-b5b-20261103-01a19f6f'


def query(control,exit_name):
    return '''import json,time,datetime
from pathlib import Path
c=Path(CONTROL_LITERAL);p=c/'operator-minute.jsonl'
if (c/EXIT_LITERAL).exists():
 print(json.dumps({'exit':json.loads((c/EXIT_LITERAL).read_text())}));raise SystemExit()
if not (c/'minute.jsonl').exists():
 print(json.dumps({'waiting':'first_resource_snapshot'}));raise SystemExit()
r=json.loads((c/'minute.jsonl').read_text().splitlines()[-1])
g=Path(r.get('scope','/sys/fs/cgroup/user.slice/user-1007.slice/user@1007.service/app.slice/guard-szse344-b5b-measure-r03-b8bc93b4.scope'))
if not g.exists():
 print(json.dumps({'waiting':'scope_shutdown'}));raise SystemExit()
now=time.monotonic();cpu=int(dict(s.split() for s in (g/'cpu.stat').read_text().splitlines())['usage_usec'])/1e6
prev=json.loads(p.read_text().splitlines()[-1]) if p.exists() else None
row=dict(monotonic=now,cpu_seconds=cpu,scope=str(g),memory_bytes=int((g/'memory.current').read_text()),peak_bytes=int((g/'memory.peak').read_text()),swap_bytes=int((g/'memory.swap.current').read_text()),utc=datetime.datetime.now(datetime.timezone.utc).isoformat())
row['effective_cores']=None if prev is None else (cpu-prev['cpu_seconds'])/(now-prev['monotonic'])
row['interval_seconds']=None if prev is None else now-prev['monotonic']
with p.open('a') as f:f.write(json.dumps(row)+'\\n')
u=[json.loads(s) for s in (c/'units.jsonl').read_text().splitlines()] if (c/'units.jsonl').exists() else []
b=json.loads((c/'budget.json').read_text())
print(json.dumps({'cores':row['effective_cores'],'interval':row['interval_seconds'],'memory_gib':row['memory_bytes']/1024**3,'peak_gib':row['peak_bytes']/1024**3,'swap_bytes':row['swap_bytes'],'rounds':r['model_rounds'],'completed':len(u),'stops':[(x['id'],x['stopped_iteration']) for x in u[-2:]],'remaining':b['limit_seconds']-now+b['started_monotonic']}))
'''.replace('CONTROL_LITERAL',repr(control)).replace('EXIT_LITERAL',repr(exit_name))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds',type=int,default=7200)
    parser.add_argument('--control',default=DEFAULT_CONTROL)
    parser.add_argument('--exit-name',default='measure-r03-exit.json')
    args=parser.parse_args()
    started=time.monotonic();next_tick=started
    while time.monotonic()-started<args.seconds:
        raw=subprocess.check_output(['ssh','-o','BatchMode=yes','sirui-server-wangly',
            '/usr/bin/python3.14 -c '+shlex.quote(query(args.control,args.exit_name))],timeout=30,text=True)
        row=json.loads(raw)
        print(json.dumps(row),flush=True)
        if 'exit' in row:return
        next_tick+=60
        time.sleep(max(0.,next_tick-time.monotonic()))
    raise SystemExit('observer elapsed bound reached')


if __name__=='__main__':main()
