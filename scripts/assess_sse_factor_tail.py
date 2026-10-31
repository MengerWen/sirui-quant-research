"""从已签收定参材料筛查沪市全期候选与 F40 长尾，不连接数据库。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
from pathlib import Path
import time

import _bootstrap
from algobench.artifact_io import publish_file
from algobench.audits.server_inputs import cfg
from algobench.durable_control import durable_json
from algobench.formal_large_artifact_retention import record
from algobench.formal_reference import load_formal_universe
from run_sse_public340_calibration import check_signed
import run_sse_public340_factor_production as production

SAMPLES = ('2024-02-22', '2024-10-29', '2026-06-10')


def graph_metrics(row):
    sides = row.get('positive_candidate_degree_by_side', [])
    edges = [int(side['episode']['edge_count']) for side in sides]
    for side in sides:
        if side['episode']['edge_count'] != side['replacement_order']['edge_count']:
            raise ValueError('F40 两端图边数不一致')
    return dict(f40_maximum_side_edges=max(edges, default=0),
        f40_retained_candidates=int(row.get('retained_candidates', 0)),
        calibration_f40_peak_rss_bytes=int(row.get('worker_process_peak_rss_bytes', 0)),
        calibration_f40_seconds=row.get('worker_wall_seconds'))


def retained_audits(objects, path, expected):
    """摘要经原生 S3 完整回读，并绑定原逐股审计的日收据哈希。"""
    proof = record(path)
    if proof is None or proof['status'] != 'summarized' or proof['original_sha256'] != expected:
        raise ValueError('F40 摘要缺少与日收据一致的原始身份')
    ref = proof['replacement']
    identity = ref['identity']
    if objects.head(identity['key']) != identity or identity['bytes'] > 8*1024**2:
        raise ValueError('F40 摘要来源或大小改变')
    with objects.request('GET', '/wenjie/'+identity['key'], headers={'If-Match':identity['etag']}) as stream:
        raw = stream.read(8*1024**2+1)
    if (len(raw) != identity['bytes'] or hashlib.sha256(raw).hexdigest() != ref['sha256']
            or objects.head(identity['key']) != identity):
        raise ValueError('F40 摘要持久回读不一致')
    value = json.loads(gzip.decompress(raw))
    if value['original_sha256'] != expected:
        raise ValueError('F40 摘要正文没有绑定原始审计')
    return value['rows'], dict(path=str(path), original_sha256=expected,
        replacement_key=identity['key'], replacement_sha256=ref['sha256'], bytes=len(raw))


def candidate_rows(receipt, codes):
    check_signed(receipt)
    by_code = {row['code']:row for row in receipt['kernel_summaries']}
    if (len(by_code) != len(receipt['kernel_summaries']) or not set(by_code) <= set(codes)
            or receipt['expected_stock_days'] != len(codes)
            or receipt['passed_stock_days'] != len(by_code)
            or receipt['status_counts']['error']):
        raise ValueError('定参候选摘要覆盖不一致')
    return {code:int(row['candidate_edge_count']) for code,row in by_code.items()}


def is_tail(row, threshold):
    # RSS 是长寿命 worker 的累计高水位；单股准入使用该股两侧实际边数。
    return ((row['candidate_edges'] or 0)>threshold
        or row.get('f40_maximum_side_edges',0)>=100_000_000)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--expected-revision', required=True)
    p.add_argument('--control', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--summarize-inventory',action='store_true')
    args = p.parse_args()
    production.revision(args.expected_revision)
    started = time.monotonic()
    deadline = started+3600
    args.control.mkdir(parents=True, exist_ok=True)
    pub, objects = production.publication(), production.client('wenjie')
    if args.summarize_inventory:
        result=pub.read_json(args.output/'tail-inventory.json')
        result['tails']=[row for row in result['tails'] if is_tail(row,result['threshold'])]
        result['classification_revision']=args.expected_revision
        result['individual_memory_basis']='40 bytes per maximum-side edge plus runtime reserve; worker RSS is a cumulative high-water mark'
        durable_json(args.control/'tail-inventory.json',result)
        publish_file(args.control/'tail-inventory.json',args.output/'tail-inventory.json',object_publication=pub,prepare_parent=False)
        print(json.dumps(dict(event='tail_inventory_summarized',tails=len(result['tails']))),flush=True)
        return
    catalog, catalog_sha = pub.read_json(production.PHASE_ROOT/'catalog.json', with_sha256=True)
    if catalog_sha != production.CATALOG_SHA or len(catalog['days']) != 601:
        raise ValueError('筛查日历与已签收股票池不一致')
    days = sorted(catalog['days'])
    universe = load_formal_universe(cfg(), days, exchanges=('XSHG',))
    if len(universe) != 1370521:
        raise ValueError('上市天数参考的全期股票日数改变')
    ages = {(str(row.date),str(row.code)):int(row.listing_age_days)
        for row in universe.itertuples(index=False)}
    del universe
    def kernel(day):
        path = production.RUNTIME_ROOT/'kernel'/day/'receipt.json.gz'
        value, digest = pub.read_json(path, with_sha256=True)
        return value, digest
    sample_maxima = {}
    for day in SAMPLES:
        value, _ = kernel(day)
        counts = candidate_rows(value, catalog['days'][day]['requested_codes'])
        code = max(counts, key=counts.get)
        sample_maxima[day] = dict(code=code, candidate_edges=counts[code])
    threshold = max(row['candidate_edges'] for row in sample_maxima.values())
    def inspect(day):
        if time.monotonic() >= deadline:
            raise TimeoutError('全期收据读取达到一小时时限')
        receipt, digest = kernel(day)
        codes = catalog['days'][day]['requested_codes']
        counts = candidate_rows(receipt, codes)
        root = production.RUNTIME_ROOT/'f40/f40_stages/match_1'/('date='+day)
        matching, matching_sha = pub.read_json(root/'receipt.json', with_sha256=True)
        audits, source = retained_audits(objects, root/'stock_audit.jsonl', matching['audit_sha256'])
        metrics = {row['code']:graph_metrics(row) for row in audits}
        if len(metrics) != len(audits) or len(metrics) != matching['completed_stocks'] or not set(metrics) <= set(codes):
            raise ValueError('F40 逐股摘要覆盖不一致')
        rows = [dict(date=day, code=code, candidate_edges=counts.get(code),
            listing_age_days=ages[(day,code)], **metrics.get(code, {})) for code in codes]
        source.update(date=day, kernel_receipt_sha256=digest, f40_receipt_sha256=matching_sha)
        return rows, source
    tails, sources, count = [], [], 0
    inventory = args.control/'stock-days.jsonl.gz'
    with gzip.open(inventory, 'wt', encoding='utf-8', compresslevel=6) as target:
        # map 保持日期顺序；四路有界解码，不常驻全期逐股明细。
        with ThreadPoolExecutor(max_workers=4) as pool:
            for rows, source in pool.map(inspect, days, buffersize=4):
                sources.append(source)
                for row in rows:
                    target.write(json.dumps(row, separators=(',',':'))+'\n')
                    count += 1
                    if is_tail(row,threshold):
                        tails.append(row)
                if len(sources)%50 == 0:
                    print(json.dumps(dict(event='tail_receipts_read', days=len(sources), stock_days=count)), flush=True)
    extreme = next(row for row in tails if row['date']=='2025-07-16' and row['code']=='600930')
    if extreme['candidate_edges'] != 246161884 or count != 1370521:
        raise ValueError('600930 候选自检或全期覆盖不一致')
    publication = dict(path=str(args.output/inventory.name), bytes=inventory.stat().st_size,
        sha256=publish_file(inventory,args.output/inventory.name,object_publication=pub,prepare_parent=False))
    result = dict(schema_version='sse-factor-tail-inventory-v1', revision=args.expected_revision,
        dates=days, stock_days=count, sample_maxima=sample_maxima, threshold=threshold,
        candidate_field='kernel_summaries.candidate_edge_count',
        original_stocks_state='summarized; signed day kernel summaries preserve candidate counts',
        f40_source='native S3 readback of signed retirement summaries bound to original daily audits',
        tails=sorted(tails,key=lambda row:(-row['candidate_edges'] if row['candidate_edges'] else 0,row['date'],row['code'])),
        sources=sources, inventory=publication, seconds=time.monotonic()-started, sql_queries=0)
    durable_json(args.control/'tail-inventory.json', result)
    publish_file(args.control/'tail-inventory.json',args.output/'tail-inventory.json',object_publication=pub,prepare_parent=False)
    print(json.dumps(dict(event='tail_inventory_complete',days=601,stock_days=count,
        threshold=threshold,tails=len(tails),seconds=result['seconds'])),flush=True)


if __name__ == '__main__':
    main()
