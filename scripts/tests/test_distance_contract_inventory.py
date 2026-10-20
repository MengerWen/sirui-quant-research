"""距离合同清单覆盖正式子包，并保留迁移前的分类规则。"""
import hashlib
from pathlib import Path

import audit_sse_distance_contracts as module


def test_inventory_includes_formal_implementations_and_keeps_existing_scope(tmp_path, monkeypatch):
    source = tmp_path / '因子/algobench/src/algobench'
    files = {
        'formal/panel.py': 'def elapsed(ts, source_ts):\n    return ts - source_ts\n',
        'formal/reference.py': 'def eligibility(ts, listed_ts):\n    return ts - listed_ts\n',
        'formal/nested/labels.py': 'def duration(ts, end_ts):\n    return end_ts - ts\n',
        'formal_pairing.py': 'def gap(seq, old_seq):\n    return seq - old_seq\n',
        'ml/other.py': 'def elapsed(ts, source_ts):\n    return ts - source_ts\n',
        'other.py': 'def elapsed(ts, source_ts):\n    return ts - source_ts\n',
    }
    for name, text in files.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    monkeypatch.setattr(module, 'SOURCE', source)
    rows = module.inventory()
    paths = {row['path'] for row in rows}
    assert paths == {str((source / name).relative_to(tmp_path)).replace('\\', '/')
                     for name in files if name.startswith(('formal/', 'formal_'))}
    reference = next(row for row in rows if row['path'].endswith('formal/reference.py'))
    assert reference['contract'] == 'calendar_coverage_or_eligibility'
    assert reference['source_sha256'] == hashlib.sha256(files['formal/reference.py'].encode()).hexdigest()
    assert reference['line'] == 2 and reference['function'] == 'eligibility'


def test_package_and_legacy_reference_use_the_same_distance_contract():
    root = module.SOURCE
    assert module.review_contract(root / 'formal/reference.py', 'eligibility') == module.review_contract(
        root / 'formal_reference.py', 'eligibility')
