"""沪深观察评价的列登记与标签合同。"""
from copy import deepcopy
import json

from szse683_atlas_prices import CONTRACT

SZSE_COLLECTION_SHA = '3837fdfe461bf053eeb1f59d6aef8f6e2d550dfe3c11aac2875cd802b11549f6'
SSE_CONTRACT = {**deepcopy(CONTRACT), 'schema': 'sse683-observational-returns-v1'}


def evaluation_manifest_sha256(exchange, science):
    if exchange == 'XSHE':
        return science['feature_manifest_sha256']
    if exchange != 'XSHG':
        raise ValueError('未知交易所')
    from algobench.formal_sse_production import production_manifest
    manifest = production_manifest()
    if science.get('scope_sha256') != manifest['scope_sha256']:
        raise ValueError('沪市集合与生产scope身份不同')
    return manifest['content_sha256']


def market_settings(exchange, collection_sha=None):
    if exchange == 'XSHE':
        if collection_sha not in (None, SZSE_COLLECTION_SHA):
            raise ValueError('深市集合身份改变')
        return dict(exchange=exchange, columns=344, stock_days=1957362, slots=4096,
                    collection_sha256=SZSE_COLLECTION_SHA, contract=deepcopy(CONTRACT))
    if exchange != 'XSHG':
        raise ValueError('未知交易所')
    if not collection_sha or len(collection_sha) != 64 or any(c not in '0123456789abcdef' for c in collection_sha):
        raise ValueError('沪市必须绑定明确的集合SHA256')
    return dict(exchange=exchange, columns=340, stock_days=1560216, slots=3072,
                collection_sha256=collection_sha, contract=deepcopy(SSE_CONTRACT))


def market_metadata(exchange):
    import evaluate_szse_model328_factors as core
    from algobench.formal_corrected344_manifest import (
        CURRENT_METHOD_REGISTRY, CURRENT_METHOD_SCOPE, load_corrected344_manifest)
    if exchange == 'XSHE':
        return core.metadata(load_corrected344_manifest(CURRENT_METHOD_SCOPE),
                             registry_path=CURRENT_METHOD_REGISTRY, expected_count=344)
    if exchange != 'XSHG':
        raise ValueError('未知交易所')
    from algobench.formal_sse_production import production_manifest
    from algobench.formal_sse_calibration import scope_manifest
    scope = scope_manifest(method_version=3)
    registrations = {r['column']: r for r in scope['registrations']}
    manifest = production_manifest()
    rows = core.metadata(manifest, registry_path=CURRENT_METHOD_REGISTRY, expected_count=340)
    if [r['factor_id'] for r in rows] != scope['columns']:
        raise ValueError('沪市评价列序与冻结登记不一致')
    for row in rows:
        registration = registrations.get(row['factor_id'])
        row['scope_sha256'] = scope['content_sha256']
        row['domain_source'] = ('沪市scope未登记domain；复用共同v7注册表及原显示分箱范围；'
                                '撤单相位[-1,1]、深度匹配[0,1]，越界另计且不裁剪。')
        if registration:
            row.update(category=registration['category'],
                       registration_identity=registration['registration_identity'],
                       definition_sha256=registration['definition_sha256'],
                       sse_definition=json.loads(registration['definition_json']))
        else:
            row['registration_source'] = 'frozen_sse_production_manifest_shared_registry'
    return rows
