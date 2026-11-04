"""Shared admission and immutable receipts for round 14 session one."""
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess

import run_factor_candidates_batch2 as batch2
import factor_candidates_round10_support as guard
from algobench.durable_control import durable_json
from sirui_trading_window import BEIJING

base = batch2.base
EXTRA_BYTES = (3 << 30)+(704 << 20)
PEER_F_BYTES = 3 << 30


def immutable_json(path, value):
    path = Path(path)
    if path.exists(): raise ValueError('immutable receipt exists: '+str(path))
    durable_json(path, value)
    batch2.native_readback(path.parent, [dict(path=str(path),sha256=base._sha256_file(path))])


def preflight(args, purpose, *, cpu=16, evidence=None):
    guard.identity(args.revision)
    peers = guard.scopes()
    if any('szse344' in p['unit'] or 'model' in p['unit'] for p in peers) or sum(p['cpu'] for p in peers)+cpu>16:
        raise ValueError('exclusive model measurement or account CPU admission unavailable: '+str(peers))
    metadata = batch2.batch2_metadata()
    if any(r['status'] != 'signed_metadata_verified' for r in metadata):
        raise ValueError('signed source metadata differs')
    storage = batch2.capacity_admission(args.hot)
    peak = storage['projected_bytes']+EXTRA_BYTES+PEER_F_BYTES
    quota = int(storage['account']['details']['quota']['quota'])
    if peak > quota: raise ValueError('round14 account growth and peer envelope exceed quota')
    quota_text = subprocess.check_output(['quota','-w'],text=True,stderr=subprocess.DEVNULL)
    q = next(x.split() for x in quota_text.splitlines() if '/dev/' in x)
    from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
    remaining = (int(q[3])-int(q[1]))*1024
    if remaining < SYSTEM_FREE_RESERVE_BYTES+(64 << 20):
        raise ValueError('system disk control reserve is insufficient')
    environment_path = Path(os.sys.prefix).parent/'COMPLETE.json'
    environment = json.loads(environment_path.read_text())
    if not environment['complete'] or environment['lock_sha256'] != base._sha256_file(base.REPO/'requirements/server-py314.lock'):
        raise ValueError('server interpreter lock differs')
    proof = dict(status='passed',at=datetime.now(BEIJING).isoformat(),revision=args.revision,cpu=cpu,
        purpose=purpose,scientific_evidence=evidence,peers=peers,metadata=metadata,capacity=storage,projected_peak_bytes=peak,
        own_additional_peak_bytes=EXTRA_BYTES,peer_f_growth_bytes=PEER_F_BYTES,quota_bytes=quota,
        system_remaining_bytes=remaining,system_reserve_bytes=SYSTEM_FREE_RESERVE_BYTES,
        environment_receipt=str(environment_path),environment_lock_sha256=environment['lock_sha256'],python=os.sys.executable,
        scale=dict(formal_days=683,formal_rows=3517578,input_days=764,warmup_days=81),
        scientific='approved round13 review and frozen contracts; purpose-specific focused tests; source/price validation remains a bounded gate',
        stability='bounded signed IO reused; full-period and optimized pipeline stability not yet verified',
        recovery='new attempt receipts; signed payload SHA checked before reuse; immutable accepted objects',
        duration='audit and clock census are bounded stages; no full batch3a admission before complete five-day gate',
        memory=dict(account=128 << 30,guard=100 << 30,swap=0,checkout=1 << 30,hot=2 << 30))
    immutable_json(args.root/'runs'/args.attempt/'preflight.json',proof)
    print(json.dumps(dict(stage='preflight',purpose=purpose,status='passed',revision=args.revision)),flush=True)
    return proof


def require(args, purpose, *, cpu=16):
    proof = guard.require_admission(args.root/'runs'/args.attempt,args.revision,cpu)
    if proof['proof']['purpose'] != purpose: raise ValueError('admission purpose differs')
    return proof
