"""从本机连续记录wangly成本scope，不进入模型或数据路径。"""
import argparse
import json
import shlex
import subprocess
import time

QUERY = "import json,time,datetime\nfrom pathlib import Path\nc=Path('/home/wangly/.local/state/sirui/szse344-b5b-20261103-01a19f6f');p=c/'operator-minute.jsonl'\ng=Path('/sys/fs/cgroup/user.slice/user-1007.slice/user@1007.service/app.slice/guard-szse344-b5b-measure-r03-b8bc93b4.scope')\nif not g.exists():\n print(json.dumps({'exit':json.loads((c/'measure-r03-exit.json').read_text()) if (c/'measure-r03-exit.json').exists() else 'scope_missing'}));raise SystemExit()\nnow=time.monotonic();cpu=int(dict(s.split() for s in (g/'cpu.stat').read_text().splitlines())['usage_usec'])/1e6\nprev=json.loads(p.read_text().splitlines()[-1]) if p.exists() else None\nrow=dict(monotonic=now,cpu_seconds=cpu,scope=g.name,memory_bytes=int((g/'memory.current').read_text()),peak_bytes=int((g/'memory.peak').read_text()),utc=datetime.datetime.now(datetime.timezone.utc).isoformat())\nrow['effective_cores']=None if prev is None else (cpu-prev['cpu_seconds'])/(now-prev['monotonic']);row['interval_seconds']=None if prev is None else now-prev['monotonic']\nwith p.open('a') as f:f.write(json.dumps(row)+'\\n')\nu=[json.loads(s) for s in (c/'units.jsonl').read_text().splitlines()] if (c/'units.jsonl').exists() else []\nr=json.loads((c/'minute.jsonl').read_text().splitlines()[-1]);b=json.loads((c/'budget.json').read_text())\nprint(json.dumps({'cores':None if row['effective_cores'] is None else round(row['effective_cores'],3),'interval':row['interval_seconds'],'memory_gib':round(row['memory_bytes']/1024**3,2),'peak_gib':round(row['peak_bytes']/1024**3,2),'rounds':r['model_rounds'],'completed':len(u),'stops':[(x['id'],x['stopped_iteration']) for x in u[-2:]],'remaining':round(7200-now+b['started_monotonic'],1)}))"

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds',type=int,default=7200)
    args=parser.parse_args()
    started=time.monotonic()
    while time.monotonic()-started<args.seconds:
        raw=subprocess.check_output(['ssh','sirui-server-wangly',
            '/usr/bin/python3.14 -c '+shlex.quote(QUERY)],timeout=30,text=True)
        row=json.loads(raw)
        print(json.dumps(row),flush=True)
        if 'exit' in row:return
        time.sleep(60)
    raise SystemExit('observer elapsed bound reached')

if __name__=='__main__':main()

