from pathlib import Path
import sys

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
sys.path.insert(0,str(ROOT/'因子/algobench/tests'))
from test_visible_candidate_policy import inputs, policy, CONFIG
from test_formal_engine import _synthetically_calibrated_document
from algobench.data import events_from_tables
from algobench.formal_engine import EngineConfig, FormalFactorEngine, PreregisterCatalog
from algobench.formal_scorers import build_formal_scorer_registry
from algobench.visible_stream_execution import VisibleReducedPairSource


@pytest.mark.parametrize('pure',[False,True])
@pytest.mark.parametrize('version',[1,2])
def test_visible_online_reduction_preserves_memory_scores_and_qualification_counts(tmp_path,pure,version):
    document = _synthetically_calibrated_document()
    document['records'] = [r for r in document['records'] if r['base_logic'] in ('soft_repost','same_level_refresh')]
    assert {r['base_logic'] for r in document['records']} == {'soft_repost','same_level_refresh'}
    catalog = PreregisterCatalog.from_document(document)
    results, counts = {}, {}
    for mode in ('memory','stream'):
        visible,rules = policy(inputs(pure),version)
        rules.pair_execution = mode
        engine = FormalFactorEngine(catalog=catalog,scorer_registry=build_formal_scorer_registry(),
            config=EngineConfig(phase='score',pair_scoring_mode='stream',response_execution_mode='optimized',output_root=tmp_path/mode))
        with rules.activate():
            events = events_from_tables(rules.replay_order(visible.order),visible.trade,visible.cancel,CONFIG,
                continuous_only=False,passthrough_vendor_side=True)
            results[mode] = engine.run_stock_day(events,date='2026-06-30',code='000001')
        counts[mode] = dict(rules.counts)
    columns = [c for c in results['memory'].row if c != 'config_hash']
    pd.testing.assert_frame_equal(results['memory'].row[columns],results['stream'].row[columns],check_exact=True)
    assert counts['memory'] == counts['stream']
    assert isinstance(results['stream'].pair_candidates,VisibleReducedPairSource)
    assert not list(tmp_path.rglob('*.parquet'))
    for result in results.values():
        result.pair_candidates.close()
