from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from release_t1_progress_originals import validate_release_entry, PREFIX


@pytest.mark.parametrize('fault', [None, 'date', 'target', 'archive', 'hash', 'bytes', 'prefix'])
def test_release_is_bound_to_exact_original_and_restorable_archive(fault):
    key = PREFIX+'daily_evidence/date=2024-01-02/scheduler_progress.jsonl'
    row = dict(target=dict(key=key, bytes=100, uid='1007', mode='33152'), classification='obsolete',
        retained_source=dict(key=key+'.gz', bytes=20), sha256='a'*64, reason='lossless archive',
        proof=dict(date='2024-01-02', archive=dict(original_sha256='a'*64, original_bytes=100, compressed_bytes=20)))
    plan = dict(allowed_prefixes=[PREFIX])
    if fault == 'date': row['proof']['date'] = '2024-01-09'
    if fault == 'target': row['target']['key'] = key.replace('scheduler_progress.jsonl', 'day_pack.arrow')
    if fault == 'archive': row['retained_source']['key'] += '.different'
    if fault == 'hash': row['sha256'] = 'b'*64
    if fault == 'bytes': row['retained_source']['bytes'] += 1
    if fault == 'prefix': plan['allowed_prefixes'] = [PREFIX+'other/']
    if fault:
        with pytest.raises(ValueError): validate_release_entry(row, plan)
    else:
        validate_release_entry(row, plan)
