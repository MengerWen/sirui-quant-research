#!/usr/bin/env python3
"""Measure the complete panel subprocess and validate its immutable output."""
import argparse
from pathlib import Path
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
from algobench.depth_match_run import atomic_json,file_hash,exact_checkout,validate_run,gate_state,utc_now
from algobench.depth_match_registry import load_depth_match_config,depth_match_registry_hash,stable_hash


def run_gate(args):
    exact_checkout(args.expected_revision)
    config=load_depth_match_config(args.config)
    if (args.run_root/'panel').exists() or (args.run_root/'PERFORMANCE_GATE.json').exists():
        raise FileExistsError('fresh gate artifacts required')
    command=[sys.executable,'-u','scripts/run_open5m_depth_match_panel.py','--benchmark-single-day',
        '--expected-revision',args.expected_revision,'--config',str(args.config),
        '--run-root',str(args.run_root),'--scratch-root',str(args.scratch_root)]
    start=time.perf_counter()
    result=subprocess.run(command,cwd=ROOT,check=False)
    wall=time.perf_counter()-start
    correct=False; error=None
    if result.returncode==0:
        try:
            validate_run(args.run_root/'panel',args.expected_revision,file_hash(args.config)); correct=True
        except Exception as exc: error=f'{type(exc).__name__}: {exc}'
    status=gate_state(business=result.returncode==0,correctness=correct,wall=wall)
    gate=dict(schema_version='depth-match-performance-gate-v1',created_at=utc_now(),status=status,
        revision=args.expected_revision,registry_hash=depth_match_registry_hash(),config_hash=file_hash(args.config),
        resource_hash=stable_hash(config['runtime']),runtime=config['runtime'],date='2026-04-01',
        panel_command_wall_seconds=wall,wall_seconds_limit=30.,business_complete=result.returncode==0,
        correctness_passed=correct,performance_passed=status=='awaiting_human_approval',runner_exit_code=result.returncode,
        validation_error=error,panel_manifest_hash=file_hash(args.run_root/'panel/run_manifest.json') if correct else None,
        approval_status='awaiting_human_approval' if status=='awaiting_human_approval' else 'not_eligible')
    atomic_json(args.run_root/'PERFORMANCE_GATE.json',gate)
    return gate


def parser():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('config','run-root','scratch-root'): p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--expected-revision',required=True)
    return p


if __name__=='__main__':
    gate=run_gate(parser().parse_args())
    # A complete slow run is a successful business process with a failed performance gate.
    raise SystemExit(0 if gate['business_complete'] and gate['correctness_passed'] else 1)
