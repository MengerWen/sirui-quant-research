import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import time

control=Path('/home/wangly/.local/state/sirui/szse344-b45-20261103-01a1901d')
name=sys.argv[1]
prefix='guard-szse344-'+name+'-'
start=time.monotonic()
last=half=sample=start
previous={}
external_cpu=0.
external={}
ticks=os.sysconf('SC_CLK_TCK')
unit=None
first=True
invalid=False
while time.monotonic()-start<21600:
    now=time.monotonic()
    end=control/(name+'-exit.json')
    if end.exists():
        row={'event':'exit','stage':name,'result':json.loads(end.read_text())}
        print(json.dumps(row),flush=True)
        break
    current={}
    for path in Path('/proc').iterdir():
        if not path.name.isdigit():continue
        try:
            pid=int(path.name)
            if path.stat().st_uid!=os.getuid():continue
            fields=(path/'stat').read_text().split(') ',1)[1].split()
            cpu=(int(fields[11])+int(fields[12]))/ticks
            cg=(path/'cgroup').read_text()
            current[pid]=cpu
            if prefix in cg:
                unit=next(part for part in cg.strip().split('/') if part.startswith(prefix))
            elif pid!=os.getpid() and previous:
                delta=max(0.,cpu-previous.get(pid,0.))
                external_cpu+=delta
                if delta:
                    command=(path/'cmdline').read_bytes().replace(b'\0',b' ').decode(errors='replace')
                    entry=external.setdefault(pid,{'pid':pid,'cpu_delta':0.,'command':command})
                    entry['cpu_delta']+=delta
        except (OSError,ValueError,IndexError):pass
    previous=current
    if now-sample>=5:
        if unit is not None and external_cpu/(now-sample)>(8 if name.startswith('b4-') else .5) and not invalid:
            stopped=subprocess.run(['systemctl','--user','stop',unit],capture_output=True,text=True) if unit else None
            row={'event':'invalidated_external_cpu','utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),
                 'stage':name,'interval':now-sample,'external':list(external.values()),'stop_unit':unit,
                 'stop_code':None if stopped is None else stopped.returncode}
            (control/(name+'-invalidation.json')).write_text(json.dumps(row,indent=2))
            print(json.dumps(row),flush=True)
            invalid=True
        external_cpu=0.;external={};sample=now
    if now-last>=55 or first:
        row={'event':'minute','utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'stage':name,
             'elapsed':now-start,'scope':unit,
             'processes':subprocess.check_output(['ps','-u','wangly','-o','pid,ppid,pcpu,rss,etimes,comm'],text=True)}
        if unit:
            raw=subprocess.run(['systemctl','--user','show',unit,'-p','ControlGroup','--value'],capture_output=True,text=True).stdout.strip()
            if raw:
                group=Path('/sys/fs/cgroup')/raw.lstrip('/')
                for field in ('memory.current','memory.peak','memory.events','cpu.stat','memory.swap.current'):
                    try:row[field]=(group/field).read_text().strip()
                    except OSError:pass
        with (control/'b3-monitor-minute.jsonl').open('a') as stream:stream.write(json.dumps(row)+'\n')
        print(json.dumps({k:v for k,v in row.items() if k!='processes'}),flush=True)
        if now-half>=1800 or first:
            with (control/'b3-progress-halfhour.jsonl').open('a') as stream:stream.write(json.dumps(row)+'\n')
            half=now
        first=False;last=now
    time.sleep(1)
else:
    print(json.dumps({'event':'monitor_bound_reached','stage':name}),flush=True)
