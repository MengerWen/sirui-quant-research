import hashlib
import json

import pytest

import run_open5m_selected_date_calibration as selected


def publish_costs(root, day, costs):
    evidence = root/'daily_evidence'/f'date={day}'
    support = root/'daily_supports'/f'date={day}'
    evidence.mkdir(parents=True)
    support.mkdir(parents=True)
    data = b''.join(json.dumps(dict(record_type='task', status='done',
        code=code, worker_execution=seconds)).encode()+b'\n' for code, seconds in costs.items())
    (evidence/'scheduler_manifest.jsonl').write_bytes(data)
    (support/'input_receipt.json').write_text(json.dumps(
        {'scheduler_manifest_sha256': hashlib.sha256(data).hexdigest()}))


def test_priorities_follow_recent_completed_work_and_exclude_future_dates(tmp_path, monkeypatch):
    publish_costs(tmp_path, '2026-01-05', {'002413': 40., '000001': 2.})
    publish_costs(tmp_path, '2026-01-06', {'002413': 30., '002465': 20.})
    publish_costs(tmp_path, '2026-01-08', {'999999': 100.})
    monkeypatch.setenv('SIRUI_STRUCTURAL_RANGE_PRIORITY_CODES', '002361,002580')
    assert selected._priority_codes_from_completed(tmp_path, '2026-01-07',
        ['2026-01-05', '2026-01-06', '2026-01-08']) == (
            '002413', '002465', '000001', '002361', '002580')


def test_priority_inputs_require_the_signed_scheduler_content(tmp_path):
    publish_costs(tmp_path, '2026-01-06', {'002413': 40.})
    path = tmp_path/'daily_evidence/date=2026-01-06/scheduler_manifest.jsonl'
    path.write_bytes(path.read_bytes()+b'\n')
    with pytest.raises(ValueError, match='scheduler identity differs'):
        selected._priority_codes_from_completed(tmp_path, '2026-01-07', ['2026-01-06'])
