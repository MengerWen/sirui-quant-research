from copy import deepcopy
from pathlib import Path

import pytest

from test_formal_calibration_active_groups import corrected_runtime
from test_formal_t1_runtime import components, build
import algobench.formal_runtime_corrected344 as runtime


def counted(monkeypatch):
    runtime._VALIDATED_RUNTIME.clear()
    calls = []
    original = runtime._validate_runtime_parameters_corrected344
    def validate(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(runtime, '_validate_runtime_parameters_corrected344', validate)
    return calls


def test_content_cache_rechecks_sources_and_rejects_document_mutation(corrected_runtime, monkeypatch):
    document, window = corrected_runtime
    calls = counted(monkeypatch)
    first = runtime.validate_runtime_parameters_corrected344(document, window_spec=window)
    assert runtime.validate_runtime_parameters_corrected344(deepcopy(document), window_spec=window) == first
    assert len(calls) == 1
    changed = deepcopy(document)
    changed['parameters']['theta_qty'] *= 2
    with pytest.raises(ValueError, match='content hash differs'):
        runtime.validate_runtime_parameters_corrected344(changed, window_spec=window)
    source = Path(document['source_files']['kernel']['path'])
    source.write_bytes(source.read_bytes() + b' ')
    with pytest.raises(ValueError, match='source file content differs'):
        runtime.validate_runtime_parameters_corrected344(document, window_spec=window)
    assert len(calls) == 2


def test_window_and_scope_remain_part_of_the_cache_key(corrected_runtime, monkeypatch):
    document, window = corrected_runtime
    calls = counted(monkeypatch)
    runtime.validate_runtime_parameters_corrected344(document)
    runtime.validate_runtime_parameters_corrected344(document, window_spec=window)
    assert len(calls) == 2
    original = runtime.scope_identity
    monkeypatch.setattr(runtime, 'scope_identity', lambda **kw: {**original(**kw), 'dependency_inventory_sha256': 'f'*64})
    with pytest.raises(ValueError, match='frozen feature scope'):
        runtime.validate_runtime_parameters_corrected344(document)


def test_t1_cache_rechecks_nested_component_files(components, tmp_path, monkeypatch):
    document, window = build(components, tmp_path)
    calls = counted(monkeypatch)
    runtime.validate_runtime_parameters_corrected344(document, window_spec=window)
    runtime.validate_runtime_parameters_corrected344(document, window_spec=window)
    assert len(calls) == 1
    dependency = Path(components[2]['t1']['path'])
    dependency.write_bytes(dependency.read_bytes() + b' ')
    with pytest.raises(ValueError, match='source file content differs'):
        runtime.validate_runtime_parameters_corrected344(document, window_spec=window)
    assert len(calls) == 1
