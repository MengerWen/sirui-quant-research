"""Check the existing wangly capacity baseline for the batch3b storage envelope."""
from __future__ import annotations

import argparse
from pathlib import Path
import time

import check_factor_candidates_batch3b as prior

ADDITIONAL_PEAK_BYTES = 4 << 30


def check_envelope(storage):
    quota = int(storage['account']['details']['quota']['quota'])
    peak = int(storage['projected_bytes']) + ADDITIONAL_PEAK_BYTES
    if peak > quota:
        raise ValueError('batch3b input, result and failure envelope exceeds the signed capacity baseline')
    return dict(additional_peak_bytes=ADDITIONAL_PEAK_BYTES, projected_peak_bytes=peak, quota_bytes=quota)


def run(args):
    import run_factor_candidates_batch2 as batch2
    from algobench.read_cache import set_read_cache_policy
    prior.admit('wangly', args.revision)
    if args.output.exists():
        raise ValueError('capacity evidence already exists; keep the original attempt')
    set_read_cache_policy(drop_cache=True)
    wall, cpu = time.perf_counter(), time.process_time()
    result = dict(account='wangly', revision=args.revision, started_at=prior.moment().isoformat(),
        formal_run_admitted=False, purpose='capacity facet only; scientific inputs and speed gate remain separate',
        additional_peak_bytes=ADDITIONAL_PEAK_BYTES)
    try:
        # Native listing enriches each object; bounded pages keep each request below its timeout.
        from functools import partial
        from unittest.mock import patch
        original = batch2.signed_sources.listing
        with patch.object(batch2.signed_sources, 'listing', partial(original, page_size=16)):
            storage = batch2.capacity_admission(args.hot)
        result['native_listing_page_size'] = 16
        result.update(status='capacity_facet_passed', capacity=storage, **check_envelope(storage))
    except Exception as exc:
        result.update(status='capacity_facet_blocked', error_type=type(exc).__name__, error=str(exc)[:1000])
        raise
    finally:
        result.update(completed_at=prior.moment().isoformat(), wall_seconds=time.perf_counter()-wall,
                      cpu_seconds=time.process_time()-cpu)
        prior.write(args.output, result)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--revision', required=True)
    p.add_argument('--hot', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    run(p.parse_args())
