import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _structural_progress_archive as archive


@pytest.fixture
def published(tmp_path):
    source = tmp_path / 'hot' / 'scheduler_progress.jsonl'
    source.parent.mkdir()
    rows = [{'date': '2024-01-02', 'code': f'{i:06d}', 'details': {'text': '完整轨迹', 'value': i}}
        for i in range(100)]
    raw = b''.join((json.dumps(row, ensure_ascii=False) + '\n').encode() for row in rows)
    source.write_bytes(raw)
    target = tmp_path / 'persistent' / source.name
    proof = archive.publish_progress_archive(source, target)
    return source, target, raw, rows, proof


def test_archive_preserves_all_bytes_and_legacy_reading(published):
    source, target, raw, rows, proof = published
    assert source.read_bytes() == raw
    assert not target.exists()
    assert proof['original_sha256'] == hashlib.sha256(raw).hexdigest()
    assert proof['compressed_bytes'] < len(raw)
    with archive.open_progress_trace(source) as handle:
        assert [json.loads(line) for line in handle] == rows
    with archive.open_progress_trace(target) as handle:
        assert [json.loads(line) for line in handle] == rows
    assert archive.publish_progress_archive(source, target) == proof


@pytest.mark.parametrize('fault', ['encoded', 'decoded', 'compressed_size', 'original_size', 'path', 'missing', 'budget'])
def test_archive_reader_rejects_corruption_before_yielding(published, fault):
    source, target, raw, rows, proof = published
    encoded = target.with_name(proof['compressed_name'])
    if fault == 'encoded':
        encoded.write_bytes(encoded.read_bytes()[:-3])
    if fault == 'decoded':
        proof['original_sha256'] = '0' * 64
    if fault == 'compressed_size':
        proof['compressed_bytes'] += 1
    if fault == 'original_size':
        proof['original_bytes'] -= 1
    if fault == 'path':
        proof['compressed_name'] = '../different.gz'
    if fault == 'missing':
        encoded.unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        with archive.open_progress_trace(target, proof=proof,
                maximum_bytes=len(raw)-1 if fault == 'budget' else len(raw)):
            pytest.fail('损坏证据不得交给调用方')


def test_failed_persistent_readback_keeps_source_and_has_no_receipt(tmp_path, monkeypatch):
    source = tmp_path / 'scheduler_progress.jsonl'
    source.write_bytes(b'{"event":"complete"}\n')
    target = tmp_path / 'persistent' / source.name
    def fail(*args, **kwargs):
        raise ValueError('persistent readback mismatch')
    monkeypatch.setattr(archive, 'publish_file', fail)
    with pytest.raises(ValueError, match='persistent readback'):
        archive.publish_progress_archive(source, target)
    assert source.read_bytes() == b'{"event":"complete"}\n'
    assert not archive.receipt_path(target).exists()


def test_compressed_trace_preserves_lambda42_diagnostic_counts(tmp_path):
    import compare_open5m_structural_observations as comparison
    root = tmp_path / 'daily_supports/date=2024-01-02'
    trace = tmp_path / 'daily_evidence' / root.name / 'scheduler_progress.jsonl'
    trace.parent.mkdir(parents=True)
    row = dict(date='2024-01-02', code='000001', details=dict(
        phase='structural_calibration_stock_complete', bbo_telemetry={
            key: dict(positive_response_candidates=44_236_042_322) for key in comparison.BBO_LOGICS}))
    trace.write_text(json.dumps(row)+'\n', encoding='utf-8')
    identity = dict(date='2024-01-02', facts=[dict(code='000001')])
    before = comparison.lambda42_positive_counts(root, identity)
    archive.publish_progress_archive(trace, trace)
    trace.unlink()
    assert comparison.lambda42_positive_counts(root, identity) == before
