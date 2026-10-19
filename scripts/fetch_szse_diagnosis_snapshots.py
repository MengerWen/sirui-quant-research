"""经既有单日分页网关获取一次诊断快照，暂存到指定的公司服务器 tmpfs。"""
from __future__ import annotations

import argparse
import gzip
import json
import os
from pathlib import Path
import subprocess
import time
from unittest.mock import patch

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import sha, write
import szse_quiet_snapshots as quiet
import pandas as pd

EXTRA = ('total_volume', 'num_trades', 'last_price', 'pre_close_price',
         'source_receive_time', 'capture_received_utc_us', 'raw_fields_json', 'decoded_json')
RUN = Path('/home/wenjie/hdd-store/outputs/sirui/szse-chinext-snapshot-diagnosis-20261017')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--validation', type=Path, required=True)
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('只允许 wenjie 单日诊断')
    directory = args.directory.resolve()
    if directory != Path('/tmp/wenjie-szse-chinext-diagnosis-20261017'):
        parser.error('快照只能暂存到本任务的 tmpfs 路径')
    if (RUN/'snapshot-retirement.json').exists():
        raise ValueError('快照暂存已退役；复核请读 public-evidence，重新取数需要新的明确授权')
    if (RUN/'public-evidence/snapshot-receipt.json').exists():
        raise ValueError('快照已获取；复用已签收材料，不自动重复查询')
    directory.mkdir(mode=0o700, exist_ok=True)
    marker = directory / 'query-started.json'
    if marker.exists():
        raise ValueError('本任务快照读取已经发起；复用文件或核对失败现场，不自动重复查询')
    gate = json.loads(gzip.decompress(args.validation.read_bytes()))
    codes = sorted(row['code'] for row in gate['records'])
    write(marker, dict(day=quiet.DAY, codes=len(codes), validation_sha256=sha(args.validation)))
    started = time.perf_counter()
    with patch.object(quiet, 'COLUMNS', quiet.COLUMNS + EXTRA):
        frames, telemetry = quiet.read_snapshots(codes)
    frame = pd.concat(frames.values(), ignore_index=True)
    target = directory / 'snapshots.parquet'
    frame.to_parquet(target, compression='zstd', index=False)
    restored = pd.read_parquet(target)
    pd.testing.assert_frame_equal(frame, restored, check_exact=True)
    if target.stat().st_size > 2 * (1 << 30):
        raise ValueError('快照超出本任务 2GiB 暂存预算')
    json_fields = {}
    for column in ('raw_fields_json', 'decoded_json'):
        value = next((v for v in frame[column] if isinstance(v, str) and v.startswith('{')), None)
        obj = json.loads(value) if value else {}
        json_fields[column] = list(obj) if isinstance(obj, dict) else []
    write(directory / 'snapshot-receipt.json', dict(
        schema='szse-diagnosis-snapshots-v1', date=quiet.DAY,
        code_revision=subprocess.check_output(['git','rev-parse','HEAD'], text=True).strip(),
        sources=gate['sources'], rows=len(frame), stocks=len(frames),
        columns=list(frame.columns), json_fields=json_fields,
        null_counts=frame.isna().sum().to_dict(), telemetry=telemetry,
        query_count=sum(row['query_count'] for row in telemetry),
        file=str(target), bytes=target.stat().st_size, sha256=sha(target),
        wall_seconds=time.perf_counter()-started))
    print(json.dumps(dict(rows=len(frame), bytes=target.stat().st_size,
                         json_fields=json_fields, seconds=time.perf_counter()-started)), flush=True)


if __name__ == '__main__':
    main()
