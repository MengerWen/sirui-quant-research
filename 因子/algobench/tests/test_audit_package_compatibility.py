"""共享审计逻辑迁移后，旧入口、worker 状态和历史算法保持可核对。"""
import importlib
import importlib.util
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize('old,new', [
    ('sse_stage1_common', 'server_inputs'),
    ('probe_sse_visibility_reuse', 'visibility_reuse'),
    ('audit_visible_factor_dependencies', 'visible_factors'),
    ('benchmark_visible_g1', 'visible_g1'),
])
def test_legacy_import_resolves_same_module_state(monkeypatch, old, new):
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    legacy = importlib.import_module(old)
    current = importlib.import_module('algobench.audits.' + new)
    assert legacy is current
    if hasattr(current, 'TABLES'):
        state = {'sentinel': object()}
        monkeypatch.setattr(legacy, 'TABLES', state)
        assert current.TABLES is state
        if hasattr(current, 'worker'):
            assert current.worker.__globals__['TABLES'] is state


@pytest.mark.parametrize('name', ['visibility_reuse', 'visible_factors', 'visible_g1'])
def test_package_cli_help_exits_before_any_business_run(monkeypatch, capsys, name):
    module = importlib.import_module('algobench.audits.' + name)
    monkeypatch.setattr(sys, 'argv', [name, '--help'])
    with pytest.raises(SystemExit) as caught:
        module.main()
    assert caught.value.code == 0
    assert 'usage:' in capsys.readouterr().out


def test_receipt_roundtrip_preserves_deterministic_gzip_and_numpy_values(tmp_path):
    from algobench.audits.visible_factors import read_receipt, save_receipt
    path = tmp_path / 'nested' / 'receipt.json.gz'
    value = {'value': np.int64(4), 'missing': float('nan'), 'text': '中文'}
    save_receipt(path, value)
    first = path.read_bytes()
    assert read_receipt(path) == {'value': 4, 'missing': None, 'text': '中文'}
    save_receipt(path, value)
    assert path.read_bytes() == first


@pytest.mark.parametrize('bytes_text,empty_trade', [(False, False), (True, False), (False, True)])
def test_packaged_visibility_matches_frozen_historical_oracle(bytes_text, empty_trade):
    from algobench.audits import legacy_visibility as current
    source = ROOT / 'reports/2026-10/2026-10-07-old-factor-sse-visibility-evidence/sse_visibility_mask.py'
    spec = importlib.util.spec_from_file_location('frozen_visibility_test_oracle', source)
    legacy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(legacy)
    order = pd.DataFrame(dict(order_id=[1,2,3], seq=[1,2,3], qty=[10,10,5], price=[10.,10.,0.],
        side=['B','S','B'], ord_type=['L','L','M'], data_time=['2026-06-30 09:30:01']*3))
    trade = pd.DataFrame(dict(seq=[4], bid_id=[1], ask_id=[2], qty=[10], price=[10.],
                             data_time=['2026-06-30 09:30:02']))
    cancel = pd.DataFrame(dict(seq=[5], order_id=[3], qty=[5], data_time=['2026-06-30 09:30:01']))
    if bytes_text:
        for column in ('side', 'ord_type'):
            order[column] = order[column].str.encode('ascii')
    if empty_trade:
        trade = trade.iloc[:0]
    expected = legacy.mask_tables(order, trade, cancel)
    actual = current.mask_tables(order, trade, cancel)
    for left, right in zip(actual[:3], expected[:3]):
        pd.testing.assert_frame_equal(left, right)
    assert actual[3] == expected[3]
    for left, right in zip(current.compress_channel_sequence(order, trade, cancel, .4),
                           legacy.compress_channel_sequence(order, trade, cancel, .4)):
        pd.testing.assert_frame_equal(left, right)
