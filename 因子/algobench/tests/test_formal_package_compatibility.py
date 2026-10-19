"""正式评价子包保留旧导入、可变模块状态与序列化入口。"""
import importlib
import pickle

import pytest


@pytest.mark.parametrize('old,new', [
    ('formal_panel', 'panel'), ('formal_evaluation_specs', 'evaluation'),
    ('formal_artifact_graph', 'artifacts'), ('formal_reference', 'reference'),
    ('formal_label_pipeline', 'labels'), ('intraday_label_pipeline', 'intraday_labels'),
    ('formal_preregister_loader', 'preregister'), ('formal_labels', 'label_specs'),
])
def test_old_module_name_keeps_same_module_object(old, new):
    # 这些字符串也可用于旧 pickle 和 forkserver preload。
    legacy = importlib.import_module('algobench.' + old)
    canonical = importlib.import_module('algobench.formal.' + new)
    assert legacy is canonical


def test_legacy_monkeypatch_reaches_panel_execution_globals(monkeypatch):
    from algobench import formal_panel as old
    from algobench.formal import panel
    sentinel = object()
    monkeypatch.setattr(old, '_cached_engine', sentinel)
    assert panel.run_formal_windows.__globals__['_cached_engine'] is sentinel


def test_window_spec_roundtrips_through_canonical_pickle_path():
    from algobench.formal_evaluation_specs import default_factor_window_spec
    value = default_factor_window_spec()
    assert pickle.loads(pickle.dumps(value)) == value
    assert type(value).__module__ == 'algobench.formal.evaluation'
