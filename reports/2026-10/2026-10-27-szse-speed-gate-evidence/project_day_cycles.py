"""按完整来源日的准入周期复算归档速度门。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from project_overlap_wall_clock import project_overlap


def day_cycles(measured, dates, *, overlap_days=2):
    """取相邻准入的完整周期，排除在途窗口填充和末期排空。"""
    starts = {}
    for sample in measured['samples']:
        for day in sample['active_dates']:
            starts.setdefault(day, sample)
    cycles = []
    initial = max(1, overlap_days - 1)
    for day, following in zip(dates[initial:-1], dates[initial + 1:]):
        left, right = starts[day], starts[following]
        wall = right['clock'] - left['clock']
        cpu = right['cpu_seconds'] - left['cpu_seconds']
        if wall <= 0 or not 0 < cpu / wall <= 16.01:
            raise ValueError('完整日周期的时钟或 CPU 计数不成立')
        cycles.append(dict(date=day, next_date=following,
            start_clock=left['clock'], end_clock=right['clock'],
            wall_seconds=wall, cpu_seconds=cpu, effective_cores=cpu / wall))
    if not cycles:
        raise ValueError('日期不足以排除在途窗口的填充与排空')
    return cycles


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--attempt', default='speed-sz1-sz7-r09')
    args = parser.parse_args()
    evidence = Path(__file__).resolve().parent
    root = evidence.parent
    source = evidence / (args.attempt + '-readback.json')
    d = json.loads(source.read_text(encoding='utf-8'))
    meta = json.loads((evidence / 'baseline-metadata.json').read_text(encoding='utf-8'))
    history = json.loads((root / '2026-10-26-production-pair-sharding-evidence/r05-longtail.json').read_text(encoding='utf-8'))
    workload = json.loads((root / '2026-10-26-production-pair-sharding-evidence/full601-workload.json').read_text(encoding='utf-8'))
    cycles = day_cycles(d['result'], d['definition']['dates'],
        overlap_days=d['definition']['overlap_days'])
    result = project_overlap(d, meta, history, workload, attempt=args.attempt,
        evidence=evidence, cycle_windows=cycles)
    result['sources'].append(dict(path=str(Path(__file__)), sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()))
    output = evidence / (args.attempt + '-r4-projection.json')
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({key: result[key] for key in ('forecast_hours', 'forecast_upper_hours',
        'compute_floor_hours', 'gap_from_compute_floor_hours', 'measured', 'components')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
