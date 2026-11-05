"""深市 344 三周期研究的独立科学身份。"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
import json
import hashlib
import math

import yaml

from .contracts import ContractError, logical_hash
from .open5m_330_contract import load_open5m_330_contract, monthly_expanding_folds

CONFIG = Path(__file__).resolve().parents[3] / 'configs/szse344_multih_v1.yaml'
V2_CONFIG = CONFIG.with_name('szse344_multih_v2.yaml')
HORIZONS = {'m10': '09:46', 'morning': '11:30', 'close': '15:00'}
QUANTILES = (.01, .05, .10, .20)


@dataclass(frozen=True)
class Szse344Contract:
    config: dict
    science: object

    @property
    def study_id(self):
        return self.config['study_id']

    def contract_hash(self):
        modules = Path(__file__).parent
        paths = [*modules.glob('szse344_*.py'), *modules.glob('open5m_330_*.py'),
            modules / 'bootstrap.py', modules / 'contracts.py', modules.parent / 'signal_horizon.py',
            CONFIG.parents[3] / 'scripts/run_szse344_multih.py']
        if self.config['schema_version'] == 'szse344_multih_v2':
            paths.append(CONFIG.parents[3] / 'scripts/run_szse344_stage1.py')
        source = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(paths)}
        return logical_hash({'config': self.config, 'legacy': self.science.contract_hash(), 'source': source})

    def folds(self, calendar):
        days = tuple(date.fromisoformat(str(d)) for d in calendar)
        if days != tuple(sorted(set(days))):
            raise ContractError('交易日历必须唯一且递增')
        start, end = map(date.fromisoformat, self.config['development'])
        dev = tuple(d for d in days if start <= d <= end)
        if len(dev) != 425 or dev[0] != start or dev[-1] != end:
            raise ContractError('Development 必须完整覆盖 425 个交易日')
        folds = monthly_expanding_folds(dev, initial_train_end=date(2024, 6, 30))
        if len(folds) != 15 or sum(len(f.validation_dates) for f in folds) != 308:
            raise ContractError('Development 必须为15折、308个OOF交易日')
        return folds


def load_contract(path=CONFIG):
    path = Path(path)
    config = yaml.safe_load(path.read_text(encoding='utf-8'))
    versions = {'szse344_multih_v1': CONFIG, 'szse344_multih_v2': V2_CONFIG}
    reference = versions.get(config.get('schema_version'))
    if reference is None or config != yaml.safe_load(reference.read_text(encoding='utf-8')):
        raise ContractError('配置偏离已登记的 szse344_multih 合同')
    legacy = load_open5m_330_contract(path.parent / config['legacy_config'])
    # 复用原训练参数原语；v2可执行的63方法范围由独立批准清单约束。
    science = replace(legacy, tree_axes=replace(legacy.tree_axes, lambda_l2=tuple(config['lambda_l2'])),
        rounds=replace(legacy.rounds, max_boost_round_by_learning_rate={float(k): v for k, v in config['round_ceilings'].items()}))
    return Szse344Contract(config, science)


def checkpoints(rate, ceiling):
    if not math.isfinite(rate) or rate <= 0 or ceiling < 1:
        raise ContractError('学习率及轮数上限必须为正')
    step = math.ceil(1 / rate)
    return sorted(set(range(step, ceiling + 1, step)) | {ceiling})


def immutable_json(path, payload):
    """相同字节可重用，已存在的不同清单不可覆盖。"""
    path = Path(path)
    data = (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n').encode('utf-8')
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != data:
            raise ContractError(f'不可变工件身份不符：{path}')
    else:
        with path.open('xb') as handle:
            handle.write(data)
    return logical_hash(payload)


def require_authorization(record, *, phase, contract_hash, input_hash, threshold=None):
    if threshold is not None and not math.isfinite(threshold):
        raise ContractError('Sharpe 门槛必须为有限数值')
    if not isinstance(record, dict) or record.get('user_confirmed') is not True:
        raise ContractError('缺少用户确认记录')
    if phase not in record.get('phases', []) or not str(record.get('reference', '')).strip():
        raise ContractError('用户确认记录缺少本阶段或原始授权出处')
    if record.get('contract_hash') != contract_hash or record.get('input_hash') != input_hash:
        raise ContractError('用户确认记录未绑定当前合同和输入')
    if phase in {'final-refit', 'test'} and (threshold is None or record.get('sharpe_threshold') != threshold):
        raise ContractError('最终重训和 test 必须显式提供已确认的 Sharpe 门槛')
