"""Relay approved wangly projection files through the local task directory."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path, PurePosixPath
import shlex
import subprocess
import threading
import time

from transfer_factor_candidates_batch1b import hash_file

BEIJING=timezone(timedelta(hours=8))
CGROUP='/sys/fs/cgroup/user.slice/user-1007.slice/user@1007.service/app.slice/'
TARGET='/home/wenjie/hdd-store/scratch/sirui/factor-candidates/round18-a'


def transfer_window(now):
    """Return protected-window wait seconds and a conservative per-hop byte rate."""
    now=now.astimezone(BEIJING)
    if now.weekday()>=5:return 0,None
    start=now.replace(hour=8,minute=50,second=0,microsecond=0)
    end=now.replace(hour=9,minute=35,second=0,microsecond=0)
    if start<=now<end:return (end-now).total_seconds(),None
    if end<=now<now.replace(hour=15,minute=0,second=0,microsecond=0):return 0,600_000
    return 0,None


def inventory_from_projection(projection,request,relay):
    if not projection['complete']:raise ValueError('source projection is incomplete')
    records=projection['records']
    if len(records)!=683+len(request['copy_files']):raise ValueError('source projection count differs')
    files=[]
    for record in records:
        source=PurePosixPath(record['path'])
        if source.parent.parent!=PurePosixPath('/tmp') or not source.parent.name.startswith('wangly-fc-round18-a-'):
            raise ValueError('relay can read only prepared task files')
        files.append({**record,'target':TARGET+'/'+source.name,'local':str(relay/source.name)})
    if sum(r['bytes'] for r in records)+request['already_transferred_unique_bytes']>3<<30:
        raise ValueError('aggregate transfer payload exceeds three GiB')
    return dict(files=files,already_transferred_unique_bytes=request['already_transferred_unique_bytes'])


class Priority:
    def __init__(self,root):
        self.root=root;self.stop=threading.Event();self.reason=None;self.finished=threading.Event()
        self.process=None
        self.thread=threading.Thread(target=self.watch,daemon=True)
    def watch(self):
        while not self.finished.is_set():
            try:
                result=subprocess.run(['ssh','-T','sirui-server-wangly',
                    'ls -d '+CGROUP+'guard-*b6*.scope '+CGROUP+'guard-*stage2*.scope '+CGROUP+'guard-*w5*.scope'],
                    capture_output=True,text=True,timeout=25)
                if result.stdout.strip() or result.returncode not in (0,1,2):
                    self.reason='model scope appeared or priority could not be verified';self.stop.set()
                    if self.process is not None and self.process.poll() is None:self.process.terminate()
                    return
            except Exception as error:
                self.reason=str(error);self.stop.set();return
            self.finished.wait(60)
    def check(self):
        if (self.root/'stop-transfer').exists():self.reason='local controller requested yield';self.stop.set()
        if self.stop.is_set():raise RuntimeError(self.reason)
    def pause(self):
        while True:
            self.check();wait,rate=transfer_window(datetime.now(BEIJING))
            if not wait:return rate
            time.sleep(min(1,wait))
    def close(self):self.finished.set();self.thread.join(timeout=30)


def event(root,**value):
    value={'at':datetime.now(BEIJING).isoformat(),**value}
    with (root/'relay-events.jsonl').open('a',encoding='utf-8') as stream:stream.write(json.dumps(value)+'\n')
    print(json.dumps(value),flush=True)


class SourceConnectionError(RuntimeError):pass


def source_pid(process):
    line=process.stdout.readline(8193)
    if line.startswith(b'FC_COPY_PID=') and line.strip()[12:].isdigit():
        return int(line.strip()[12:])
    if process.poll() is None:process.terminate()
    process.wait(timeout=30)
    raise SourceConnectionError('SSH did not start the copy protocol: '+line.decode('utf-8',errors='replace').strip())


def source_files(inventory,root,priority):
    unique={r['local']:r for r in inventory['files']}
    for i,row in enumerate(unique.values(),1):
        priority.pause();target=Path(row['local']);target.parent.mkdir(parents=True,exist_ok=True)
        if target.exists():
            if target.stat().st_size!=row['bytes'] or hash_file(target)!=row['sha256']:
                raise ValueError('existing local relay differs; preserve it')
            continue
        partial=target.with_suffix(target.suffix+'.partial')
        connection_failures=0
        while not target.exists():
            priority.pause();offset=partial.stat().st_size if partial.exists() else 0
            if offset>row['bytes']:raise ValueError('local partial exceeds declared size')
            original_offset=offset
            tail_args='tail -c +'+str(original_offset+1)+' -- '+row['path']
            command='printf \'FC_COPY_PID=%s\\n\' "$$"; exec tail -c +'+str(original_offset+1)+' -- '+shlex.quote(row['path'])
            stderr=(root/'source-copy.stderr').open('ab')
            process=subprocess.Popen(['ssh','-T','sirui-server-wangly',command],stdout=subprocess.PIPE,stderr=stderr)
            priority.process=process
            try:remote_pid=source_pid(process)
            except SourceConnectionError as error:
                priority.process=None;stderr.close();connection_failures+=1
                event(root,event='source_connection_error',id=row['id'],attempt=connection_failures,error=str(error))
                if connection_failures>=3:raise
                priority.check();time.sleep(5);continue
            event(root,event='source_copy_started',pid=remote_pid,path=row['path'],offset=offset)
            try:
                with partial.open('ab') as stream:
                    while offset<row['bytes']:
                        priority.check();wait,rate=transfer_window(datetime.now(BEIJING))
                        if wait:break
                        tick=time.monotonic();block=process.stdout.read(min(1<<16,row['bytes']-offset))
                        if not block:raise ValueError('source copy ended before its declared size')
                        stream.write(block);offset+=len(block)
                        if rate:time.sleep(max(0,len(block)/rate-(time.monotonic()-tick)))
                if offset==row['bytes']:
                    if process.stdout.read(1) or process.wait(timeout=30)!=0:
                        raise ValueError('source copy length or exit differs')
                    if hash_file(partial)!=row['sha256']:raise ValueError('source relay full SHA differs')
                    partial.replace(target)
            finally:
                if process.poll() is None:process.terminate()
                process.wait(timeout=30);priority.process=None;stderr.close()
                if offset<row['bytes']:
                    # The PID came from this SSH child; require the exact task path before signalling it.
                    cleanup='args=$(ps -p '+str(remote_pid)+' -o args=); case "$args" in '+shlex.quote(tail_args)+') kill -TERM '+str(remote_pid)+';; "") :;; *) printf "copy PID changed; preserving it\\n" >&2; exit 3;; esac'
                    result=subprocess.run(['ssh','-T','sirui-server-wangly',cleanup],capture_output=True,text=True,timeout=30)
                    if result.returncode:raise RuntimeError('source copy cleanup could not be verified: '+result.stderr)
        event(root,event='source_file_verified',completed=i,expected=len(unique),bytes=row['bytes'],id=row['id'])


def receiver_event(process):
    while True:
        line=process.stdout.readline()
        if not line:raise RuntimeError('receiver exited before its receipt')
        try:value=json.loads(line)
        except ValueError:continue
        if 'event' in value:return value


def target_files(inventory,root,priority,command):
    stderr=(root/'target-copy.stderr').open('ab')
    process=subprocess.Popen(['ssh','-T','sirui-server-wenjie',command],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=stderr)
    try:
        if receiver_event(process)['event']!='receiver_ready':raise ValueError('receiver was not ready')
        for row in inventory['files']:
            priority.pause();local=Path(row['local'])
            if local.stat().st_size!=row['bytes'] or hash_file(local)!=row['sha256']:
                raise ValueError('local relay changed before send')
            process.stdin.write((json.dumps({'id':row['id']})+'\n').encode());process.stdin.flush()
            ready=receiver_event(process)
            if ready['event']!='file_ready' or ready['id']!=row['id']:raise ValueError('receiver identity differs')
            if ready['needs_data']:
                with local.open('rb') as stream:
                    for block in iter(lambda:stream.read(1<<16),b''):
                        rate=priority.pause();tick=time.monotonic()
                        process.stdin.write(block);process.stdin.flush()
                        if rate:time.sleep(max(0,len(block)/rate-(time.monotonic()-tick)))
            accepted=receiver_event(process)
            if accepted['event']!='file_accepted' or accepted['id']!=row['id'] or accepted['sha256']!=row['sha256']:
                raise ValueError('native target receipt differs')
            event(root,**accepted)
        process.stdin.close()
        if receiver_event(process)['event']!='transfer_complete' or process.wait(timeout=60)!=0:
            raise ValueError('receiver did not finish cleanly')
    finally:
        if process.poll() is None:process.terminate()
        process.wait(timeout=30);stderr.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory',type=Path,required=True)
    parser.add_argument('--runtime',type=Path,required=True)
    parser.add_argument('--hop',choices=('source','target'),required=True)
    parser.add_argument('--receiver-command-file',type=Path)
    args=parser.parse_args();inventory=json.loads(args.inventory.read_text(encoding='utf-8'))
    priority=Priority(args.runtime);priority.thread.start()
    try:
        if args.hop=='source':source_files(inventory,args.runtime,priority)
        else:target_files(inventory,args.runtime,priority,args.receiver_command_file.read_text(encoding='utf-8').strip())
    finally:priority.close()


if __name__=='__main__':main()
