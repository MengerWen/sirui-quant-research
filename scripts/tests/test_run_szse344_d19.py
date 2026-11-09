from pathlib import Path
from functools import partial
import sys
from threading import Barrier, Event
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from run_szse344_d19 import ReplayMismatch, fixed_cohort, verify_replay
from test_measure_szse344_cohort_queue import PathProbe, jobs, trial
from algobench.ml.cohort_scheduler import run_cohort_queue


def test_fixed_rounds_preserve_seed_and_final_predictions():
    contract = trial.load_contract()
    tasks = jobs(contract, count=1)

    class SeedProbe(PathProbe):
        def __init__(self, *args, seed, **kwargs):
            assert seed == 20260922
            super().__init__(*args, **kwargs)

    tasks[0].update(fixed_rounds=20, seed=20260922)
    result, = run_cohort_queue(contract, tasks, workers=2, path_factory=SeedProbe, runner=fixed_cohort)
    assert result['stop_reason'] == 'fixed_rounds'
    assert set(result['predictions']) == {'f1', 'f2'}
    assert [p['iteration'] for p in result['checkpoint_curve']] == [20]


def test_pipeline_advances_first_fold_while_second_is_preparing():
    contract = trial.load_contract()
    task, = jobs(contract, count=1)
    task.update(fixed_rounds=20, seed=20260918)
    first_advance = Event()
    closed = []

    class FoldProbe(PathProbe):
        def __init__(self, contract, candidate, training, validation, **kwargs):
            self.first = len(training) == 1
            if not self.first:
                assert first_advance.wait(2)
            super().__init__(contract, candidate, training, validation, **kwargs)

        def advance(self, iteration):
            if self.first:
                first_advance.set()
            return super().advance(iteration)

        def close(self):
            closed.append(self.first)

    result, = run_cohort_queue(contract, [task], workers=2, path_factory=FoldProbe,
        runner=partial(fixed_cohort, pipeline_folds=True), admit_job=lambda job: True)
    assert set(result['predictions']) == {'f1', 'f2'}
    assert sorted(closed) == [False, True]


def test_queue_checks_admission_before_any_native_initialization():
    contract = trial.load_contract()
    task, = jobs(contract, count=1)

    def forbidden(*args, **kwargs):
        pytest.fail('a skipped member must never initialize a native model')

    row, = run_cohort_queue(contract, [task], path_factory=forbidden, admit_job=lambda job: False)
    assert row == {'id': task['id'], 'status': 'not_selected'}


def test_initializers_overlap_and_admit_in_queue_order():
    contract = trial.load_contract()
    tasks = jobs(contract, count=2)
    first_folds = Barrier(2, timeout=5)
    admitted = []
    for task in tasks:
        task.update(fixed_rounds=20, seed=20260918)

    class InitProbe(PathProbe):
        def __init__(self, contract, candidate, training, validation, *, dataset_cache, **kwargs):
            if len(training) == 1:
                first_folds.wait()
            with dataset_cache.claim_binning():
                super().__init__(contract, candidate, training, validation, **kwargs)

    def admit(job):
        admitted.append(job['id'])
        return True

    rows = run_cohort_queue(contract, tasks, workers=4, cohort_window=2, initialization_slots=2,
        evaluation_workers=1, bin_slots=2, dataset_cache=SimpleNamespace(transient=True),
        path_factory=InitProbe, admit_job=admit, runner=fixed_cohort)
    assert admitted == [task['id'] for task in tasks]
    assert [row['status'] for row in rows] == ['development_complete']*2


def test_original_seed_replay_compares_signed_floats_and_legacy_fields():
    row = dict(iteration=20, fold_id='f1', subset='all', strategy='L', q=.05,
               total=dict(n=2, sum=-0., sum_sq=1.))
    assert verify_replay([row], [dict(row, s7={'selected': 4})], 20) == 1
    with pytest.raises(ReplayMismatch):
        verify_replay([row], [dict(row, total=dict(row['total'], sum=0.))], 20)
