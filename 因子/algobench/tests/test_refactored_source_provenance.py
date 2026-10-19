"""迁移后的证据应绑定实际实现文件，兼容入口仍可单独追溯。"""
import importlib
from pathlib import Path
import pytest


def test_factor_contract_inputs_include_executing_preregister_source(monkeypatch):
    root = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(root / 'scripts'))
    audit = importlib.import_module('audit_sse_factor_contracts')
    implementation = importlib.import_module('algobench.formal_preregister_loader')
    inputs = [p.resolve() for p in audit.contract_input_files()]
    assert Path(implementation.__file__).resolve() in inputs
    assert (root / '因子/algobench/src/algobench/formal_preregister_loader.py').resolve() in inputs
    assert all(p.is_file() for p in inputs)


@pytest.mark.parametrize("launcher", [
    "run_2026q2_logic_study.sh", "run_2026q2_intraday_continuation.sh",
    "run_single_day_benchmark.sh",
])
def test_formal_launcher_records_publication_implementation_identity(launcher):
    root = Path(__file__).resolve().parents[3]
    implementation = importlib.import_module("algobench.artifact_io")
    relative = Path(implementation.__file__).resolve().relative_to(root).as_posix()
    source = (root / "scripts" / launcher).read_text(encoding="utf-8")
    inputs = source.split("sha256sum", 1)[1].split('> "$RUN_DIR/evidence/input_files.sha256"', 1)[0]
    assert relative in inputs
