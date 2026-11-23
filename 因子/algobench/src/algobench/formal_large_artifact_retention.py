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
PRODUCTION = 'outputs/sirui/published/szse-model328-factor-bank/corrected344-v3-production-20261029T160636Z/factor-bank/'
R05 = 'outputs/sirui/published/szse-model328-factor-bank/corrected344-production-20261024T1547Z/factor-bank/'
PRODUCTION_CERTIFICATE = 'outputs/sirui/storage-cleanup/2026-11-03-production-storage/'
ATTEMPT = r'[A-Za-z0-9][A-Za-z0-9._-]*'
N02 = ('outputs/sirui/published/szse-model328-factor-bank/'
       'szse344-cpp-20261120-01a1f4b7/')
N02_RETAINED_RUN = {
    '2024-12-30': 'native-panel-n02-throughput-hot-baseline-20261122-extreme',
    '2026-03-19': 'native-panel-n02-throughput-hot-baseline-20261122-p75-trace',
}
ORIGINAL_BYTE_STATES = frozenset({'compressed', 'relocated'})


def n02_retained_key(key):
    match = re.fullmatch(
        re.escape(N02) + r'(?P<run>native-panel-n02-[a-z0-9-]+)/(?P<payload>.+)', key
    )
    if match is None:
        return None
    run = match['run']
    payload = match['payload']
    for day, retained in N02_RETAINED_RUN.items():
        if payload in {
            f'model328/shards/date={day}.parquet',
            f'native_diagnostics/{day}/old-order-maxima.parquet',
            f'native_diagnostics/{day}/old-f40-matching-digests.json',
        }:
            return f'{N02}{retained}/{payload}'
        for source in ('old256', 'cancel-buy24', 'cancel-sell24', 'depth24'):
            if payload == f'{source}/days/{day}/{run}/factors.parquet':
                return f'{N02}{retained}/{source}/days/{day}/{retained}/factors.parquet'
    return None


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
        retained = n02_retained_key(key)
        if retained is not None and retained != key:
            return 'n02-duplicate'
        patterns = (
            ('production-log', re.escape(PRODUCTION)+r'(?:old256|cancel-buy24|cancel-sell24|depth24)/days/'+DAY+'/'+ATTEMPT+r'/telemetry\.json'),
            ('production-log', re.escape(PRODUCTION)+r'old256/runs/'+DAY+'/'+ATTEMPT+r'/formal_multiwindow/formal_multiwindow_runner_v2/scheduler/scheduler_'+DAY+'_'+DAY+r'(?:\.progress|\.failures)?\.jsonl'),
            ('r05-panel', re.escape(R05)+r'model328/shards/date='+DAY+r'\.parquet'),
            ('r05-panel', re.escape(R05)+r'(?:old256|cancel-buy24|cancel-sell24|depth24)/days/'+DAY+'/'+ATTEMPT+r'/factors\.parquet'),
            ('r05-panel', re.escape(R05)+r'old256/runs/'+DAY+'/'+ATTEMPT+r'/panel_win0930_0935/(?:shards/date='+DAY+r'\.parquet|factor_blocks/date='+DAY+r'/generations/[0-9a-f]{12}/block_\d+\.parquet)'),
            ('audit', re.escape(F40)+r'f40_stages/match_1/date='+DAY+r'/stock_audit\.jsonl'),
            ('supports', re.escape(F40)+r'f40_stages/(?:episode|anchor|cost)/date='+DAY+r'/supports\.npz'),
            ('telemetry', re.escape(BASELINE)+r'old256/runs/(?:2024-03-20|2026-03-19|2026-06-15)/speed-baseline-r02/panel_win0930_0935/shards/date='+DAY+r'\.telemetry\.json\.gz'),
            ('telemetry', re.escape(QUALIFICATION)+r'old256/runs/2026-04-22/qualification-r01/panel_win0930_0935/shards/date=2026-04-22\.telemetry\.json\.gz'),
        )
    for name, pattern in patterns:
        if re.fullmatch(pattern, key):
            from datetime import date
            days = re.findall(r'(?:date=|runs/|days/|/(?:kernel|structural)/|scheduler_|_)('+DAY+r')', key)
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
            or value.get('status') not in ('retired', 'summarized', 'compressed', 'relocated')
            or value.get('content_sha256') != content_hash({k:v for k,v in value.items() if k != 'content_sha256'})
            or not re.fullmatch('[0-9a-f]{64}', value.get('plan_sha256', ''))
            or not re.fullmatch('[0-9a-f]{64}', value.get('original_sha256', ''))
            or type(value.get('original_bytes')) is not int or value['original_bytes'] <= 0):
        raise ValueError('大型材料凭证身份不符')
    status = value['status']
    if kind in ('supports','production-log') and status != 'compressed' or kind in ('stocks','audit','telemetry') and status != 'summarized' or kind in ('facts','episodes','legacy','duplicate','r05-panel') and status != 'retired':
        raise ValueError('该类材料没有获准使用此处置状态')
    if status == 'compressed' and kind not in ('supports','production-log') or status == 'summarized' and kind not in ('stocks', 'audit', 'telemetry'):
        raise ValueError('大型材料状态与类型不符')
    if (kind == 'n02-duplicate') != (status == 'relocated'):
        raise ValueError('N02 重复正文必须转移到同日期和来源的保留键')
    if kind in ('production-log', 'r05-panel', 'n02-duplicate'):
        source = value.get('original_identity', {})
        if (source.get('key') != value['key'] or source.get('bytes') != value['original_bytes']
                or source.get('uid') != str(UIDS[value['account']])
                or not stat.S_ISREG(int(source.get('mode') or '0'))
                or any(not isinstance(source.get(name), str) or not source[name] for name in ('etag','modified'))):
            raise ValueError('正式产物处置缺少原生接受身份')
    if kind == 'r05-panel':
        gate = value.get('z5_gate', {})
        if (gate.get('passed') is not True or gate.get('dates') != 323
                or not re.fullmatch('[0-9a-f]{64}', gate.get('sha256', ''))
                or gate.get('key') != 'outputs/sirui/storage-cleanup/2026-11-03-production-storage/z5/COMPLETE.json'):
            raise ValueError('r05 退役缺少完整 Z5 门凭证')
    if status != 'retired':
        reference = value.get('replacement', {})
        identity = reference.get('identity', {})
        if status == 'relocated':
            expected_key = n02_retained_key(value['key'])
            size_ok = identity.get('bytes') == value['original_bytes']
            sha_ok = reference.get('sha256') == value['original_sha256']
        else:
            expected_key = (value['key'] + '.gz' if status == 'compressed' else
                CERTIFICATE + 'summaries/' + hashlib.sha256(value['key'].encode()).hexdigest() + '.json.gz')
            size_ok = 0 < identity.get('bytes', 0) < value['original_bytes']
            sha_ok = re.fullmatch('[0-9a-f]{64}', reference.get('sha256', ''))
        if (identity.get('key') != expected_key or identity.get('uid') != str(UIDS[value['account']])
                or not stat.S_ISREG(int(identity.get('mode') or '0')) or not size_ok or not sha_ok):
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
    if value is not None and value['status'] not in ORIGINAL_BYTE_STATES:
        from .formal_artifact_retirement import HistoricalArtifactRetiredError
        raise HistoricalArtifactRetiredError(f"历史完整正文已退役：{value['category']} {path}; 原SHA={value['original_sha256']}")


