"""评价进程保留原停止输入，并与模型推进共享 CPU 预算。"""
import os
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_measure_szse344_cohort_queue import jobs, PathProbe
from measure_szse344_cohort_queue import load_contract
from algobench.ml.cohort_scheduler import run_cohort_queue, EvaluationWorkers
from algobench.ml.szse344_evaluation import evaluate_excess_checkpoint as evaluate_checkpoint
from algobench.ml.szse344_quotes import QuoteDayBlock


def test_worker_evaluation_matches_all_original_accumulators():
    contract = load_contract()
    job = jobs(contract, 1)[0]
    blocks = [job['block_for'](job['folds'][0].validation_dates[0])]
    scores = [np.array([0., 0., 1., 2.])]
    candidate = job['unit']['candidates'][0]
    subsets = {'sample': {str(blocks[0].trade_date): ['000001', '000003'], '2099-01-01': ['000002']}}
    expected = evaluate_checkpoint(candidate, scores, blocks, subsets=subsets)
    with EvaluationWorkers(1, 2) as workers:
        actual = workers.evaluate(candidate, scores, blocks, subsets=subsets)
        assert actual == expected
        assert workers.worker_pids and os.getpid() not in workers.worker_pids


def test_worker_evaluation_matches_counterparty_returns_and_midpoint_diagnostics():
    contract = load_contract()
    job = jobs(contract, 1)[0]
    block = job['block_for'](job['folds'][0].validation_dates[0])
    quoted = QuoteDayBlock(block.trade_date, block.features, block.raw_return,
        block.label_valid, block.no_long, block.no_short, block.stock_codes,
        np.array([-.2, -.1, .03, .06]), np.array([.12, .08, .02, -.02]))
    scores = [np.array([0., 0., 1., 2.])]
    candidate = job['unit']['candidates'][0]
    expected = evaluate_checkpoint(candidate, scores, [quoted])
    with EvaluationWorkers(1, 2) as workers:
        assert workers.evaluate(candidate, scores, [quoted]) == expected
        assert workers.worker_pids and os.getpid() not in workers.worker_pids


def test_process_evaluation_keeps_common_stop_and_cost_output_separate():
    contract = load_contract()
    plan = jobs(contract, 4)
    expected = run_cohort_queue(contract, plan, workers=3, cohort_window=4, path_factory=PathProbe)
    actual = run_cohort_queue(contract, plan, workers=3, cohort_window=4,
                              evaluation_workers=2, path_factory=PathProbe)
    for before, after in zip(expected, actual, strict=True):
        for name in ('records', 'checkpoint_curve', 'stopped_iteration', 'stop_reason'):
            assert after[name] == before[name]
    costs = run_cohort_queue(contract, plan, workers=3, cohort_window=4,
                            evaluation_workers=2, path_factory=PathProbe, retain_metrics=False)
    assert all(not {'records', 'checkpoint_curve'} & row.keys() for row in costs)
