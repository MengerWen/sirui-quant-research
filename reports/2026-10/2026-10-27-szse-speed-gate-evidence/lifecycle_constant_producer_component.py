"""Compare complete clean-ledger construction and v1 identity on synthetic events."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
import types

for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
    os.environ[name] = '1'
ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / '因子/algobench/src'), str(ROOT / '因子/algobench/tests'),
               str(ROOT / 'lv2_snapshot_workspace/src')]
import pandas as pd
from algobench import formal_lifecycle_accel as current
from algobench.event_prestate import build_event_prestate
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_exactness import frame_exactness_identities
from algobench.formal_lifecycle import _formal_lifecycle_events
from test_formal_lifecycle_accel import clean_events


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--reference-revision', default='d6dd8b238d742aaafbd6e89ff68d2685986e4461')
    parser.add_argument('--expected-revision', required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    if revision != args.expected_revision or current.njit is None:
        raise RuntimeError('component requires the expected published tree and native lifecycle kernel')
    relative = '因子/algobench/src/algobench/formal_lifecycle_accel.py'
    source = subprocess.check_output(['git', 'show', args.reference_revision + ':' + relative], cwd=ROOT)
    reference = types.ModuleType('algobench._lifecycle_constant_reference')
    reference.__file__, reference.__package__ = str(ROOT / relative), 'algobench'
    sys.modules[reference.__name__] = reference
    exec(compile(source, reference.__file__, 'exec'), reference.__dict__)
    answer = dict(component='complete native clean-ledger construction and v1 identity',
        revision=revision, reference_revision=args.reference_revision,
        reference_source_sha256=hashlib.sha256(source).hexdigest(),
        current_source_sha256=hashlib.sha256(Path(current.__file__).read_bytes()).hexdigest(), cases=[])
    for count, repeats in ((200, 32), (2000, 8), (20000, 2)):
        events = clean_events(942, count)
        events['price_tick'] *= 100
        windows = split_event_windows(canonicalize_event_block(events))
        prestate = build_event_prestate(windows)
        frame = _formal_lifecycle_events(windows)

        def construct(module):
            hashes = {}
            ledger = module.clean_lifecycle(frame, prestate, windows.window_spec, _column_hashes=hashes)
            if ledger is None:
                raise AssertionError('synthetic ledger must satisfy the clean replay proof')
            identity = frame_exactness_identities(ledger, {'full': tuple(ledger.columns)}, _column_hashes=hashes)
            return ledger, identity

        original, expected = construct(reference)
        candidate, observed = construct(current)
        pd.testing.assert_frame_equal(candidate, original, check_exact=True)
        assert candidate.attrs == original.attrs and observed == expected
        rows = []
        for trial in range(3):
            order = (('generic', reference), ('constructed', current))
            for mode, module in order if trial % 2 == 0 else reversed(order):
                cpu, wall = time.process_time(), time.perf_counter()
                for _ in range(repeats):
                    _, observed = construct(module)
                    assert observed == expected
                rows.append(dict(mode=mode, cpu_seconds=time.process_time()-cpu,
                    wall_seconds=time.perf_counter()-wall))
        answer['cases'].append(dict(event_rows=len(frame), lifecycle_rows=len(original), repeats=repeats,
            all_identities_equal=True, timings=rows,
            median_cpu={mode:statistics.median(row['cpu_seconds'] for row in rows if row['mode']==mode)
                for mode in ('generic', 'constructed')}))
    print(json.dumps(answer))


if __name__ == '__main__':
    main()
