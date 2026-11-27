"""H01 扩样的日历、缓存、真实计算入口与缺失样本测试。"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_h01_representative_pilot as h01
from probe_sse_high_frequency_depth import PRICE, QUANTITY


def book(day, index):
    offsets = np.arange(100)
    stamps = pd.Timestamp(f'{day} 09:30') + pd.to_timedelta(offsets*3, unit='s')
    data = dict(date=day, code='600000', source_event_time=stamps)
    for level in range(10):
        data[PRICE[level]], data[PRICE[level+10]] = 10-level*0.01, 10.01+level*0.01
        data[QUANTITY[level]] = 1000 + offsets * ((index+level) % 7 + 1)
        data[QUANTITY[level+10]] = 1000 + offsets * ((index+2*level) % 5 + 1)
    return pd.DataFrame(data)


def test_plan_retains_both_lookbacks_and_session_gaps():
    calendar = [f'session{i:03}' for i in range(100)]
    assert h01.plan_dates(calendar, [calendar[45], calendar[95]]) == calendar[5:46]+calendar[55:96]
    assert h01.plan_dates(calendar, [calendar[2]]) == calendar[:3]


def test_cli_fixture_complete_and_cache_resume(tmp_path):
    doc, selected = h01.load_schedule(h01.DEFAULT_CONFIG)
    day = next(row['date'] for row in reversed(selected))
    required = h01.plan_dates(doc['calendar'], [day])
    assert len(required) == 41
    fixture = tmp_path / 'fixture'
    fixture.mkdir()
    for i, current in enumerate(required):
        book(current, i).to_parquet(fixture / f'{current}.parquet', index=False)
    out, cache = tmp_path / 'h01.json', tmp_path / 'cache'
    args = ['--day', day, '--cache', str(cache), '--output', str(out), '--source-id', 'fixture-test',
            '--codes', '600000', '688615']
    h01.main([*args, '--fixture-root', str(fixture)])
    result = json.loads(out.read_text(encoding='utf-8'))
    assert result['status'] == 'complete'
    first, missing = result['rows']
    assert first['profile']['comparable_pairs'] == 99
    assert first['profile']['covered_seconds'] == 300
    assert first['ofi_l2_to_l5'] is not None and first['ofi_l6_to_l10'] is not None
    assert missing['profile']['rows'] == 0 and missing['ofi_l2_to_l5'] is None
    h01.main(args)
    assert json.loads(out.read_text(encoding='utf-8'))['rows'] == result['rows']
    previous = cache / f'{required[-2]}.json'
    previous.unlink()
    h01.main(args)
    incomplete = json.loads(out.read_text(encoding='utf-8'))
    assert incomplete['status'] == 'incomplete'
    assert incomplete['rows'][0]['missing_prior_summaries'] == 1
    assert incomplete['rows'][0]['ofi_l2_to_l5'] is None
    previous = cache / f'{required[-3]}.json'
    signed = json.loads(previous.read_text(encoding='utf-8'))
    signed['summary']['codes']['600000']['ofi'][0] = 98765
    previous.write_text(json.dumps(signed), encoding='utf-8')
    with pytest.raises(ValueError, match='SHA'):
        h01.main(args)


def test_dry_run_and_bounded_pending_work(tmp_path, capsys):
    h01.main(['--dry-run'])
    plan = json.loads(capsys.readouterr().out)
    assert plan['target_days'] == 72 and plan['history_only_days'] > 0
    assert max(plan['required_dates']) <= '2026-10-30'
    with pytest.raises(SystemExit):
        h01.main(['--dry-run', '--doris-budget-days', '5'])
    days = plan['required_dates'][:5]
    called = []

    def load(day):
        called.append(day)
        return {}, {'sql': 2}

    cache = tmp_path / 'cache'
    _, missing = h01.materialize(days, ('600000',), cache, 'fixture-test', load, limit=2)
    assert called == days[:2] and missing == days[2:]
    _, missing = h01.materialize(days, ('600000',), cache, 'fixture-test', load, limit=1)
    assert called == days[:3] and missing == days[3:]
