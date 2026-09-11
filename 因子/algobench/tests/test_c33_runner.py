from datetime import time
import importlib.util
import json
import copy
from pathlib import Path
import sys

import pandas as pd
import pytest

from algobench.formal_evaluation_specs import FactorWindowSpec

ROOT = Path(__file__).resolve().parents[3]


def module(name):
    if str(ROOT / 'scripts') not in sys.path:
        sys.path.insert(0, str(ROOT / 'scripts'))
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / f'{name}.py')
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def test_complete_candidate_comparison_checks_input_and_exact_integers(tmp_path):
    tool = module('benchmark_c33_candidates')
    compare = tool.compare_complete_runs
    roots = [tmp_path / 'baseline', tmp_path / 'candidate']
    result = dict(complete_business_run=True, correctness_passed=True, relation_coverage_passed=True,
                  resource_limits_passed=True, timing_complete=True, business_wall_seconds=80.)
    manifest = dict(schema='c33-full-market-summary-v2', contract_hash='contract', date='2026-04-01',
                    universe_hash='universe', input_hash='input', runtime_config_hash='runtime', runtime_config={'cpu_limit': 16})
    for i, root in enumerate(roots):
        (root / 'tables').mkdir(parents=True)
        for name, value in [('RESULT.json', dict(result, business_wall_seconds=80. - 10 * i)),
                            ('run_manifest.json', manifest), ('business_result.json', dict(tables={'input_quality': 2}))]:
            (root / name).write_text(json.dumps(value), encoding='utf-8')
        pd.DataFrame(dict(code=['A', 'B'], pairs=pd.array([2**53 + 1, 2], dtype='Int64'),
                          worker_wall_seconds=[1. + i, 2.], business_revision=str(i))).iloc[::-1 if i else 1].to_parquet(root / 'tables/input_quality.parquet')
    compared = compare(roots)
    assert compared['complete_candidates'] == 2
    assert compared['selected_root'] == str(roots[1])
    inventory = tmp_path / 'reuse.md'
    inventory.write_text('Shared replay and publication.', encoding='utf-8')
    with pytest.raises(ValueError, match='performance-passed'):
        tool.write_selection(compared, inventory)
    (roots[1] / 'RESULT.json').write_text(json.dumps(dict(result, business_wall_seconds=58., performance_passed=True)), encoding='utf-8')
    tool.write_selection(compare(roots), inventory)
    assert json.loads((roots[1] / 'RESULT.json').read_text())['resource_search_complete'] is True
    assert json.loads((roots[1] / 'performance/runtime_config.json').read_text()) == {'cpu_limit': 16}
    assert (roots[1] / 'performance/reuse_inventory.md').read_bytes() == inventory.read_bytes()
    changed = pd.read_parquet(roots[1] / 'tables/input_quality.parquet')
    changed.loc[changed.code.eq('A'), 'pairs'] += 1
    changed.to_parquet(roots[1] / 'tables/input_quality.parquet')
    with pytest.raises(AssertionError):
        compare(roots)
    (roots[1] / 'run_manifest.json').write_text(json.dumps(dict(manifest, input_hash='changed')), encoding='utf-8')
    with pytest.raises(ValueError, match='scope differs'):
        compare(roots)


def test_seal_queries_launcher_liveness_without_signals(tmp_path, monkeypatch):
    import os

    seal = module('seal_c33_run')
    for name in ('RESULT.json', 'business_result.json', 'run_manifest.json', 'guard.json'):
        (tmp_path / name).write_text('{}', encoding='utf-8')
    (tmp_path / 'guard_manifest.json').write_text(str(tmp_path / 'guard.json'), encoding='utf-8')
    (tmp_path / 'launcher.pid').write_text(str(os.getpid()), encoding='ascii')
    monkeypatch.setattr(seal, 'write_json', lambda *args: None)
    monkeypatch.setattr(seal, 'inspect_scope', lambda *args: {})
    monkeypatch.setattr(seal, 'validate_terminal', lambda *args: None)

    def forbidden_signal(pid, sig):
        raise AssertionError('launcher liveness must not send a signal')

    if os.name == 'nt':
        monkeypatch.setattr(os, 'kill', forbidden_signal)
    with pytest.raises(ValueError, match='launcher/guard PID still exists'):
        seal.seal(tmp_path)


