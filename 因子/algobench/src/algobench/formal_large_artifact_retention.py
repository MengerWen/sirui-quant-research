"""固定历史对象的摘要、原字节压缩与到期读取合同。"""
from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from .durable_control import durable_bytes, durable_json

SCHEMA = 'large-artifact-retention-v1'
SSE = 'outputs/sirui/sse-public340-calibration-20261029-17e9a303-01a1885a/'
F40 = 'outputs/sirui/f40-full-period-20261024/calibration/'
LEGACY = 'outputs/sirui/sse-original-v2-20261013/'
CERTIFICATE = 'outputs/sirui/storage-cleanup/2026-10-31-large-artifacts/'
UIDS = {'wenjie': 1005, 'wangly': 1007}
DAY = r'\d{4}-\d{2}-\d{2}'
BASELINE = 'outputs/sirui/published/szse-model328-factor-bank/szse-z3-speed-20261027/speed-baseline-r02/'
QUALIFICATION = 'outputs/sirui/published/szse-model328-factor-bank/full-601d-20261012T1345Z/qualification/factor-bank/'


def content_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def category(account, key):
    if account not in UIDS or not isinstance(key, str) or key.startswith('/') or '\\' in key or '\0' in key or any(p in ('', '.', '..') for p in key.split('/')):
        raise ValueError('大型材料对象键越界')
    if account == 'wenjie':
        patterns = (
            ('stocks', re.escape(SSE)+r'(?:kernel|structural)/'+DAY+r'/stocks\.json\.gz'),
            ('audit', re.escape(SSE)+r'f40/f40_stages/(?:episode|anchor|cost|match_1)/date='+DAY+r'/stock_audit\.jsonl'),
            ('supports', re.escape(SSE)+r'f40/f40_stages/cost/date='+DAY+r'/supports\.npz'),
            ('episodes', re.escape(SSE)+r'f40/f40_episode_cache/date='+DAY+r'/[0-9a-f]{64}/episodes\.tar'),
            ('facts', re.escape(SSE)+r'daily_supports/date='+DAY+r'/f40-facts\.tar\.zst'),
            ('legacy', re.escape(LEGACY)+r'(?:orders|v2|raw)/.+\.parquet'),
            ('duplicate', r'outputs/sirui/sse-calibration-speed-20261025/p75-r20/(?:f40-facts\.tar\.zst|supports\.npz)'),
        )
    else:
        patterns = (
            ('audit', re.escape(F40)+r'f40_stages/match_1/date='+DAY+r'/stock_audit\.jsonl'),
            ('supports', re.escape(F40)+r'f40_stages/(?:episode|anchor|cost)/date='+DAY+r'/supports\.npz'),
            ('telemetry', re.escape(BASELINE)+r'old256/runs/(?:2024-03-20|2026-03-19|2026-06-15)/speed-baseline-r02/panel_win0930_0935/shards/date='+DAY+r'\.telemetry\.json\.gz'),
            ('telemetry', re.escape(QUALIFICATION)+r'old256/runs/2026-04-22/qualification-r01/panel_win0930_0935/shards/date=2026-04-22\.telemetry\.json\.gz'),
        )
    for name, pattern in patterns:
        if re.fullmatch(pattern, key):
            from datetime import date
            days = re.findall(r'(?:date=|runs/|/(?:kernel|structural)/)('+DAY+r')', key)
            for day in days:
                date.fromisoformat(day)
            if len(set(days)) > 1:
                raise ValueError('大型材料日期不一致')
            return name
    raise ValueError('对象不在本次批准的大型材料范围')


def split_path(path):
    raw = os.fspath(path).replace('\\', '/')
    for account in UIDS:
        mount = f'/home/{account}/hdd-store/'
        if raw.startswith(mount):
            key = raw[len(mount):]
            return account, key, category(account, key)
    raise ValueError('大型材料路径不在规范挂载内')


def registry():
    return Path(os.environ.get('SIRUI_LARGE_ARTIFACT_REGISTRY', Path.home()/'.local/state/sirui/large-artifact-retention'))


def control_path(path):
    account, key, _ = split_path(path)
    return registry()/(hashlib.sha256((account+'/'+key).encode()).hexdigest()+'.json')


