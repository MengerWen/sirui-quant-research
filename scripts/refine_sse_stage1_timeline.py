"""Locate channel-specific and broad coverage declines from sampled dates."""
from __future__ import annotations
import json
from pathlib import Path
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import Budget, RUN, TABLES, collect, write
from run_sse_stage1_integrity import coverage


def transitions(rows, dates, threshold=.995):
    by_day = {d: [r for r in rows if r['date'] == d] for d in dates}
    intervals = []
    ordered = sorted(dates)
    for before, after in zip(ordered, ordered[1:]):
        a = {r['channel_no']: r['completeness'] for r in by_day[before]}
        b = {r['channel_no']: r['completeness'] for r in by_day[after]}
        falling = [ch for ch in sorted(a.keys() & b.keys()) if a[ch] >= threshold > b[ch]]
        if falling:
            intervals.append(dict(before=before, after=after, channels=falling))
    return intervals


def comparison_pair(rows, threshold=.995):
    dates = sorted({r['date'] for r in rows})
    count = {d: sum(r['completeness'] < threshold for r in rows if r['date'] == d) for d in dates}
    broad = [d for d in dates if count[d] >= 3]
    declining = broad or [d for d in dates if count[d]]
    if not declining:
        return dates[0], dates[-1]
    after = declining[0]
    before = max((d for d in dates if d < after and count[d] < (3 if broad else 1)), default=dates[0])
    return before, after


def main():
    out = RUN / 'integrity'
    scan = json.loads((out / 'scan-receipt.json').read_text())
    rows = [r for d in scan['dates'] for r in json.loads((out / f'{d}-coverage.json').read_text())]
    intervals = transitions(rows, scan['dates'])
    manifest = Path('/home/wenjie/hdd-store/outputs/sirui/algobench/anchors/raw/reference/XSHG/v1/manifest.json')
    monthly = {}
    for day in json.loads(manifest.read_text())['dates']:
        monthly.setdefault(day[:7], day)
    expanded = sorted({d for x in intervals for d in monthly.values() if x['before'] < d < x['after']})
    budget = Budget()
    budget.install('integrity-monthly-refinement')
    for day in expanded:
        path = out / f'{day}-coverage.json'
        if path.exists():
            measured = json.loads(path.read_text())
        else:
            raw = out / f'raw-{day}'
            collect(day, raw, {t: ('seq', 'channel_no', 'code') for t in TABLES})
            measured = coverage(day, raw, out)
        rows.extend(measured)
    before, after = comparison_pair(rows)
    write(out / 'comparison-dates.json', sorted({'2024-01-02', '2026-06-30', before, after}))
    write(out / 'timeline-refinement.json', dict(quarter_intervals=intervals, monthly_dates=expanded,
        comparison_interval=[before, after], selection_rule='first decline affecting at least three channels; otherwise first single-channel decline',
        threshold=0.995, channels=rows, budget=budget.value))
    print(json.dumps(dict(intervals=intervals, comparison_interval=[before, after], monthly_dates=expanded)), flush=True)


if __name__ == '__main__':
    main()
