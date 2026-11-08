"""读取三日已保存的窗口汇总，补齐 L2 价格对照；不查询快照。"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess

import sse340_sources as sources
from audit_sse340_reference import CONTROL, OUTPUT
from run_sse340_labels import DAYS, LABELS
from measure_szse344_quotes import distribution
from algobench.artifact_io import ObjectPublication
from algobench.ml.szse344_contract import immutable_json
from cleanup_s3_retired_trials import client


def price_comparison(windows):
    return [dict(window=name,
        relative_mid_minus_minute_vwap_bp=distribution((frame.mid_mean / frame.minute_vwap - 1) * 1e4))
        for name, frame in windows.groupby('window', sort=True)]


def main():
    rows = []
    for day in DAYS:
        path = LABELS / 'receipts' / (day + '.json')
        receipt, digest = ObjectPublication.for_path(path).read_json(path, with_sha256=True)
        windows = sources.read_frame(receipt['artifacts']['windows'])
        rows.append(dict(date=day, receipt_sha256=digest,
            price_comparison=price_comparison(windows), label_audit=receipt['label_audit'],
            quote_impacts=receipt['quote_impacts'], capacity=receipt['capacity'],
            return_comparison=receipt['comparison'], quote_audit=receipt['quote_audit']))
    value = dict(schema='sse340-l2-summary-v1', days=rows, database_queries=0,
        revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        utc=datetime.now(timezone.utc).isoformat())
    local = CONTROL / 'l2-summary.json'; immutable_json(local, value)
    target = OUTPUT / local.name; publication = ObjectPublication.for_path(target)
    digest = hashlib.sha256(local.read_bytes()).hexdigest()
    if client('wenjie').absent(target.relative_to(sources.MOUNT).as_posix()):
        publication.upload(local, target)
    if publication.readback_sha256(target) != digest:
        raise ValueError('沪市 L2 汇总完整回读不同')
    print(json.dumps(dict(path=str(target), sha256=digest, bytes=local.stat().st_size)), flush=True)


if __name__ == '__main__':
    main()
