"""按字段统计生产遥测的实际存储来源。"""
import gzip
import json
from pathlib import Path
import zlib

BASE = Path('/home/wenjie/.cache/sirui-f40/history-recovery-20260913')
ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02')


def profile(value):
    rows = []
    for key, item in value.items():
        encoded = json.dumps(item, ensure_ascii=False, separators=(',', ':')).encode()
        rows.append(dict(field=key, json_bytes=len(encoded), compressed_bytes=len(zlib.compress(encoded, 1))))
    return sorted(rows, key=lambda r: r['compressed_bytes'], reverse=True)


path = ROOT / 'panel_win0930_0935/shards/date=2024-11-28.telemetry.json.gz'
data = json.loads(gzip.decompress(path.read_bytes()))
result = dict(source_bytes=path.stat().st_size, fields=profile(data))
print(json.dumps(result), flush=True)
for key in ('stock_proxy_bank_telemetry', 'stock_day_exactness_evidence', 'stock_response_telemetry',
            'pair_candidate_replacement_order_ids', 'pair_candidate_funnel'):
    value = data.get(key)
    print(key, type(value).__name__, len(value) if value is not None else None, flush=True)
    if isinstance(value, list) and value and isinstance(value[0], dict):
        result[key + '_first_record'] = profile(value[0])
        print(json.dumps(result[key + '_first_record']), flush=True)
(BASE / 'telemetry-storage-profile.json').write_text(json.dumps(result, indent=2))
