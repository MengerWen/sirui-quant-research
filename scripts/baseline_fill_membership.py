"""Reconstruct the 11-09 dashboard's frozen monthly constituent pools."""
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import gzip
import hashlib
import json
from pathlib import Path

import pandas as pd

from algobench.artifact_io import ObjectPublication
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_data import index_members


MEMBERSHIP_SHA = '7d8e2c2567fd187d7bc01e59d756bfc5d9a5fb59108485b47eb1fe6304ac96cc'
COMPONENTS_SHA = 'a1d39b5c89a7bb7194767f7aa3926e8dec2c349777b30fcafe66a532c228e41d'


def load_membership(inputs, path, days):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != MEMBERSHIP_SHA:
        raise ContractError('Dashboard membership input differs')
    extra = json.loads(gzip.decompress(raw))
    if len(extra['catalog']) != 18 or len(extra['members']) != 14:
        raise ContractError('Dashboard membership coverage differs')
    market, exchange, folder = (('szse', 'XSHE', 'imported/wenjie') if inputs.account == 'wangly'
                                else ('sse', 'XSHG', 'published'))
    root = (Path.home() / 'hdd-store/outputs/sirui' / folder /
            'rqdata-index-components/rq-components-202312-202610-r01')
    manifest_path = root / 'manifest.json'
    manifest, digest = ObjectPublication.for_path(manifest_path).read_json(manifest_path, with_sha256=True)
    if digest != COMPONENTS_SHA or not manifest['complete']:
        raise ContractError('Signed index component manifest differs')
    components = [dict(row, path=str(root / row['path'])) for row in manifest['files']
                  if row['path'].startswith('index_components/') and row['path'].endswith('.parquet')]
    with ThreadPoolExecutor(max_workers=8) as pool:
        snapshots = pd.concat(pool.map(lambda record: inputs.read(record, columns=['date', 'code', 'index_code']),
                                       components), ignore_index=True)
    if len(components) != 70 or len(snapshots) != 52_500:
        raise ContractError('Signed component population differs')
    specs = {spec['id']: spec for spec in extra['catalog'] if spec['market'] in ('both', market)}
    members = {}
    for day in days:
        cutoff = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
        position = bisect_left(extra['dates'], cutoff) - 1
        if position < 0:
            raise ContractError('Constituent calendar does not cover the evaluation')
        stamp = extra['dates'][position]
        pools = {'csi500': set(index_members(snapshots, day, '000905.XSHG')),
                 'csi1000': set(index_members(snapshots, day, '000852.XSHG'))}
        if len(pools['csi500']) != 500 or len(pools['csi1000']) != 1000:
            raise ContractError(f'Signed CSI constituent count differs: {day}')
        for name, by_day in extra['members'].items():
            if name not in specs:
                continue
            codes = by_day.get(stamp)
            if codes is None:
                if stamp >= specs[name]['launch']:
                    raise ContractError(f'Missing available constituent snapshot: {name}/{stamp}')
                continue
            pools[name] = {code.split('.')[0] for code in codes if code.endswith('.' + exchange)}
        pools['csi1500'] = pools['csi500'] | pools['csi1000']
        pools['csi1800'] = pools['csi1500'] | pools['csi300']
        members[day] = {name: sorted(codes) for name, codes in pools.items()}
    return members
