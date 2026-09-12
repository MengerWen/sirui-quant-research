"""Validate every frozen stock day with the production quote gate and captured L1 input."""
import hashlib
import json
from pathlib import Path
import subprocess
import time

import pandas as pd
from algobench import formal_quote_tick_evidence as evidence

CACHE = Path('/home/wenjie/.cache/sirui-f40/history-recovery-20260912')
RUNTIME = Path('/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-b086eab-r19/runtime_parameters.json')


def main():
    started = time.monotonic()
    dates = json.loads(RUNTIME.read_text())['kernel_calibration']['dates']
    assert len(dates) == 601
    bars = pd.read_parquet(CACHE / 'daily-bars.parquet')
    universe = pd.read_parquet(CACHE / 'universe.parquet')
    original = evidence.validate_daily_quote_ticks
    count = 0

    def validate(*args, **kwargs):
        nonlocal count
        result = original(*args, **kwargs)
        result.require_passed()
        count += 1
        if count % 25 == 0 or count == len(dates):
            print(json.dumps(dict(validated_dates=count, last_date=result.target_date,
                                  wall_seconds=time.monotonic() - started)), flush=True)
        return result

    evidence.validate_daily_quote_ticks = validate
    try:
        payloads = evidence.build_formal_quote_tick_daily_validations(
            universe, dates, query_runner=lambda _sql: bars.copy())
    finally:
        evidence.validate_daily_quote_ticks = original
    assert sorted(payloads) == dates
    assert all(p['status'] == 'passed' for p in payloads.values())
    (CACHE / 'daily-validations.json').write_text(json.dumps(payloads, indent=2) + '\n')
    summary = dict(status='passed', date_count=len(dates), first_date=dates[0], last_date=dates[-1],
                   universe_rows=len(universe), daily_bar_rows=len(bars),
                   wall_seconds=time.monotonic() - started,
                   business_revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
                   runtime_content_sha256=json.loads(RUNTIME.read_text())['bundle_content_sha256'],
                   catalog_sha256=evidence.load_rule_3315_exemption_catalog().source_sha256,
                   explicit_exemptions=sum(p['source_evidence']['rule_3315_explicit_exemption_count'] for p in payloads.values()),
                   unresolved_exemptions=sum(p['exemption_unresolved_count'] for p in payloads.values()),
                   input_sha256={name: hashlib.sha256((CACHE/name).read_bytes()).hexdigest()
                                 for name in ('daily-bars.parquet', 'universe.parquet')})
    (CACHE / 'full-calendar-result.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary), flush=True)


if __name__ == '__main__':
    main()
