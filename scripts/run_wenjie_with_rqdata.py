"""Transport RQ authorization through SSH stdin to a guarded wenjie process."""
import argparse
import json
import os
from pathlib import PurePosixPath
import shlex
import subprocess
import time


def remote_command(*, checkout, pycache_prefix, guard_runtime_root, launch_log=None):
    remote="import json,os,sys,runpy; p=json.load(sys.stdin); os.environ['RQDATAC_CONF']=p.pop('conf'); os.environ['SIRUI_RQDATA_CREDENTIAL_PRESENT']='true'; "
    if launch_log is None:
        remote += "sys.argv=p['argv']; runpy.run_path(sys.argv[0],run_name='__main__')"
    else:
        path = PurePosixPath(launch_log)
        if not path.is_absolute() or '..' in path.parts or not str(path).startswith('/home/wenjie/.local/state/sirui/'):
            raise ValueError('detached launch log must be in the wenjie task state directory')
        remote += ("import subprocess,pathlib; log=pathlib.Path(p['launch_log']); log.parent.mkdir(parents=True,exist_ok=True); "
                   "f=log.open('xb'); child=subprocess.Popen([sys.executable,*p['argv']],stdin=subprocess.DEVNULL,"
                   "stdout=f,stderr=subprocess.STDOUT,start_new_session=True); f.close(); "
                   "print(json.dumps({'launched_pid':child.pid,'launch_log':str(log)}))")
    return ("cd " + shlex.quote(checkout) + " && source scripts/server-env.sh && "
            + "PYTHONPYCACHEPREFIX=" + shlex.quote(pycache_prefix) + " "
            + "SIRUI_GUARD_RUNTIME_ROOT=" + shlex.quote(guard_runtime_root) + " python -c " + shlex.quote(remote))


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--checkout', default='/home/wenjie/src/sirui-quant-research')
    p.add_argument('--pycache-prefix', default='/tmp/wenjie-sse-stage1-pycache-20261011')
    p.add_argument('--guard-runtime-root', default='/tmp/wenjie-sse-stage1-guard-20261011')
    p.add_argument('--launch-log', help='detach guard and record its output in an exclusive task log')
    p.add_argument('guard_args',nargs=argparse.REMAINDER)
    a=p.parse_args(argv)
    arguments=a.guard_args[1:] if a.guard_args[:1]==['--'] else a.guard_args
    if not arguments:raise SystemExit('guard arguments are required')
    conf=os.environ.get('RQDATAC2_CONF') or os.environ.get('RQDATAC_CONF')
    if not conf:raise SystemExit('RQ authorization is unavailable')
    command=remote_command(checkout=a.checkout, pycache_prefix=a.pycache_prefix, guard_runtime_root=a.guard_runtime_root,
                           launch_log=a.launch_log)
    start=time.perf_counter()
    result=subprocess.run(['ssh','-o','BatchMode=yes','sirui-server-wenjie','bash -c '+shlex.quote(command)],
        input=json.dumps({'conf':conf,'argv':['scripts/run_guarded.py',*arguments], 'launch_log':a.launch_log}),
        encoding='utf-8',text=True,capture_output=True)
    # Vendor errors may include connection details; return only a safe receipt.
    print(json.dumps(dict(ssh_exit_code=result.returncode,ssh_wall_seconds=time.perf_counter()-start,
        credential_transport='SSH stdin, process memory only')))
    if a.launch_log and result.returncode == 0:
        receipt = json.loads(result.stdout.strip())
        if set(receipt) != {'launched_pid', 'launch_log'} or receipt['launch_log'] != a.launch_log:
            raise ValueError('detached launch receipt differs')
        print(json.dumps(receipt))
    return result.returncode


if __name__=='__main__':raise SystemExit(main())
