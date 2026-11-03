"""U7：在原冻结子集上测量调度阶段，只写成本与栈证据。"""
from __future__ import annotations

import argparse
from collections import defaultdict
import faulthandler
import json
import os
from pathlib import Path
import subprocess
import threading
import time

import _bootstrap
import measure_szse344_cohort_queue as trial
from algobench.ml import szse344_runtime as runtime
from algobench.ml.szse344_contract import immutable_json

ROOT = Path('/home/wangly/.local/state/sirui/szse344-u7-20261103-01a1a062')
HOT = Path('/tmp/wangly-szse344-u7-20261103-01a1a062')
FROZEN = Path('/home/wangly/.local/state/sirui/szse344-b5b-20261103-01a19f6f/subset.json')


class PhaseTrace:
    def __init__(self, root):
        self.stream = (root/'phases.jsonl').open('x')
        self.lock = threading.Lock()
        self.totals = defaultdict(lambda: dict(calls=0, wall=0., cpu=0.))

    def event(self, phase, state, **fields):
        row = dict(t=time.monotonic(), tid=threading.get_ident(), phase=phase, state=state, **fields)
        with self.lock:
            self.stream.write(json.dumps(row)+'\n')
            self.stream.flush()

    def wrap(self, name, function):
        def measured(*args, **kwargs):
            self.event(name, 'start')
            wall, cpu = time.monotonic(), time.thread_time()
            try:
                return function(*args, **kwargs)
            finally:
                elapsed, used = time.monotonic()-wall, time.thread_time()-cpu
                self.event(name, 'end', wall=elapsed, cpu=used)
                with self.lock:
                    row = self.totals[name]
                    row['calls'] += 1
                    row['wall'] += elapsed
                    row['cpu'] += used
        return measured


def configure(stage, seconds):
    trial.CONTROL = ROOT/stage
    trial.HOT = HOT
    trial.OUTPUT = trial.design.inputs.PARENT/('u7-'+stage+'-20261103')
    trial.LIMIT = seconds
    frozen = json.loads(FROZEN.read_text())
    trial.subset = lambda contract: frozen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('prepare', 'measure', 'publish'))
    parser.add_argument('--stage', choices=('baseline', 'baseline-warm', 'baseline-warm-r02', 'retest'), required=True)
    parser.add_argument('--seconds', type=int, required=True)
    parser.add_argument('--revision', required=True)
    args = parser.parse_args()
    if os.name!='posix' or os.getuid()!=1007:
        raise ValueError('U7只在wangly运行')
    trial.pa.set_cpu_count(1);trial.pa.set_io_thread_count(1)
    actual = subprocess.check_output(['git','rev-parse','HEAD'],cwd=trial.design.inputs.REPO,text=True).strip()
    if actual != args.revision:
        raise ValueError('U7执行SHA必须等于服务器实际完整SHA')
    if args.stage.startswith('baseline') and args.seconds != 600 or args.stage == 'retest' and args.seconds != 7200:
        raise ValueError('U7采样600秒，正式复测7200秒')
    configure(args.stage, args.seconds)
    if args.phase == 'prepare':
        ROOT.mkdir(exist_ok=True)
        trial.prepare(args.revision, reuse_hot=args.stage != 'baseline')
        return
    if args.phase == 'publish':
        trial.publish()
        return
    trace = PhaseTrace(trial.CONTROL)
    originals = {}
    for name in ('evaluate_checkpoint', 'checkpoint_summary', 'check_memory'):
        originals[name] = getattr(runtime, name)
        setattr(runtime, name, trace.wrap(name, originals[name]))
    native = runtime.NativePath

    class TracedPath(native):
        def __init__(self, *values, **options):
            trace.wrap('initialize', super().__init__)(*values, **options)

        def advance(self, iteration):
            return trace.wrap('advance', super().advance)(iteration)

        def close(self):
            return trace.wrap('close', super().close)()

    original_queue = trial.run_cohort_queue
    trial.run_cohort_queue = lambda *a, **k: original_queue(*a, path_factory=TracedPath, **k)
    with (trial.CONTROL/'stacks.txt').open('x') as stacks:
        faulthandler.dump_traceback_later(10, repeat=True, file=stacks)
        try:
            def queue_event(kind, **fields):
                trace.event('queue', kind, **fields)
            trial.measure(args.revision, evaluation_workers=8 if args.stage == 'retest' else 0,
                queue_event=queue_event)
        finally:
            faulthandler.cancel_dump_traceback_later()
            trace.stream.close()
            immutable_json(trial.CONTROL/'phase-totals.json', dict(trace.totals))
            for name, value in originals.items():
                setattr(runtime, name, value)


if __name__ == '__main__':
    main()
