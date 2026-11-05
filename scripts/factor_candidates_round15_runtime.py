"""Apply the recorded opening-window authorization inside this task's processes."""
from contextlib import contextmanager
from datetime import datetime
import hashlib
import importlib
import json
import multiprocessing as mp
import os
from pathlib import Path, PurePosixPath
import subprocess

import sirui_trading_window as window

TASK = '01a1a775-f3ba-7872-a352-d619464c938a'
DAY = '2026-11-05'
ROOT = '/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch3a/fc-batch3a-20261105-r01'
QUOTE = '当前任务获得了开盘时段的豁免，可以继续计算'
REPO = Path(__file__).resolve().parents[1]
POLICY = REPO/'research/factor-candidates/reviews/2026-11-05-batch3a-acceptance-r3.json'
ENV = 'SIRUI_FACTOR_CANDIDATES_ROUND15_OPENING_AUTHORIZATION'
MODULES = ('sirui_trading_window','factor_candidates_round10_support','snapshot.io','snapshot.bounded_page_io')
_DEFAULT_WAIT = window.seconds_until_allowed
_ACTIVE = None
_BINDINGS = []


def host_identity():
    return os.getuid(),str(Path.home()),subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()


def read_policy(root, revision, stage, *, expected_sha256=None):
    raw=POLICY.read_bytes()
    digest=hashlib.sha256(raw).hexdigest()
    if expected_sha256 and digest!=expected_sha256:
        raise ValueError('opening authorization handoff bytes changed')
    value=json.loads(raw)['opening_window_authorization']
    if (value.get('task_id')!=TASK or value.get('runtime_date')!=DAY or value.get('user_quote')!=QUOTE
            or value.get('root')!=ROOT or value.get('guard_policy')!='off'
            or str(PurePosixPath(str(root).replace('\\','/')))!=ROOT
            or stage not in ('runtime-probe','preflight-gate','gate','preflight-full','full')):
        raise ValueError('opening authorization is outside round15 session-one batch3a')
    uid,home,actual=host_identity()
    if uid!=1007 or home!='/home/wangly' or actual!=revision:
        raise ValueError('opening authorization account or published revision differs')
    if window.now_beijing().date().isoformat()!=DAY:
        raise ValueError('opening authorization applies only to the recorded runtime date')
    return dict(task_id=TASK,runtime_date=DAY,user_quote=QUOTE,root=ROOT,guard_policy='off',
        policy_path=str(POLICY),policy_sha256=digest,revision=revision,stage=stage,
        factor_information_cutoff_unchanged=True,account_cpu_limit=16,account_memory_bytes=128<<30,
        sql_slots=2,new_rqdata_downloads=False)


def authorized_wait(now=None, *, query_budget_seconds=0.):
    moment=now or window.now_beijing()
    if _ACTIVE is not None and moment.astimezone(window.BEIJING).date().isoformat()==DAY:
        return 0.
    return _DEFAULT_WAIT(moment,query_budget_seconds=query_budget_seconds)


def install(audit):
    global _ACTIVE
    if _ACTIVE is not None:
        raise ValueError('opening authorization cannot be nested')
    for name in MODULES:
        module=importlib.import_module(name)
        _BINDINGS.append((module,module.seconds_until_allowed))
        module.seconds_until_allowed=authorized_wait
    _ACTIVE=audit


def restore():
    global _ACTIVE
    for module,previous in reversed(_BINDINGS):module.seconds_until_allowed=previous
    _BINDINGS.clear();_ACTIVE=None


def inherited():
    """Spawned page workers inherit this task's validated, version-bound receipt."""
    if _ACTIVE is not None or not os.environ.get(ENV) or mp.current_process().name=='MainProcess':
        return current()
    receipt=json.loads(os.environ[ENV])
    audit=read_policy(receipt['root'],receipt['revision'],receipt['stage'],expected_sha256=receipt['policy_sha256'])
    install(audit)
    return current()


def current():
    return None if _ACTIVE is None else dict(_ACTIVE)


def probe_worker(_):
    from snapshot import io,bounded_page_io
    audit=current()
    if audit is None:raise ValueError('spawned page worker did not inherit the task authorization')
    moment=datetime.fromisoformat(DAY+'T08:55:00+08:00')
    waits=[window.seconds_until_allowed(moment),io.seconds_until_doris_allowed(moment),
        bounded_page_io.seconds_until_page_allowed(120,moment)]
    if any(waits):raise ValueError('authorized worker still waits for the protected window')
    return dict(pid=os.getpid(),task_id=TASK,root=ROOT,revision=audit['revision'],
        policy_sha256=audit['policy_sha256'],runtime_waits=waits,queries=0)


@contextmanager
def authorization(args):
    if _ACTIVE is not None:
        raise ValueError('opening authorization cannot be nested')
    previous=os.environ.pop(ENV,None)
    try:
        if not getattr(args,'opening_window_exemption',False):
            yield None
            return
        audit=read_policy(args.root,args.revision,args.stage)
        install(audit)
        os.environ[ENV]=json.dumps(audit)
        yield current()
    finally:
        restore()
        if previous is None:os.environ.pop(ENV,None)
        else:os.environ[ENV]=previous
