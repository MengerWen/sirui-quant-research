"""将生产日期和股票覆盖绑定到独立输入，不改写冻结定标样本。"""
from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path
import re

from .formal_model328_manifest import content_hash

SCHEMA = 'factor-production-scope-v1'


def checked_dates(values):
    if (not isinstance(values, list) or not values or
            any(not isinstance(day, str) for day in values) or values != sorted(set(values))):
        raise ValueError('生产日期必须非空、唯一且递增')
    if any(date.fromisoformat(day).isoformat() != day for day in values):
        raise ValueError('生产日期必须采用ISO格式')
    return list(values)


def checked_sha(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}', value):
        raise ValueError('生产身份必须使用完整SHA-256')
    return value


def production_scope(dates, coverage, *, exchange, runtime_sha256, calibration_dates, inputs_sha256):
    dates, calibration_dates = checked_dates(dates), checked_dates(calibration_dates)
    if exchange not in ('XSHE', 'XSHG'):
        raise ValueError('生产范围必须指定沪市或深市')
    rows = list(coverage)
    if [row['date'] for row in rows] != dates:
        raise ValueError('生产范围逐日覆盖与日期不一致')
    members = {}
    for row in rows:
        count = row['stock_days']
        if type(count) is not int or count <= 0:
            raise ValueError('生产股票日数必须为正整数')
        members[row['date']] = dict(stock_days=count, stock_keys_sha256=checked_sha(row['stock_keys_sha256']))
    document = dict(schema_version=SCHEMA, exchange=exchange, dates=dates, coverage=members,
        runtime_sha256=checked_sha(runtime_sha256), calibration_dates_sha256=content_hash(calibration_dates),
        inputs_complete_sha256=checked_sha(inputs_sha256), stock_days=sum(r['stock_days'] for r in rows))
    return {**document, 'content_sha256': content_hash(document)}


def validate_scope(document, *, runtime_sha256, calibration_dates, exchange, selected_date=None):
    body = {key: value for key, value in document.items() if key != 'content_sha256'}
    dates = checked_dates(document['dates'])
    expected = production_scope(dates,
        [dict(date=day, **document['coverage'][day]) for day in dates], exchange=exchange,
        runtime_sha256=runtime_sha256, calibration_dates=calibration_dates,
        inputs_sha256=document['inputs_complete_sha256'])
    if (document != expected or document.get('schema_version') != SCHEMA
            or set(document['coverage']) != set(dates) or document['content_sha256'] != content_hash(body)):
        raise ValueError('生产范围的参数、定标来源、交易所或内容身份不一致')
    if selected_date is not None and selected_date not in dates:
        raise ValueError('所选日期不在已验收生产范围内')
    return dates


def load_scope(path, *, expected_sha256, runtime_path, runtime, exchange, selected_date=None):
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != checked_sha(expected_sha256):
        raise ValueError('生产范围文件SHA-256不一致')
    document = json.loads(raw)
    validate_scope(document, runtime_sha256=hashlib.sha256(Path(runtime_path).read_bytes()).hexdigest(),
        calibration_dates=runtime['kernel_calibration']['dates'], exchange=exchange, selected_date=selected_date)
    return document


def validate_scope_universe(document, universe, dates):
    for day in dates:
        codes = sorted(universe.loc[universe.date.astype(str).eq(day), 'code'].astype(str))
        expected = document['coverage'][day]
        if (len(codes) != len(set(codes)) or len(codes) != expected['stock_days']
                or content_hash(codes) != expected['stock_keys_sha256']):
            raise ValueError('生产范围股票集合与参考输入不一致：' + day)
