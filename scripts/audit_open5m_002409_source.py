"""核对002409窗口内源分片身份及R_c判据，仅保存不可逆汇总。"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path
import re
import subprocess

import _bootstrap  # noqa: F401
import pandas as pd

from algobench.audits.server_inputs import Budget, bounded_snapshot_sql
from algobench.formal_calibration_lineage import scientific_code_identity
from algobench.formal_factor_resources import observe_scope_resources
from algobench.szse_replay import ChannelClosureEvidence, ReplayPlan
from diagnose_open5m_replay_rejections import diagnose_source
from run_open5m_kernel_calibration_szse_history import build_calibration_query_plan
from snapshot.query_plan import iter_raw_day_by_code

DAY = '2025-04-02'
CODE = '002409'
TABLES = ('order', 'trade', 'cancel')


def summarize_source_hashes(values, *, expected_hash, expected_rows):
    """逐行只读不可逆来源哈希，与完整窗口输入行数及导入清单比较。"""
    counts = Counter(str(value) for value in values)
    valid = all(re.fullmatch(r'[0-9a-f]{64}', value) for value in counts)
    return dict(hash_counts=dict(counts), row_count=sum(counts.values()),
                expected_rows=int(expected_rows), hashes_valid=valid,
                matches_manifest=valid and counts == {expected_hash: expected_rows})


def source_predicates(source, *, day):
    """用原生序号及价格tick检查实际分支，不指定撤销原因。"""
    plan = ReplayPlan.from_tables(*source, day=day)
    result = []
    for oid, row in plan.classifications.items():
        if row.label != 'R_c':
            continue
        meta = plan.orders[oid]
        submitted = source[0].loc[source[0].order_id.eq(oid)].iloc[0]
        fills = source[1].loc[source[1].seq.gt(meta.seq) & source[1].seq.le(meta.initial_end_seq)]
        cancellation = source[2].loc[source[2].order_id.eq(oid)].sort_values('seq').iloc[0]
        expected_sequence = list(range(int(meta.seq)+1, int(meta.initial_end_seq)+1))
        result.append(dict(
            label=row.label,
            source_type_is_literal_M=submitted.ord_type == 'M',
            source_market_price_is_zero=float(submitted.price) == 0.,
            initial_block_contiguous=bool(meta.initial_block_contiguous),
            initial_messages_are_exact_native_successors=sorted(int(x) for x in fills.seq) == expected_sequence,
            all_initial_fills_reference_target=bool((fills.bid_id.eq(oid) | fills.ask_id.eq(oid)).all()),
            active_order_is_newer_than_both_passives=all(
                int(meta.seq) > int(plan.orders[int(fill.ask_id if int(fill.bid_id) == oid else fill.bid_id)].seq)
                for fill in fills.itertuples(index=False)),
            one_execution_price_tick=len({round(float(x)*10000) for x in fills.price}) == 1,
            summed_fill_quantity_matches=int(fills.qty.sum()) == int(meta.initial_quantity),
            first_cancel_side_matches_order=str(cancellation.side) == str(submitted.side),
            first_cancel_is_exact_next_native_message=int(cancellation.seq) == int(meta.initial_end_seq)+1,
            first_cancel_exchange_time_matches=pd.Timestamp(cancellation.data_time) == pd.Timestamp(meta.initial_end_time),
            first_cancel_quantity_equals_remainder=int(cancellation.qty) == int(meta.qty)-int(meta.initial_quantity),
        ))
    return result


def read_source(telemetry):
    plan = build_calibration_query_plan(DAY, [CODE], include_preopen_context=True)
    columns = dict(plan.columns_by_table)
    columns['cancel'] = tuple(dict.fromkeys((*columns['cancel'], 'side')))
    plan = replace(plan, columns_by_table=columns)
    items = list(iter_raw_day_by_code(plan, arrow_threads=4, telemetry_sink=lambda row: telemetry.append(asdict(row))))
    if len(items) != 1 or items[0].code != CODE:
        raise ValueError('002409窗口输入不完整')
    return items[0].order, items[0].trade, items[0].cancel


def run(args):
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('源核查提交与已登记版本不一致')
    args.output_root.mkdir(parents=True, exist_ok=False)
    budget = Budget(root=args.output_root/'metadata-budget')
    budget.value['XSHG'].update(max_queries=6, max_bytes=384*1024**2)
    manifests = {}
    for table in TABLES:
        columns = ['source_sha256', 'source_path', 'market', 'source_rows', 'target_rows', 'status', 'loaded_at']
        sql = ('SELECT '+','.join(columns)+" FROM l2.ingest_manifest WHERE source_date = '"+DAY+
               "' AND target_table = '"+table+"'")
        frame = bounded_snapshot_sql(sql, columns, budget, stage='002409-ingestion-metadata', day=DAY)
        selected = frame.loc[frame.market.eq('sz')]
        if len(selected) != 1 or not selected.status.eq('loaded').all():
            raise ValueError('同日深市源清单不是唯一已加载版本，须独立核对更正关系')
        manifests[table] = selected.iloc[0].to_dict()

    telemetry = []
    source = read_source(telemetry)
    provenance = {}
    for table, frame in zip(TABLES, source):
        # 此查询仅返回源分片哈希；事件三表仍由正式QueryPlan网关读取。
        sql = ("SELECT source_sha256 FROM l2.`"+table+"` WHERE date = '"+DAY+
               "' AND code >= '"+CODE+"' AND code <= '"+CODE+"' AND data_time < '"+DAY+" 09:35:00'")
        hashes = bounded_snapshot_sql(sql, ['source_sha256'], budget, stage='002409-row-source-metadata', day=DAY)
        provenance[table] = summarize_source_hashes(hashes.source_sha256,
            expected_hash=manifests[table]['source_sha256'], expected_rows=len(frame))
    verified = all(row['matches_manifest'] for row in provenance.values())
    evidence = ChannelClosureEvidence.from_tables(*source, cutoff=DAY+' 09:35:00', start=DAY+' 09:30:00')
    result = dict(date=DAY, code=CODE, business_revision=revision,
        audit_script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        scientific_code_sha256=scientific_code_identity()['content_sha256'],
        source_manifests=manifests, row_provenance=provenance, source_provenance_verified=verified,
        native_predicates=source_predicates(source, day=DAY), diagnosis=diagnose_source(DAY, CODE, source, evidence),
        queries=telemetry, metadata_budget=budget.value, scope_resources=observe_scope_resources(),
        raw_rows_persisted=False, future_messages_read=False, contract_relaxed=False)
    path = args.output_root/'result.json'
    path.write_text(json.dumps(result, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(dict(result=str(path), all_rows_match_manifest=verified,
        classification=result['diagnosis']['classification_labels'], predicates=result['native_predicates'])), flush=True)
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--output-root', type=Path, required=True)
    raise SystemExit(run(parser.parse_args()))
