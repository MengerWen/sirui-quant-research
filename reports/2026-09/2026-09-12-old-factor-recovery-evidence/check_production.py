"""Capture a bounded progress snapshot and verify completed panel publications."""
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

RUN = 'history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02'
ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank') / RUN
HOT = Path('/home/wenjie/.cache/sirui-f40') / RUN
PROGRESS = Path('/tmp') / ('sirui-raw-bank-progress-' + RUN)
CACHE = Path('/home/wenjie/.cache/sirui-f40/history-recovery-20260912')


def main():
    result = dict(captured_at=datetime.now(timezone.utc).isoformat(), run=RUN,
                  production_status=json.loads((ROOT / 'production_status.json').read_text()))
    completed = []
    for path in sorted((ROOT / 'panel_win0930_0935/shards').glob('*.telemetry.json.gz')):
        manifest = json.loads(gzip.decompress(path.read_bytes()))
        day = manifest['date']
        panel_path = path.with_name(f'date={day}.parquet')
        panel = pq.read_table(panel_path).to_pandas()
        assert manifest['status'] == 'success'
        assert len(panel) == manifest['expected_stock_count'] == manifest['output_rows']
        assert set(panel.code) == set(manifest['expected_codes'])
        assert set(panel.date.astype(str)) == {day}
        assert not panel.duplicated(['date', 'code']).any()
        assert hashlib.sha256(panel_path.read_bytes()).hexdigest() == manifest['panel_parquet_sha256']
        factors = manifest['formal_columns']
        assert len(factors) == 288
        values = panel[factors].to_numpy(dtype=float)
        assert not np.isinf(values).any()
        assert (np.abs(values[np.isfinite(values)]) <= 1 + 1e-12).all()
        assert manifest['quote_tick_daily_validation']['status'] == 'passed'
        assert Path(manifest['derived_day_bucket_manifest']).is_file()
        statuses = manifest['factor_status_counts']
        assert statuses and not manifest.get('pending_calibration_count', 0)
        for counts in statuses.values():
            assert counts.get('skipped', 0) == manifest['no_evidence_stock_count']
            assert sum(counts.values()) == len(panel)
            assert all(not count for status, count in counts.items()
                       if status not in {'computed', 'skipped'})
        completed.append(dict(date=day, rows=len(panel), factor_columns=len(factors),
            panel_sha256=manifest['panel_parquet_sha256'], status=manifest['status'],
            derived_component_count=manifest['derived_day_bucket_component_count'],
            derived_row_count=manifest['derived_day_bucket_row_count'],
            timing_seconds=manifest['timing_seconds'],
            factor_status_variants=len(statuses),
            no_evidence_stock_count=manifest['no_evidence_stock_count'],
            panel_validation='passed'))
    result['verified_completed_dates'] = completed
    progress = []
    for path in sorted(PROGRESS.rglob('*.jsonl')):
        with path.open('rb') as stream:
            stream.seek(max(0, path.stat().st_size - 6000))
            tail = stream.read().decode(errors='replace').splitlines()
        for line in tail[-3:]:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            progress.append(dict(path=str(path), record=record))
    result['recent_progress'] = progress[-6:]
    active = []
    metrics = {}
    for path in Path('/proc').iterdir():
        if not path.name.isdigit():
            continue
        try:
            if path.stat().st_uid != os.getuid():
                continue
            command = (path / 'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
            if RUN not in command:
                continue
            active.append(int(path.name))
            if 'run_open5m_raw_bank.py' in command:
                cgroup = (path / 'cgroup').read_text().strip().split(':', 2)[2]
                group = Path('/sys/fs/cgroup') / cgroup.lstrip('/')
                metrics = {name: (group / name).read_text().strip()
                           for name in ('memory.current', 'memory.peak', 'memory.max',
                                        'memory.swap.current', 'memory.events', 'cpu.stat')}
        except (FileNotFoundError, PermissionError):
            continue
    result['active_process_count'] = len(active)
    result['cgroup'] = metrics
    result['business_log_tail'] = (ROOT / 'business.log').read_text()[-1200:]
    destination = CACHE / ('production-snapshot-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '.json')
    destination.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    compact = dict(captured_at=result['captured_at'], phase=result['production_status']['phase'],
                   completed=[dict(date=day['date'], rows=day['rows'], validation=day['panel_validation'])
                              for day in completed],
                   active_process_count=len(active), cgroup=metrics,
                   recent_progress=[entry['record'] for entry in progress[-2:]], snapshot=str(destination))
    if compact['phase'] == 'failed':
        compact['business_log_tail'] = result['business_log_tail']
    print(json.dumps(compact, ensure_ascii=False))


if __name__ == '__main__':
    main()
