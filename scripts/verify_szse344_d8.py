"""在已签收的54条曲线上核对生产D8、V5及原R0；不训练模型。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import time

import _bootstrap
import replay_szse344_stopping as replay
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_evaluation import CohortStopper, tracked_lanes
from algobench.ml.szse344_stopping import StandardErrorStopper, primary_lane, summarize_audits

V5_SHA = '9a2cbd573ccb4b7a86a45590249d494da4c541456fe4a788e90d3941ac7c645f'


def verify(bundle, v5):
    if (bundle['source_sha256'] != replay.RESULT_SHA or len(bundle['units']) != 54
            or len({r['id'] for r in bundle['units']}) != 54 or bundle['study_hash'] != v5['study_hash']):
        raise ContractError('Signed V4 curve identities or coverage differ')
    expected = {r['id']: r for r in v5['candidates'] if r['k'] == .5}
    if set(expected) != {r['id'] for r in bundle['units']}:
        raise ContractError('V5 k=0.5 coverage differs')
    rows = []
    for row in bundle['units']:
        candidate = bundle['catalog'][row['id']]['unit']['candidates'][0]
        lanes = tracked_lanes(candidate)
        observed = replay.replay(row, CohortStopper(row['rate'], lanes))
        r0_stop = row['ceiling'] if observed is None else observed
        r0_reason = 'round_ceiling' if observed is None else 'complete_oof_patience'
        if (r0_stop, r0_reason) != (row['stopped_iteration'], row['stop_reason']):
            raise ContractError('R0 differs from V4: ' + row['id'])
        stop = StandardErrorStopper(row['rate'], lanes)
        d8_stop = replay.replay(row, stop)
        baseline = expected[row['id']]
        if d8_stop != baseline['stopped_iteration'] or (d8_stop is None) != baseline['censored']:
            raise ContractError('D8 differs from V5: ' + row['id'])
        reason = 'complete_oof_patience' if d8_stop is not None else 'right_censored_at_' + row['stop_reason']
        if d8_stop is None and baseline['censor_boundary'] != row['stop_reason']:
            raise ContractError('D8 censor boundary differs from V5: ' + row['id'])
        audit = stop.audit(stop.previous, row['ceiling'], primary_lane=primary_lane(candidate))
        rows.append(dict(id=row['id'], rate=row['rate'], r0_stop=r0_stop, r0_reason=r0_reason,
            d8_stop=d8_stop, d8_reason=reason, v5_stop=baseline['stopped_iteration'],
            censored=baseline['censored'], protection_a=audit))
    return dict(schema='szse344-d8-equivalence-v1', r0_matches=54, d8_matches=54,
        d8_patience_events=sum(not r['censored'] for r in rows),
        censored=sum(r['censored'] for r in rows), protection_a=summarize_audits(
            [r['protection_a'] for r in rows]), rows=rows, models_fitted=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--curves', type=Path, required=True)
    parser.add_argument('--v5', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if hashlib.sha256(args.v5.read_bytes()).hexdigest() != V5_SHA:
        raise ContractError('V5 result SHA differs')
    start, cpu = time.perf_counter(), time.process_time()
    result = verify(json.loads(args.curves.read_text(encoding='utf-8-sig')),
                    json.loads(args.v5.read_text(encoding='utf-8-sig')))
    result.update(wall_seconds=time.perf_counter()-start, cpu_seconds=time.process_time()-cpu,
        sources={name: dict(path=str(getattr(args, name)), sha256=hashlib.sha256(
            getattr(args, name).read_bytes()).hexdigest()) for name in ('curves', 'v5')})
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k not in ('rows', 'sources')}))


if __name__ == '__main__':
    main()
