"""迁移后的证据应绑定实际实现文件，兼容入口仍可单独追溯。"""
import importlib
from pathlib import Path


def test_factor_contract_inputs_include_executing_preregister_source(monkeypatch):
    root = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(root / 'scripts'))
    audit = importlib.import_module('audit_sse_factor_contracts')
    implementation = importlib.import_module('algobench.formal_preregister_loader')
    inputs = [p.resolve() for p in audit.contract_input_files()]
    assert Path(implementation.__file__).resolve() in inputs
    assert (root / '因子/algobench/src/algobench/formal_preregister_loader.py').resolve() in inputs
    assert all(p.is_file() for p in inputs)
