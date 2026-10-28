"""Transport RQ authorization through SSH stdin to a guarded wenjie process."""
import argparse
import json
import os
import shlex
import subprocess
import time


def remote_command(*, checkout, pycache_prefix, guard_runtime_root):
    remote="import json,os,sys,runpy; p=json.load(sys.stdin); os.environ['RQDATAC_CONF']=p.pop('conf'); os.environ['SIRUI_RQDATA_CREDENTIAL_PRESENT']='true'; sys.argv=p['argv']; runpy.run_path(sys.argv[0],run_name='__main__')"
    return ("cd " + shlex.quote(checkout) + " && source scripts/server-env.sh && "
            + "PYTHONPYCACHEPREFIX=" + shlex.quote(pycache_prefix) + " "
            + "SIRUI_GUARD_RUNTIME_ROOT=" + shlex.quote(guard_runtime_root) + " python -c " + shlex.quote(remote))


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--checkout', default='/home/wenjie/src/sirui-quant-research')
    p.add_argument('--pycache-prefix', default='/tmp/wenjie-sse-stage1-pycache-20261011')
    p.add_argument('--guard-runtime-root', default='/tmp/wenjie-sse-stage1-guard-20261011')
    p.add_argument('guard_args',nargs=argparse.REMAINDER)
    a=p.parse_args(argv)
    arguments=a.guard_args[1:] if a.guard_args[:1]==['--'] else a.guard_args
    if not arguments:raise SystemExit('guard arguments are required')
    conf=os.environ.get('RQDATAC2_CONF') or os.environ.get('RQDATAC_CONF')
    if not conf:raise SystemExit('RQ authorization is unavailable')
    command=remote_command(checkout=a.checkout, pycache_prefix=a.pycache_prefix, guard_runtime_root=a.guard_runtime_root)
    start=time.perf_counter()
    result=subprocess.run(['ssh','-o','BatchMode=yes','sirui-server-wenjie','bash -c '+shlex.quote(command)],
        input=json.dumps({'conf':conf,'argv':['scripts/run_guarded.py',*arguments]}),
        encoding='utf-8',text=True,capture_output=True)
    # Vendor errors may include connection details; return only a safe receipt.
    print(json.dumps(dict(ssh_exit_code=result.returncode,ssh_wall_seconds=time.perf_counter()-start,
        credential_transport='SSH stdin, process memory only')))
    return result.returncode


if __name__=='__main__':raise SystemExit(main())