def test_terminal_failure_publishes_local_logs_and_preserves_blocks(tmp_path, monkeypatch):
    import importlib
    reconcile = module('reconcile_c33_failure')
    hot, root = tmp_path / 'hot', tmp_path / 'published'
    (hot / 'work').mkdir(parents=True)
    root.mkdir()
    (hot / 'work/run_manifest.json').write_text(json.dumps(dict(schema='c33-full-market-summary-v2')), encoding='utf-8')
    for name in ('formal.log', 'launcher.log'):
        (hot / name).write_text('terminal output\n', encoding='utf-8')
    guard = dict(end_ts='terminal', argv=[str(root), str(hot)], scope_unit='guard-c33-test.scope', exit_code=1, git_revision='revision')
    guard_path = root / 'canonical-guard.json'
    guard_path.write_text(json.dumps(guard), encoding='utf-8')
    (root / 'guard_manifest.json').write_text(str(guard_path), encoding='utf-8')
    monkeypatch.setattr(reconcile, 'validate_hot_root', lambda path: hot)
    monkeypatch.setattr(importlib.import_module('seal_c33_run'), 'inspect_scope', lambda unit: {'empty': True})
    reconcile.reconcile(root, hot)
    for name in ('formal.log', 'launcher.log'):
        assert (root / name).read_bytes() == (hot / name).read_bytes()
    assert (root / 'PRESERVE_PROGRESS.json').exists() and hot.exists()


def stock_inputs():
    common = dict(channel_no=1, code='000001')
    orders = pd.DataFrame([
        dict(common, seq=1, data_time='2026-04-01 09:29:59', qty=100, price=10., side='B', order_id=1, ord_type='L'),
        dict(common, seq=2, data_time='2026-04-01 09:29:59.100', qty=200, price=10.01, side='S', order_id=2, ord_type='L'),
        dict(common, seq=3, data_time='2026-04-01 09:30:00', qty=100, price=10.01, side='B', order_id=3, ord_type='L'),
    ])
    orders['data_time'] = pd.to_datetime(orders.data_time, format='mixed')
    trades = pd.DataFrame([dict(common, seq=4, data_time=pd.Timestamp('2026-04-01 09:30:00'), qty=100,
                                price=10.01, bid_id=3, ask_id=2)])
    cancels = pd.DataFrame([dict(common, seq=5, data_time=pd.Timestamp('2026-04-01 09:30:00.100'), qty=100, order_id=2)])
    window = FactorWindowSpec('c33', 'XSHE', 'open5m', time(9, 30), time(9, 35), 'same_day', 'test')
    return (orders, trades, cancels), window


def test_stock_worker_replays_context_once_and_emits_original_submissions():
    run = module('run_c33_prescreen')
    (orders, trades, cancels), window = stock_inputs()
    frame, grid, quality = run.build_stock((orders, trades, cancels), '2026-04-01', window)
    assert len(frame) == 1
    assert frame.qty.iloc[0] == 100
    assert frame.q_depth_opponent_best_0ms.iloc[0] == .5
    assert quality['replay_count'] == 1
    assert quality['raw_trades'] == 1
    assert grid.loc[grid.window_ms.eq(1000) & grid.second.eq(1), 'prior_volume'].max() == 100


def test_v2_stock_worker_requires_full_depth_and_history():
    from algobench.c33_contract import C33SummaryConfig
    run = module('run_c33_prescreen')
    raw, window = stock_inputs()
    frame, grid, quality = run.build_stock(raw, '2026-04-01', window, config=C33SummaryConfig())
    assert len(frame) == 1 and quality['replay_count'] == 1
    assert frame.q_opposite_depth5.isna().all()
    assert frame.q_volume_10s.isna().all()
    assert frame.depth_invalid_reason.iloc[0] == 'insufficient_levels'
    assert frame.volume_invalid_reason.iloc[0] == 'insufficient_history'
    assert set(grid.window_ms) == {10000}
    assert not any(name.startswith('rv_') for name in frame)