def validate_record(value):
    kind = category(value.get('account'), value.get('key'))
    if (value.get('schema') != SCHEMA or value.get('category') != kind
            or value.get('status') not in ('retired', 'summarized', 'compressed')
            or value.get('content_sha256') != content_hash({k:v for k,v in value.items() if k != 'content_sha256'})
            or not re.fullmatch('[0-9a-f]{64}', value.get('plan_sha256', ''))
            or not re.fullmatch('[0-9a-f]{64}', value.get('original_sha256', ''))
            or type(value.get('original_bytes')) is not int or value['original_bytes'] <= 0):
        raise ValueError('大型材料凭证身份不符')
    status = value['status']
    if kind == 'supports' and status != 'compressed' or kind in ('stocks','audit','telemetry') and status != 'summarized' or kind in ('facts','episodes','legacy','duplicate') and status != 'retired':
        raise ValueError('该类材料没有获准使用此处置状态')
    if status == 'compressed' and kind != 'supports' or status == 'summarized' and kind not in ('stocks', 'audit', 'telemetry'):
        raise ValueError('大型材料状态与类型不符')
    if status != 'retired':
        reference = value.get('replacement', {})
        identity = reference.get('identity', {})
        expected_key = value['key']+'.gz' if status == 'compressed' else CERTIFICATE+'summaries/'+hashlib.sha256(value['key'].encode()).hexdigest()+'.json.gz'
        if (identity.get('key') != expected_key or identity.get('uid') != str(UIDS[value['account']])
                or not stat.S_ISREG(int(identity.get('mode') or '0'))
                or not re.fullmatch('[0-9a-f]{64}', reference.get('sha256', ''))
                or not 0 < identity.get('bytes', 0) < value['original_bytes']):
            raise ValueError('替代来源越界、归属或大小不符')
    return value


def publish_record(value, *, payload=None):
    value = {**value, 'content_sha256': content_hash(value)}
    validate_record(value)
    path = control_path(f"/home/{value['account']}/hdd-store/"+value['key'])
    if path.is_symlink():
        raise ValueError('大型材料凭证不能是链接')
    if payload is not None:
        reference = value['replacement']
        if value['status'] != 'summarized' or len(payload) != reference['identity']['bytes'] or hashlib.sha256(payload).hexdigest() != reference['sha256']:
            raise ValueError('摘要正文与凭证不符')
        target = path.with_suffix('.payload')
        if target.is_symlink() or target.exists() and target.read_bytes() != payload:
            raise ValueError('既有大型材料摘要改变')
        if not target.exists():
            durable_bytes(target, payload)
    if path.exists():
        if json.loads(path.read_bytes()) != value:
            raise ValueError('既有大型材料凭证属于其他计划')
    else:
        durable_json(path, value)
    return value


@lru_cache(maxsize=2048)
def _load(path, modified_ns, size):
    p = Path(path)
    info = p.lstat()
    if (p.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_size > 256*1024
            or hasattr(os, 'getuid') and info.st_uid != os.getuid()):
        raise ValueError('大型材料本地凭证归属或大小不符')
    return validate_record(json.loads(p.read_bytes()))


def record(path):
    try:
        account, key, _ = split_path(path)
        target = control_path(path)
    except ValueError:
        return None
    try:
        info = target.lstat()
    except FileNotFoundError:
        return None
    result = _load(str(target), info.st_mtime_ns, info.st_size)
    if result['account'] != account or result['key'] != key:
        raise ValueError('大型材料凭证路径不符')
    return result


def summary_payload(path):
    value = record(path)
    if value is None or value['status'] != 'summarized':
        return None
    target = control_path(path).with_suffix('.payload')
    reference = value['replacement']
    try:
        info = target.lstat()
    except FileNotFoundError:
        from cleanup_s3_retired_trials import client
        objects = client(value['account'])
        identity = reference['identity']
        if identity['bytes'] > 8*1024**2 or objects.head(identity['key']) != identity:
            raise ValueError('S3摘要来源身份或大小不符')
        with objects.request('GET', '/'+value['account']+'/'+identity['key'], headers={'If-Match':identity['etag']}) as source:
            raw = source.read(8*1024**2+1)
        if len(raw) != identity['bytes'] or hashlib.sha256(raw).hexdigest() != reference['sha256'] or objects.head(identity['key']) != identity:
            raise ValueError('S3摘要完整 SHA 不符')
        return raw
    if (target.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_size > 8*1024**2
            or info.st_size != reference['identity']['bytes']
            or hasattr(os, 'getuid') and info.st_uid != os.getuid()):
        raise ValueError('大型材料摘要正文归属或大小不符')
    raw = target.read_bytes()
    if hashlib.sha256(raw).hexdigest() != reference['sha256']:
        raise ValueError('大型材料摘要完整 SHA 不符')
    return raw


def audit_matches(path, expected):
    value = record(path)
    if value is None:
        return None
    if value['status'] != 'summarized' or value['category'] != 'audit':
        return False
    if value['original_sha256'] != expected:
        return False
    document = json.loads(gzip.decompress(summary_payload(path)))
    if document.get('original_sha256') != expected or document.get('schema') != SCHEMA:
        raise ValueError('审计摘要没有绑定原签收')
    return True


