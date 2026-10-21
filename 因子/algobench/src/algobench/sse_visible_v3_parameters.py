"""v3定义验收读取已冻结R19，单独识别两个历史estimator名称。"""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
from unittest.mock import patch

R19_SHA256 = 'd7d50a0d5535ba8ef4536720985e468b7f721bc439ba8b3a21f04e94580637cc'


def historical_contracts(document):
    from .formal_parameter_contracts import PARAMETER_CONTRACTS
    expected = deepcopy(PARAMETER_CONTRACTS)
    expected['p03_depletion_scale']['observation'] = 'strongest_kernel_weighted_shock_observable_recovery_v2'
    expected['f85_depth_scale']['estimator'] = 'positive_median_div_ln2_group_fallback'
    expected['z12_depth_scales']['estimator'] = 'positive_median_div_ln2_stock_group_fallback'
    actual = document['structural_calibration'].get('parameter_contracts')
    if actual != expected:
        raise ValueError('R19 historical estimator names differ from the audited source')
    return expected


@contextmanager
def frozen_definition_validation(path):
    """所有原有内容、日期、尺度、来源和候选门校验继续执行。"""
    from . import formal_structural_binding as binding
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != R19_SHA256:
        raise ValueError('v3 definition acceptance requires the exact frozen R19 source')
    document = json.loads(raw)
    historical = historical_contracts(document)
    with patch.object(binding, 'PARAMETER_CONTRACTS', historical):
        yield dict(source_sha256=digest, frozen_values_changed=False,
            purpose='definition acceptance only; old replay calibration is not current-production admission',
            historical_estimator_labels={'f85_depth_scale':historical['f85_depth_scale']['estimator'],
                                         'z12_depth_scales':historical['z12_depth_scales']['estimator']})
