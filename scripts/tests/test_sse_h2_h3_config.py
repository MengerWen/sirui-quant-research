from copy import deepcopy
from pathlib import Path
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / '因子/algobench/src'))
sys.path.insert(0, str(ROOT / 'scripts'))
from algobench.formal_sse_calibration import kernel_config, bind_marketability, scope_manifest
from calibrate_kernel_scales import load_full_period_calibration_config


def test_v2_changes_only_schema_and_scope_and_preserves_all_six_sources():
    base = ROOT / '因子/algobench/configs'
    old = yaml.safe_load((base / 'formal_kernel_calibration_sse_public_entry_340_v1.yaml').read_text(encoding='utf8'))
    new = yaml.safe_load((base / 'formal_kernel_calibration_sse_public_entry_340_v2.yaml').read_text(encoding='utf8'))
    expected = deepcopy(old)
    expected['schema_version'] = 'formal_kernel_calibration_sse_public_entry_340_v2'
    expected['provenance']['feature_scope_sha256'] = scope_manifest(method_version=3)['content_sha256']
    assert new == expected
    first, second = kernel_config(), kernel_config(method_version=3)
    assert first.scale_contract == second.scale_contract
    assert first.provenance['feature_scope_sha256'] == scope_manifest()['content_sha256']
    assert second.provenance['feature_scope_sha256'] == scope_manifest(method_version=3)['content_sha256']
    scales = dict.fromkeys(second.scale_names, 2.)
    assert bind_marketability(scales, source_sha256='a'*64, method_version=3)[1]['scope_sha256'] == second.provenance['feature_scope_sha256']


def test_v2_rejects_parent_scope(tmp_path):
    base = ROOT / '因子/algobench/configs'
    value = yaml.safe_load((base / 'formal_kernel_calibration_sse_public_entry_340_v2.yaml').read_text(encoding='utf8'))
    value['provenance']['feature_scope_sha256'] = scope_manifest()['content_sha256']
    path = tmp_path / 'wrong.yaml'
    path.write_text(yaml.safe_dump(value), encoding='utf8')
    with pytest.raises(ValueError, match='provenance'):
        load_full_period_calibration_config(path)
