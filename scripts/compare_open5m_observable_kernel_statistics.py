"""指定九个股票日的 v5/v6 一次性六核影响记录，不参与准入择优。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
import json
import multiprocessing
from pathlib import Path
import subprocess
import time

import _bootstrap  # noqa: F401
import numpy as np

from algobench.formal_calibration_lineage import scientific_code_identity
from algobench.replay_options import ReplayOptions, validate_replay_plan
from benchmark_open5m_kernel_shards import prepare_context, merge_states
from diagnose_open5m_replay_rejections import diagnose_source
import run_open5m_kernel_calibration_szse_history as kernel
from snapshot.query_plan import iter_raw_day_by_code
from snapshot.replay.szse import ReplayPlan, SZSEReplayBook, ChannelClosureEvidence
from snapshot.snapshot import apply_native_snapshot_event
from snapshot.scheduler import CodeDayInput


TARGETS = [('2024-02-08', code) for code in
    ('000565', '000679', '000908', '002188', '002316', '002494', '002856', '300885')]
TARGETS.append(('2025-04-02', '002409'))
INPUTS = {}
CONFIG = None


def statistics(item, options):
    context = prepare_context(item, CONFIG, replay_options=options)
    state, phases = kernel._run_calibration_candidate_shard(context, 0, 1)
    return merge_states([state], context), phases


def compare(key):
    item = INPUTS[key]
    source = (item.order, item.trade, item.cancel)
    options = ReplayOptions.corrected()
    proof = diagnose_source(item.date, item.code, source, item.channel_closure_evidence,
        replay_options=options)
    ledger = proof['raw_ledger']
    if (any(ledger[name] for name in ('duplicate_order_ids', 'unknown_references', 'negative_remaining_orders'))
            or not proof['with_channel_evidence']['accepted']):
        raise ValueError('observable sample has an input or quantity contract failure')
    block = kernel.build_calibration_event_block(*source, date=item.date, code=item.code,
        include_preopen_context=True)
    plan = ReplayPlan.from_events(block.frame, cancel_classification=options.cancel_classification,
        terminal_closure=options.terminal_closure).with_channel_closures(item.channel_closure_evidence)
    validate_replay_plan(options, plan, events=block.frame)
    book = SZSEReplayBook(plan, validate=True, sample_limit=0)
    for event in block.frame.itertuples(index=False):
        apply_native_snapshot_event(book, event)
    reference = book.finalize(end=item.date+' 09:35:00')
    reference.pop('market_best_seconds', None)
    if book.counts:
        raise ValueError('observable sample differs from native reference book: '+str(dict(book.counts)))
    current, current_phases = statistics(item, options)
    previous_options = ReplayOptions('szse-matching-episodes-v5', True)
    previous_proof = diagnose_source(item.date, item.code, source, item.channel_closure_evidence,
        replay_options=previous_options)
    previous = previous_phases = None
    if previous_proof['with_channel_evidence']['accepted']:
        previous, previous_phases = statistics(item, previous_options)
    differences = {}
    if previous is not None:
        np.testing.assert_equal(set(previous), set(current))
        for name in previous:
            left, right = previous[name], current[name]
            if left == right or (isinstance(left, float) and isinstance(right, float)
                    and np.isnan(left) and np.isnan(right)):
                continue
            differences[name] = dict(v5=left, v6=right)
    return dict(date=item.date, code=item.code, source_identity=proof['source_identity'],
        raw_ledger=ledger, reference_invariants=dict(book.counts), reference_summary=reference,
        observable_orders=plan.diagnostics.get('immediate_residual_orders', 0),
        observable_removed_quantity=plan.diagnostics.get('immediate_residual_removed_quantity', 0),
        v5_status='complete' if previous is not None else 'rejected',
        v5_rejection=previous_proof['with_channel_evidence']['error'],
        v5_labels=previous_proof['classification_labels'], v5_statistics=previous,
        v6_status='complete', v6_statistics=current, differences=differences,
        phase_seconds=dict(v5=previous_phases, v6=current_phases),
        classification_evidence=proof['classification_evidence'])


def run(args):
    global CONFIG
    started = time.monotonic()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('comparison revision differs from admission')
    CONFIG = kernel.load_full_period_calibration_config(args.config)
    args.output_root.mkdir(parents=True, exist_ok=False)
    queries = []
    def measured(row):
        queries.append(asdict(row))
        if sum(q['query_count'] for q in queries) > 27 or sum(q['bytes_read'] for q in queries) > 128*1024**2:
            raise ValueError('comparison query budget exceeded')
    for day, code in TARGETS:
        items = list(iter_raw_day_by_code(kernel.build_calibration_query_plan(day, [code],
            include_preopen_context=True), arrow_threads=4, telemetry_sink=measured))
        if len(items) != 1 or items[0].code != code:
            raise ValueError('comparison input differs from registered target')
        item = items[0]
        closure = ChannelClosureEvidence.from_tables(item.order, item.trade, item.cancel,
            cutoff=day+' 09:35:00', start=day+' 09:30:00')
        INPUTS[(day, code)] = CodeDayInput(day, code, item.order, item.trade, item.cancel, closure)
    with ProcessPoolExecutor(max_workers=9, mp_context=multiprocessing.get_context('fork')) as pool:
        records = list(pool.map(compare, TARGETS))
    result = dict(schema_version='open5m-observable-kernel-impact-v1', revision=revision,
        scientific_code=scientific_code_identity(), raw_rows_persisted=False,
        comparison_is_admission_gate=False, v5_rejections_have_no_signed_statistics=True,
        queries=queries, records=records, wall_seconds=time.monotonic()-started)
    kernel.atomic_write_json(args.output_root/'result.json', result)
    print(json.dumps(dict(stocks=len(records), v5_completed=sum(row['v5_status']=='complete' for row in records),
        v6_completed=len(records), wall_seconds=result['wall_seconds'])), flush=True)
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--output-root', type=Path, required=True)
    raise SystemExit(run(parser.parse_args()))