def require_full(path):
    value = record(path)
    if value is not None and value['status'] != 'compressed':
        from .formal_artifact_retirement import HistoricalArtifactRetiredError
        raise HistoricalArtifactRetiredError(f"历史完整正文已退役：{value['category']} {path}; 原SHA={value['original_sha256']}")


def end_legacy_scope(*, plan_sha256, revision):
    value=dict(schema=SCHEMA,status='retired',scope=LEGACY,account='wenjie',plan_sha256=plan_sha256,revision=revision,
        retained_capabilities='已冻结模型、结论、输入身份及验收元数据；旧逐订单还原、估计和输入重演已结束')
    value['content_sha256']=content_hash(value)
    path=registry()/'wenjie-legacy-scope.json'
    if path.is_symlink() or path.exists() and json.loads(path.read_bytes())!=value:
        raise ValueError('旧研究范围到期凭证不符')
    if not path.exists():durable_json(path,value)
    return value


def require_legacy_scope(root):
    raw=os.fspath(root).replace('\\','/').rstrip('/')+'/'
    if not raw.startswith('/home/wenjie/hdd-store/'+LEGACY):return
    path=registry()/'wenjie-legacy-scope.json'
    try:info=path.lstat()
    except FileNotFoundError:return
    if path.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_size>4096 or hasattr(os,'getuid') and info.st_uid!=os.getuid():
        raise ValueError('旧研究到期范围凭证归属不符')
    value=json.loads(path.read_bytes())
    if (value.get('schema')!=SCHEMA or value.get('scope')!=LEGACY or value.get('status')!='retired'
            or value.get('content_sha256')!=content_hash({k:v for k,v in value.items() if k!='content_sha256'})
            or not re.fullmatch('[0-9a-f]{64}',value.get('plan_sha256',''))):
        raise ValueError('旧研究到期范围凭证身份不符')
    from .formal_artifact_retirement import HistoricalArtifactRetiredError
    raise HistoricalArtifactRetiredError('旧 v2 输入重演和逐订单研究已退役；模型、结论与验收元数据继续保留')


@contextmanager
def original_stream(path, *, maximum_bytes=512*1024**2, expected_sha256=None, objects=None, record_value=None):
    """完整验证压缩正文并恢复原始 NPZ 字节，供既有数组读取接口使用。"""
    value = validate_record(record_value) if record_value is not None else record(path)
    if value is None or value['status'] != 'compressed':
        raise ValueError('对象没有原字节压缩凭证')
    account, key, _ = split_path(path)
    if value['account'] != account or value['key'] != key:
        raise ValueError('原字节恢复路径与凭证不符')
    if value['original_bytes'] > maximum_bytes or expected_sha256 not in (None, value['original_sha256']):
        raise ValueError('原字节恢复超过边界或原 SHA 不符')
    if objects is None:
        from cleanup_s3_retired_trials import client
        objects = client(value['account'])
    reference = value['replacement']
    identity = reference['identity']
    if objects.head(identity['key']) != identity:
        raise ValueError('压缩来源身份改变')
    with tempfile.TemporaryDirectory(prefix='sirui-numeric-restore-', dir=os.environ.get('SIRUI_F40_TEMP_ROOT')) as directory:
        encoded, restored = Path(directory)/'encoded.gz', Path(directory)/'supports.npz'
        checksum, size = hashlib.sha256(), 0
        with encoded.open('xb') as output, objects.request('GET', '/'+value['account']+'/'+identity['key'], headers={'If-Match':identity['etag']}) as source:
            for block in iter(lambda:source.read(1024**2), b''):
                size += len(block)
                if size > identity['bytes']:
                    raise ValueError('压缩来源超过登记大小')
                checksum.update(block)
                output.write(block)
        if size != identity['bytes'] or checksum.hexdigest() != reference['sha256'] or objects.head(identity['key']) != identity:
            raise ValueError('压缩来源完整 SHA 不符')
        checksum, size = hashlib.sha256(), 0
        with gzip.open(encoded, 'rb') as source, restored.open('xb') as output:
            for block in iter(lambda:source.read(1024**2), b''):
                size += len(block)
                if size > value['original_bytes']:
                    raise ValueError('原字节恢复超过登记大小')
                checksum.update(block)
                output.write(block)
        if size != value['original_bytes'] or checksum.hexdigest() != value['original_sha256']:
            raise ValueError('恢复后的原字节 SHA 不符')
        with restored.open('rb') as source:
            yield source