def test_v2_business_summary_publishes_verified_tables(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from algobench.c33_contract import C33SummaryConfig, C33RuntimeConfig
    from algobench.c33_prepared import RelationUniverse
    import algobench.runtime_resources as resources
    run = module('run_c33_prescreen')
    config, runtime = C33SummaryConfig(), C33RuntimeConfig()
    raw, window = stock_inputs()
    frame, frequency, quality = run.build_stock(raw, '2026-04-01', window, config=config)
    hot, durable = tmp_path / 'hot', tmp_path / 'durable'
    root = hot / 'work'
    for name in ('quality', 'performance', 'report', 'evidence'):
        (root / name).mkdir(parents=True)
    codes = ['000001', '000002']
    manifest = dict(universe_hash=RelationUniverse(tuple(codes)).fingerprint,
                    schema=config.schema_version, date='2026-04-01', revision='a' * 40,
                    contract_hash=config.fingerprint, labels_accessed=False, l2_raw_disk_cache=False)
    run.write_json(root / 'run_manifest.json', manifest)
    monkeypatch.setattr(resources, 'resource_snapshot', lambda **kw: dict(effective_cpu_cores=16,
        memory=[dict(cgroup_path='/task', memory_current_bytes=resources.GIB, headroom_bytes=99 * resources.GIB)]))
    args = SimpleNamespace(date='2026-04-01', expected_revision='a' * 40)
    run._complete_market_business(args, config, runtime, frame, [frequency], [quality], codes,
        root, durable, hot, manifest, [], lambda *args: None, SimpleNamespace(events=[]))
    business = json.loads((durable / 'business_result.json').read_text())
    assert business['complete_business_run'] and business['relation_coverage_passed']
    assert set(['input_quality', 'quantity_summary', 'continuous_summary', 'stock_coverage', 'recurrence_summary',
                'ratio_summary', 'wave_summary', 'state_summary', 'cross_section_summary', 'liquidity_frequency']).issubset(business['tables'])
    for name, digest in json.loads((durable / 'evidence/business-sha256.json').read_text()).items():
        assert run.sha256(durable / name) == digest
    from algobench.c33_day_state import day_identity, validate_day_package
    from algobench.new_factor_prescreen_history import DayShardValidationError
    identity = day_identity(revision='a' * 40, contract_hash=config.fingerprint, day='2026-04-01',
                            universe_hash=manifest['universe_hash'], input_hash=business['input_hash'])
    result = dict(identity, business_revision='a' * 40, business_exit_code=0, business_wall_seconds=42.,
                  complete_business_run=True, correctness_passed=True, timing_complete=True, resource_limits_passed=True)
    run.write_json(durable / 'RESULT.json', result)
    validate_day_package(durable, identity=identity)
    with pytest.raises(DayShardValidationError, match='input_hash'):
        validate_day_package(durable, identity={**identity, 'input_hash': 'f' * 64})


@pytest.mark.parametrize('resource_failure', [False, True])
def test_v2_complete_timing_includes_cleanup_and_terminal_resources(tmp_path, monkeypatch, resource_failure):
    reconcile = module('reconcile_c33_failure')
    result = dict(complete_business_run=True, correctness_passed=True, relation_coverage_passed=True,
                  business_start_monotonic_ns=1_000_000_000, compute_publish_wall_seconds=58., performance_target_seconds=60.)
    manifest = dict(runtime_config=dict(cpu_limit=16.))
    guard = dict(exit_code=0, memory_max='100G', cpu_quota='1600%', scope_memory_peak_bytes=1024,
                 scope=dict(events_delta=dict(oom=0, oom_kill=0)),
                 parent_slice=dict(high=120 * 1024**3, events_delta=dict(oom=0, oom_kill=int(resource_failure))))
    monkeypatch.setattr(reconcile.time, 'monotonic_ns', lambda: 62_000_000_000)
    with pytest.raises(ValueError, match='cleanup'):
        reconcile.complete_v2_timing(tmp_path, guard, manifest, result)
    (tmp_path / 'hot_cleanup.json').write_text('{"removed":true}')
    actual = reconcile.complete_v2_timing(tmp_path, guard, manifest, result)
    assert actual['business_wall_seconds'] == 61.
    assert actual['performance_passed'] is False
    assert actual['resource_limits_passed'] is (not resource_failure)
    before = (tmp_path / 'RESULT.json').read_bytes()
    reconcile.complete_v2_timing(tmp_path, guard, manifest, actual)
    assert (tmp_path / 'RESULT.json').read_bytes() == before


def test_unknown_submission_is_counted_and_invalidates_later_book():
    run = module('run_c33_prescreen')
    (orders, trades, cancels), window = stock_inputs()
    orders.loc[2, 'side'] = '?'
    frame, _, quality = run.build_stock((orders, trades, cancels), '2026-04-01', window)
    assert len(frame) == 1 and frame.side.iloc[0] == '?'
    assert quality['unknown_side'] == 1


def test_invalid_quantity_is_reported_without_integer_rounding():
    run = module('run_c33_prescreen')
    (orders, trades, cancels), window = stock_inputs()
    orders['qty'] = orders.qty.astype(float)
    orders.loc[2, 'qty'] = 100.5
    frame, _, quality = run.build_stock((orders, trades, cancels), '2026-04-01', window)
    assert len(frame) == 0
    assert quality['invalid_qty'] == 1


def test_worker_never_reads_labels_or_writes_raw_event_cache(monkeypatch):
    run = module('run_c33_prescreen')
    raw, window = stock_inputs()
    def forbidden(*args, **kwargs):
        raise AssertionError('raw L2 worker must not perform file I/O')
    monkeypatch.setattr(pd, 'read_parquet', forbidden)
    monkeypatch.setattr(pd.DataFrame, 'to_parquet', forbidden)
    frame, _, _ = run.build_stock(raw, '2026-04-01', window)
    assert len(frame) == 1


def test_html_updater_requires_seal_and_preserves_unrelated_regions():
    update = module('update_c33_report')
    source = '''<article class="evidence"><h3>C3.3</h3></article><aside id="other">untouched</aside>
<section class="slide" data-label="C3.3"><h2>601 TRADING DAYS</h2><svg id="c33-daily"></svg></section>
<article class="route-card">C3.3</article><script>lineChart('c33-daily',[],{});keepOtherChart();</script>'''
    visual = {'date': '2026-04-01', 'full_history_executed': False,
              'modules': {m: {'table': f'tables/{m}.parquet', 'rows': 2} for m in 'Q T L A W R'.split()}}
    with pytest.raises(ValueError, match='sealed'):
        update.render_update(source, visual, {})
    result = dict(complete_business_run=True, correctness_passed=True, performance_passed=True,
                  sealed=True, business_wall_seconds=30.)
    text = update.render_update(source, visual, result)
    assert '<aside id="other">untouched</aside>' in text
    assert 'keepOtherChart();' in text
    assert '601 TRADING DAYS' in text
    assert "lineChart('c33-daily',[],{});" in text
    assert 'data-label="C3.3 历史初筛"' in text
    assert text.count('id="c33-daily"') == 1
    assert update.render_update(text, visual, result) == text
    assert 'SINGLE DAY' in text
    result['business_wall_seconds'] = 30.0004
    with pytest.raises(ValueError):
        update.render_update(source, visual, result)


@pytest.mark.parametrize('failure', ['none', 'business_failed', 'wrong_revision', 'live_scope', 'oom', 'timeout', 'over_30_seconds'])
def test_acceptance_rejects_unverified_terminal_states(failure):
    seal = module('seal_c33_run')
    result = dict(business_revision='a' * 40, complete_business_run=True,
                  correctness_passed=True, performance_passed=True, business_wall_seconds=30.)
    business = dict(revision='a' * 40, complete_business_run=True, correctness_passed=True,
                    modules=list('QTLAWR'), contract_hash='contract')
    manifest = dict(revision='a' * 40, contract_hash='contract')
    guard = dict(git_revision='a' * 40, end_ts='2026-09-09', exit_code=0, killed_by_guard=False,
                 memory_max='100G', lock_name='heavy_task', scope_empty_after_cleanup=True,
                 scope_memory_peak_bytes=1024, watchdog={'triggered': False},
                 scope={'events_delta': {'oom': 0, 'oom_kill': 0}},
                 parent_slice={'high': 120 * 1024**3, 'events_delta': {'oom': 0, 'oom_kill': 0}})
    if failure == 'business_failed':
        business['correctness_passed'] = False
    elif failure == 'wrong_revision':
        guard['git_revision'] = 'b' * 40
    elif failure == 'live_scope':
        guard['scope_empty_after_cleanup'] = False
    elif failure == 'oom':
        guard['scope']['events_delta']['oom_kill'] = 1
    elif failure == 'timeout':
        guard['watchdog']['triggered'] = True
    elif failure == 'over_30_seconds':
        result['business_wall_seconds'] = 30.0004
    if failure == 'none':
        seal.validate_terminal(result, business, guard, manifest)
    else:
        with pytest.raises(ValueError):
            seal.validate_terminal(result, business, guard, manifest)


def test_guard_failure_receipt_does_not_invent_business_timing(tmp_path):
    reconcile = module('reconcile_c33_failure')
    guard = tmp_path / 'canonical-guard.json'
    guard.write_text(json.dumps(dict(git_revision='a' * 40, end_ts='2026-09-09', exit_code=137,
        termination_reason='memory_max_guard_cleanup', resource_usage={'wall_seconds': 123.})))
    (tmp_path / 'guard_manifest.json').write_text(str(guard))
    (tmp_path / 'run_manifest.json').write_text(json.dumps(dict(date='2026-04-01', contract_hash='c', universe_hash='u')))
    reconcile.reconcile(tmp_path)
    result = json.loads((tmp_path / 'RESULT.json').read_text())
    assert result['business_wall_seconds'] is None
    assert result['guard_wall_seconds'] == 123.
    assert result['complete_business_run'] is result['correctness_passed'] is result['sealed'] is False
    before = (tmp_path / 'RESULT.json').read_bytes()
    reconcile.reconcile(tmp_path)
    assert (tmp_path / 'RESULT.json').read_bytes() == before


def test_terminal_local_recovery_preserves_diagnostics_and_releases_work(tmp_path, monkeypatch):
    storage = module('c33_run_storage')
    hot, durable = tmp_path / 'hot', tmp_path / 'published'
    (hot / 'work/performance').mkdir(parents=True)
    (hot / 'work/performance/stages.json').write_text('[{"stage":"Q"}]')
    (hot / 'numba-cache').mkdir()
    (hot / 'numba-cache/kernel.nbc').write_bytes(b'cache')
    (hot / 'spool').mkdir()
    (hot / 'spool/unpublished.parquet').write_bytes(b'partial')
    monkeypatch.setattr(storage, 'validate_hot_root', lambda path: Path(path).resolve())
    storage.finish_hot_run(hot, durable)
    assert not hot.exists()
    assert json.loads((durable / 'performance/stages.json').read_text()) == [{'stage': 'Q'}]
    receipt = json.loads((durable / 'hot_cleanup.json').read_text())
    assert receipt['removed'] and receipt['released_files'] == 3
    assert sorted(receipt['diagnostic_sha256']) == ['performance/stages.json']
    assert not (durable / 'numba-cache').exists()
    assert not (durable / 'spool').exists()


def test_failed_diagnostic_publication_retains_local_work(tmp_path, monkeypatch):
    storage = module('c33_run_storage')
    hot = tmp_path / 'hot'
    (hot / 'work').mkdir(parents=True)
    (hot / 'work/progress.json').write_text('{"stage":"Q"}')
    monkeypatch.setattr(storage, 'validate_hot_root', lambda path: Path(path).resolve())
    def fail(*args, **kwargs):
        raise OSError('storage unavailable')
    monkeypatch.setattr(storage, 'publish_file', fail)
    with pytest.raises(OSError, match='storage unavailable'):
        storage.finish_hot_run(hot, tmp_path / 'published')
    assert (hot / 'work/progress.json').exists()


@pytest.mark.skipif(sys.platform != 'linux', reason='production /tmp mount contract')
def test_hot_root_requires_owned_local_tmp_directory(tmp_path):
    import tempfile
    storage = module('c33_run_storage')
    with tempfile.TemporaryDirectory(prefix='sirui-c33-', dir='/tmp') as path:
        assert storage.validate_hot_root(path) == Path(path).resolve()
    with pytest.raises(ValueError, match='isolated /tmp'):
        storage.validate_hot_root(tmp_path)


def test_all_invalid_input_retains_stock_and_quality_counts():
    run = module('run_c33_prescreen')
    raw, window = stock_inputs()
    for frame in raw:
        frame['qty'] = 0
    frame, _, quality = run.build_stock(raw, '2026-04-01', window)
    assert frame.empty
    assert quality['code'] == '000001'
    assert quality['invalid_qty'] == sum(len(v) for v in raw)


def test_failed_run_cleanup_selects_disposable_shards_and_preserves_valid_reference(tmp_path):
    cleanup = module('cleanup_c33_failed_run')
    tables = tmp_path / 'tables'
    shard = tables / 'pair_recurrence.parquet' / 'part-00000.parquet'
    shard.parent.mkdir(parents=True)
    pd.DataFrame({'pair_count': [10]}).to_parquet(shard, index=False)
    reference = tables / 'quantity_count_reference.parquet'
    pd.DataFrame({'qty': [100]}).to_parquet(reference, index=False)
    broken = tables / 'unfinished.parquet'
    broken.write_bytes(b'PAR1truncated')
    selected = {p for p, _ in cleanup.disposable_tables(tmp_path)}
    assert selected == {shard, broken}
    assert reference.exists() and shard.exists()


@pytest.mark.skipif(sys.platform == 'win32', reason='forkserver is a Linux execution path')
def test_forkserver_preload_shares_compiled_replay_and_preserves_input_results(tmp_path):
    import inspect
    import os
    import subprocess
    probe = tmp_path / 'prescreen_process_probe.py'
    source = """from datetime import time
import multiprocessing
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import pandas as pd
from algobench.formal_evaluation_specs import FactorWindowSpec
from run_c33_prescreen import build_stock, prescreen_worker_ready
""" + inspect.getsource(stock_inputs) + """
if __name__ == '__main__':
    multiprocessing.set_forkserver_preload(['__main__', 'algobench.prescreen_worker_startup'])
    raw, window = stock_inputs()
    with ThreadPoolExecutor(max_workers=1) as loader:
        incoming = loader.submit(lambda: raw)
        with ProcessPoolExecutor(max_workers=2, mp_context=multiprocessing.get_context('forkserver')) as pool:
            assert pool.submit(prescreen_worker_ready).result() == 1
            actual = pool.submit(build_stock, incoming.result(), '2026-04-01', window).result()
    expected = build_stock(raw, '2026-04-01', window)
    pd.testing.assert_frame_equal(actual[0], expected[0], check_exact=True)
    pd.testing.assert_frame_equal(actual[1], expected[1], check_exact=True)
"""
    probe.write_text(source, encoding='utf-8')
    paths = [ROOT / v for v in ('scripts', '因子/algobench/src', '因子/lowlat/src', 'lv2_snapshot_workspace/src')]
    environment = {**os.environ, 'PYTHONPATH': os.pathsep.join(map(str, paths))}
    result = subprocess.run([sys.executable, str(probe)], cwd=ROOT, env=environment,
                            text=True, capture_output=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
