import numpy as np
import pandas as pd


def test_automatic_priority_preserves_descending_workload_through_disjoint_query_ranges():
    from algobench.formal_workload_priority import HeavyStockPriority, rank_heavy_stocks
    from snapshot.query_plan import QueryPlan
    frame = pd.DataFrame(dict(code=['000001', '000002', '000003', '300001'],
        num_trades=[100_000, np.nan, 400_000, 400_000]))
    settings = HeavyStockPriority(enabled=True, maximum_codes=3)
    ranked = rank_heavy_stocks(frame, frame.code.tolist(), settings)
    assert ranked['priority_codes'] == ['000003', '300001', '000001']
    assert ranked['missing_codes'] == ['000002']
    assert rank_heavy_stocks(frame.iloc[::-1], frame.code.tolist(), settings)['input_sha256'] == ranked['input_sha256']
    plan = QueryPlan.for_research('2024-01-02', frame.code.tolist(), tables=('trade',),
        range_priority_codes=ranked['priority_codes'])
    blocks = plan.code_range_blocks()
    assert blocks[:3] == (('000003',), ('300001',), ('000001',))
    assert sorted(code for block in blocks for code in block) == sorted(frame.code.tolist())


def test_priority_reference_reads_use_shared_parser_slots_and_release_on_failure(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import json
    from pathlib import Path
    from types import SimpleNamespace
    import pyarrow as pa
    import pytest
    from algobench.formal_model328_sources import ModelSources
    import algobench.formal_workload_priority as priority
    from snapshot.day_pipeline import SharedCompute
    from snapshot.resource_ledger import ResourceLedger
    root = Path(__file__).resolve().parents[3]
    resources = json.loads((root/'因子/algobench/configs/szse_model328_resources_v1.json').read_text())
    resources['heavy_stock_priority']['enabled'] = True
    ledger = ResourceLedger(str(tmp_path/'ledger'), 16, 80*1024**3)
    previous_threads = pa.cpu_count()
    class ReferenceUnavailable(Exception):
        pass
    def check_read(*args):
        assert ledger.snapshot()['active_slots'] == 4
        assert pa.cpu_count() == 4
        raise ReferenceUnavailable('bounded reference failure')
    monkeypatch.setattr(priority, 'automatic_stock_priority', check_read)
    source = ModelSources.__new__(ModelSources)
    source.begin = lambda day:None
    source.resources = resources
    source.preflight = {'config':{'path':'config'}}
    source.runtime, source.quote_root, source.cfg = 'runtime', 'quotes', object()
    source.identity = {'revision':'revision'}
    def codes(day):
        assert ledger.snapshot()['active_slots'] == 4
        return ['000001']
    source.codes = codes
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            shared = SharedCompute(executor, workers=16, memory_bytes=80*1024**3, resource_ledger=ledger)
            source.args = SimpleNamespace(feature_manifest='scope', scratch_root=tmp_path/'scratch', shared_compute=shared)
            with pytest.raises(ReferenceUnavailable):
                source.old('2024-12-30', 'test', SimpleNamespace(root=tmp_path/'out', hot_root=tmp_path/'hot'))
            assert ledger.snapshot()['active_slots'] == 0
            with shared.extraction(4):
                assert ledger.snapshot()['active_slots'] == 4
    finally:
        pa.set_cpu_count(previous_threads)
