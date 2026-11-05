"""Observe the approved B6 window from the local relay computer."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import subprocess
import time

EXPECTED_SCOPE='guard-sz344-b6-stage1-r03-7c4c3421.scope'
CONTROL='/home/wangly/.local/state/sirui/szse344-b6-stage1-20261105-01a1a9ba/'
CGROUP='/sys/fs/cgroup/user.slice/user-1007.slice/user@1007.service/app.slice/'
COMMAND=('ls -ld '+CGROUP+'guard-*b6*.scope '+CGROUP+'guard-*stage2*.scope; cat '+CONTROL+'progress.json '+CONTROL+'complete.json')


def classify(stdout,stderr,returncode):
    scopes=[line.split()[-1].rsplit('/',1)[-1] for line in stdout.splitlines()
            if line.startswith('d') and line.rstrip().endswith('.scope')]
    documents=[];remaining=stdout;decoder=json.JSONDecoder()
    while '{' in remaining:
        remaining=remaining[remaining.index('{'):]
        try:value,n=decoder.raw_decode(remaining)
        except ValueError:break
        documents.append(value);remaining=remaining[n:]
    progress=next((x for x in documents if 'completed' in x and 'expected' in x),{})
    completed=progress.get('completed');expected=progress.get('expected')
    await_approval=any(x.get('status')=='await_stage2_approval' or x.get('state')=='await_stage2_approval' for x in documents)
    if any(name!=EXPECTED_SCOPE for name in scopes):
        status='stopped';reason='a different B6 scope exists; user/controller decision required'
    elif returncode not in (0,1,2) or not documents:
        status='read_error';reason='window state could not be verified'
    elif EXPECTED_SCOPE in scopes:
        status='waiting';reason='r03 scope still exists'
    elif completed==182 and expected==182 or await_approval:
        status='ready';reason='r03 absent and stage1 complete'
    else:
        status='stopped';reason='r03 exited before stage1 completion'
    return dict(status=status,reason=reason,scopes=scopes,completed=completed,expected=expected,
                await_stage2_approval=await_approval)


def watch(root,deadline):
    root=Path(root)
    while True:
        files=sorted(root.glob('wangly-check-*.json'))
        previous=json.loads(files[-1].read_text(encoding='utf-8-sig')) if files else {}
        due=previous.get('next_check_not_before_epoch',0)
        remaining=due-time.time()
        if remaining>0:
            time.sleep(min(60,remaining));continue
        started=time.time()
        try:
            result=subprocess.run(['ssh','-T','sirui-server-wangly',COMMAND],capture_output=True,text=True,encoding='utf-8',timeout=30)
            stdout,stderr,code=result.stdout,result.stderr,result.returncode
        except subprocess.TimeoutExpired:
            stdout,stderr,code='','bounded local SSH observation timed out',124
        ended=time.time();observation=classify(stdout,stderr,code)
        if len(stdout.encode('utf-8'))>1<<20:
            observation=dict(status='stopped',reason='unexpectedly large progress metadata')
        if ended>deadline and observation['status']=='waiting':
            observation.update(status='stopped',reason='r03 remains active beyond the stated 12-hour endpoint; no window admitted')
        elif ended>deadline and observation['status']=='read_error':
            observation.update(status='stopped',reason='window could not be verified at the stated 12-hour endpoint')
        number=int(files[-1].stem.rsplit('-',1)[1])+1 if files else 1
        row=dict(checked_epoch=started,completed_epoch=ended,next_check_not_before_epoch=ended+600,
            command=COMMAND,stdout=stdout,stderr=stderr,returncode=code,allowed_tools_only=True,
            stage='r03',observation=observation)
        (root/f'wangly-check-{number:02}.json').write_text(json.dumps(row,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print(json.dumps(dict(at=datetime.now().astimezone().isoformat(),**observation)),flush=True)
        if observation['status'] in ('ready','stopped'):
            return 0 if observation['status']=='ready' else 3


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime',type=Path,required=True)
    parser.add_argument('--deadline',type=datetime.fromisoformat,required=True)
    args=parser.parse_args()
    if args.deadline.tzinfo is None:raise ValueError('explicit Beijing offset required')
    return watch(args.runtime,args.deadline.timestamp())


if __name__=='__main__':raise SystemExit(main())