def archived_record(path, *, objects=None):
    """原键缺失时才解析无损来源；仍在的原件必须继续通过正常身份检查。"""
    value = record(path)
    if value is None or value['status'] not in ORIGINAL_BYTE_STATES:
        return None
    if objects is None:
        from cleanup_s3_retired_trials import client
        objects = client(value['account'])
    try:
        identity = objects.head(value['key'])
    except Exception as error:
        if getattr(error, 'status', None) != 404:
            raise
    else:
        if value.get('original_identity') is not None and identity != value['original_identity']:
            raise ValueError('原件仍存在但原生身份改变')
        return None
    reference = value['replacement']
    if objects.head(reference['identity']['key']) != reference['identity']:
        raise ValueError('无损替代来源身份改变')
    return value


def accepted_inventory_identity(path, *, objects):
    """返回有无损凭证的原签收身份；物理占用须另读替代键，不宣称原键存在。"""
    value = archived_record(path, objects=objects)
    if value is None or value['category'] not in ('production-log', 'n02-duplicate'):
        return None
    return dict(value['original_identity'])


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
    """从已验证的压缩件或同内容保留键恢复原字节。"""
    value = validate_record(record_value) if record_value is not None else record(path)
    if value is None or value['status'] not in ORIGINAL_BYTE_STATES:
        raise ValueError('对象没有原字节恢复凭证')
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
        raise ValueError('无损来源身份改变')
    with tempfile.TemporaryDirectory(prefix='sirui-artifact-restore-', dir=os.environ.get('SIRUI_F40_TEMP_ROOT')) as directory:
        encoded, restored = Path(directory)/'encoded.gz', Path(directory)/'original.bin'
        checksum, size = hashlib.sha256(), 0
        with encoded.open('xb') as output, objects.request('GET', '/'+value['account']+'/'+identity['key'], headers={'If-Match':identity['etag']}) as source:
            for block in iter(lambda:source.read(1024**2), b''):
                size += len(block)
                if size > identity['bytes']:
                    raise ValueError('无损来源超过登记大小')
                checksum.update(block)
                output.write(block)
        if size != identity['bytes'] or checksum.hexdigest() != reference['sha256'] or objects.head(identity['key']) != identity:
            raise ValueError('无损来源完整 SHA 不符')
        if value['status'] == 'relocated':
            with encoded.open('rb') as source:
                yield source
            return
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
