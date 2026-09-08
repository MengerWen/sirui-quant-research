#!/usr/bin/env python3
"""Render a revision-bound launcher into a new immutable run directory."""
import argparse
from pathlib import Path, PurePosixPath
import os
import shlex
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
from algobench.depth_match_run import exact_checkout,atomic_json,require_approval
from algobench.depth_match_registry import load_depth_match_config

PUBLISHED=Path('/home/wangly/hdd-store/outputs/sirui/published/open5m-depth-match')
SCRATCH=Path('/home/wangly/hdd-store/scratch/sirui/open5m-depth-match')


def validate_paths(run_root,scratch_root,hot_root,hot_approval=None):
    for path,parent in ((run_root,PUBLISHED),(scratch_root,SCRATCH)):
        normalized=PurePosixPath(path.as_posix())
        if not normalized.is_absolute() or '..' in normalized.parts or normalized.parent!=PurePosixPath(parent.as_posix()):
            raise ValueError('run directories must be direct children of approved absolute roots')
        if os.name=='posix' and path.resolve()!=path:
            raise ValueError('run paths cannot traverse symlinks')
    if run_root.name!=scratch_root.name: raise ValueError('run/scratch IDs differ')
    if hot_root!=scratch_root:
        from algobench.depth_match_run import read_json
        if not hot_approval: raise ValueError('local hot path requires explicit approval record')
        a=read_json(hot_approval)
        if a.get('approved') is not True or a.get('hot_root')!=str(hot_root) or not a.get('source'):
            raise ValueError('hot path approval differs')


def render(args):
    exact_checkout(args.expected_revision)
    config=load_depth_match_config(args.config)
    hot=args.hot_root or args.scratch_root
    validate_paths(args.run_root,args.scratch_root,hot,args.hot_path_approval)
    if args.full_history:
        require_approval(args.gate,args.approval_record,revision=args.expected_revision,config=config)
    for path in dict.fromkeys((args.run_root,args.scratch_root,hot)):
        if path.exists(): raise FileExistsError(path)
    # Validate every target before creating any of them.
    for path in dict.fromkeys((args.run_root,args.scratch_root,hot)):
        path.mkdir(parents=True)
    bindings=dict(EXPECTED_REVISION=args.expected_revision,RUN_ROOT=str(args.run_root),
        SCRATCH_ROOT=str(args.scratch_root),HOT_ROOT=str(hot),CONFIG=str(args.config.resolve()),
        MODE='full-history' if args.full_history else 'single-day',GATE=str(args.gate or ''),
        APPROVAL_RECORD=str(args.approval_record or ''),PREVIOUS_RUN=str(args.previous_run or ''))
    text='#!/usr/bin/env bash\nset -Eeuo pipefail\n'+''.join(f'export {k}={shlex.quote(v)}\n' for k,v in bindings.items())
    text+='cd /home/wangly/src/sirui-quant-research\nexec bash scripts/run_open5m_depth_match_server_task.sh\n'
    (args.run_root/'launcher.sh').write_text(text,encoding='utf-8',newline='\n')
    atomic_json(args.run_root/'launcher_contract.json',bindings)
    atomic_json(args.run_root/'cache_identity.json',dict(revision=args.expected_revision,
        path=str(hot/'numba'/args.expected_revision),policy='fresh_per_run_compilation_inside_panel_command',
        preexisting=False,market_data_cache=False))
    if args.approval_record:
        from algobench.depth_match_run import read_json
        atomic_json(args.run_root/'approval/approval_record.json',read_json(args.approval_record))
    if args.hot_path_approval:
        from algobench.depth_match_run import read_json
        atomic_json(args.run_root/'approval/hot_path_approval.json',read_json(args.hot_path_approval))
    print(args.run_root/'launcher.sh')


def parser():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('config','run-root','scratch-root'):p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--expected-revision',required=True)
    p.add_argument('--full-history',action='store_true')
    for name in ('hot-root','hot-path-approval','gate','approval-record','previous-run'):p.add_argument('--'+name,type=Path)
    return p


if __name__=='__main__': render(parser().parse_args())
