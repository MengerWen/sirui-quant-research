from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from export_szse_production_evidence import offset_batches, category_disagreements, impact_counts, checked, guard_record


def test_offset_batches_measure_step_and_code_order_without_assuming_150ms():
    rows = [dict(code=f'00000{i}', status='fitted', offset_ms=offset)
        for i, offset in enumerate((145., 150., 295., 300., 445.))]
    result = offset_batches(rows)
    assert result['fitted_stocks'] == 5 and len(result['batches']) == 3
    assert result['code_order_backward_transitions'] == 0
    assert result['adjacent_batch_step_ms'] == [150., 147.5]


def test_disagreements_use_only_valid_days_and_keep_each_comparison_separate():
    def row(day, category, **kwargs):
        return dict(date=day, category=category, column='f01', comparison='ACB_total', coverage='all_primary', **kwargs)
    rows = [row('2024-07-08', '未变'), row('2025-06-30', '小变'), row('2026-06-30', '明显变化', valid=False)]
    result = category_disagreements(rows)
    assert len(result) == 1 and result[0]['days'] == 2
    assert '2026-06-30' not in result[0]['categories']


def test_impact_inventory_keeps_frozen_and_added_columns_distinct():
    common = dict(date='2026-06-30', coverage='all_primary', comparison='ACB_total', category='未变')
    rows = [dict(common, frozen=True), dict(common, frozen=False), dict(common, frozen=True, valid=False)]
    result = impact_counts(rows)
    assert {row['inventory']: row['columns'] for row in result} == {'all348': 2, 'frozen328': 1}


def test_evidence_reader_checks_source_hash_before_loading(tmp_path):
    import pytest
    import szse_production_common as common
    target = tmp_path/'receipt.json.gz'
    common.save_receipt(target, dict(status='complete'))
    assert checked(target, common.sha(target))['status'] == 'complete'
    with pytest.raises(ValueError, match='source SHA'):
        checked(target, 'different-source')


def test_guard_export_resolves_run_guarded_manifest_pointer(tmp_path):
    import json
    report = tmp_path/'resource.json'
    report.write_text(json.dumps(dict(exit_code=0, git_revision='accepted',
        resource_usage=dict(cpu_usage_seconds=123., memory_peak_bytes=456))), encoding='utf-8')
    pointer = tmp_path/'native.guard.json'
    pointer.write_text(str(report.resolve())+'\n', encoding='utf-8')
    result = guard_record(pointer)
    assert result['exit_code'] == 0 and result['git_revision'] == 'accepted'
    assert result['resource_usage']['cpu_usage_seconds'] == 123.
    assert result['manifest_path'] == str(report.resolve())
    assert guard_record(report)['manifest_sha256'] == result['manifest_sha256']
