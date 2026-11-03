"""沪市冻结参数下独立增量输入及新上市证券元数据的合同。"""
from __future__ import annotations

from copy import deepcopy
from datetime import date
from pathlib import PurePosixPath
import re

from .formal_model328_manifest import content_hash

SCHEMA = 'sse-public340-incremental-inputs-v1'


def additional_metadata(runtime, members):
    """新股沿用定参时已定义的板块/global分组，不产生新的尺度。"""
    frozen = runtime['structural_calibration']
    history = frozen['parameter_groups']['f85_depth_scale']['values']['stock_metadata_history']
    result = {}
    for day, codes in sorted(members.items()):
        if day <= frozen['dates'][-1]:
            raise ValueError('增量元数据日期必须晚于冻结定参日历')
        for code in codes:
            if not re.fullmatch(r'(?:60[0135]|688)\d{3}', code):
                raise ValueError('增量元数据只接受沪市普通A股')
            if code not in history and code not in result:
                result[code] = [dict(date=day, exchange='XSHG',
                    board='STAR' if code.startswith('688') else 'Main', liquidity='global')]
    return result


def scoring_binding(binding, metadata):
    if not metadata:
        return binding
    result = deepcopy(binding)
    frozen = result['bundle']
    history = frozen['parameter_groups']['f85_depth_scale']['values']['stock_metadata_history']
    for code, rows in metadata.items():
        if (not re.fullmatch(r'(?:60[0135]|688)\d{3}', code) or code in history
                or len(rows) != 1):
            raise ValueError('增量元数据不能覆盖已冻结的证券历史')
        row = rows[0]
        expected = dict(date=row['date'], exchange='XSHG',
            board='STAR' if code.startswith('688') else 'Main', liquidity='global')
        if (date.fromisoformat(row['date']).isoformat() != row['date']
                or row['date'] <= frozen['dates'][-1] or row != expected):
            raise ValueError('增量元数据必须使用冻结的沪市板块分组规则')
    result['additional_stock_metadata'] = deepcopy(metadata)
    result['additional_stock_metadata_sha256'] = content_hash(metadata)
    return result


def validate_inputs(value, *, runtime_sha256, scope_sha256):
    if (value.get('schema_version') != SCHEMA or value.get('status') != 'complete'
            or value.get('content_sha256') != content_hash({k:v for k,v in value.items() if k != 'content_sha256'})
            or value.get('runtime_sha256') != runtime_sha256 or value.get('scope_sha256') != scope_sha256
            or value.get('labels_or_returns_read') is not False
            or value.get('parameters_reestimated') is not False):
        raise ValueError('沪市增量输入的冻结身份或完成凭证不一致')
    days = value['dates']
    if 'requested_dates' in value:
        requested,pending=value['requested_dates'],value.get('pending_dates',[])
        gaps=value.get('source_gaps',[])
        if (not requested or requested!=sorted(set(requested)) or pending!=sorted(set(pending))
                or set(days)&set(pending) or sorted(days+pending)!=requested
                or value.get('requested_scope_complete') is not (not pending)
                or value.get('identity',{}).get('dates')!=requested
                or [row['date'] for row in gaps]!=pending):
            raise ValueError('沪市可计算日期与原请求、待补缺口不一致')
        for row in gaps:
            source=row.get('phase_source',{})
            pages=[*source.get('pages',[]),*source.get('history_probe_pages',[])]
            if (row.get('status')!='missing_phase_source' or source.get('date')!=row['date']
                    or source.get('source')!='l2.snapshot' or source.get('rows')!=0
                    or not source.get('pages') or not source.get('history_probe_pages')
                    or any(page.get('read_rows')!=0 for page in pages)
                    or type(row.get('requested_stocks')) is not int or row['requested_stocks']<=0
                    or not re.fullmatch('[0-9a-f]{64}',row.get('stock_keys_sha256',''))):
                raise ValueError('阶段源缺口缺少完整空页与股票池证据')
        for day in pending:
            if date.fromisoformat(day).isoformat()!=day or day<=value['parent_last_date']:
                raise ValueError('待补阶段源日期不是父日历之后的规范日期')
    phase_root=PurePosixPath(value['phase_root'])
    if (not phase_root.is_relative_to('/home/wenjie/hdd-store/outputs/sirui')
            or '..' in phase_root.parts or phase_root.name!='phases'):
        raise ValueError('增量阶段目录必须在本账户正式结果范围内')
    if (not days or len(days) > 601 or days != sorted(set(days))
            or days[0] <= value['parent_last_date']
            or set(value['phase_catalog']['days']) != set(days)):
        raise ValueError('沪市增量日期与阶段目录覆盖不一致')
    for day in days:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError('增量日期不是规范ISO日期')
        entry = value['phase_catalog']['days'][day]
        codes = entry['requested_codes']
        if (entry['date'] != day or not codes or codes != sorted(set(codes))
                or PurePosixPath(entry['path'])!=phase_root/day/'phases.parquet'
                or any(not re.fullmatch(r'(?:60[0135]|688)\d{3}', code) for code in codes)):
            raise ValueError('增量股票池或阶段日期不一致')
    if value['stock_days'] != sum(len(value['phase_catalog']['days'][d]['requested_codes']) for d in days):
        raise ValueError('增量股票日分母不一致')
    return value
