"""真实完整 BBO 批次的图、匹配与内存对照；独立于全市场业务验收。"""
import argparse
import gc
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import types

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"


def worker(capture, revision):
    import numpy as np
    import psutil
    import algobench
    if revision != "working":
        for leaf in ("formal_bbo_matching", "formal_bbo_interval"):
            name = "algobench." + leaf
            source = subprocess.check_output(["git", "show", f"{revision}:因子/algobench/src/algobench/{leaf}.py"], cwd=ROOT).decode()
            module = types.ModuleType(name)
            module.__package__ = "algobench"
            module.__file__ = str(ROOT / "因子/algobench/src/algobench" / (leaf + ".py"))
            sys.modules[name] = module
            setattr(algobench, leaf, module)
            exec(compile(source.replace("cache=True", "cache=False"), module.__file__, "exec"), module.__dict__)
    from algobench import formal_bbo_matching as bbo
    from algobench.formal_engine import ScoreParameters
    from algobench.formal_exactness import frame_exactness_identity
    import pandas as pd
    from types import SimpleNamespace
    batches = []
    for path in sorted(capture.glob("batch-*.json"), key=lambda path: int(path.stem.split("-")[-1])):
        metadata = json.loads(path.read_text())
        source = path.with_suffix(".npz")
        with source.open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == metadata["sha256"]
        with np.load(source, allow_pickle=False) as archive:
            arrays = dict(archive)
        batches.append((metadata, arrays))
    assert batches, "complete BBO captures are required"
    metadata, arrays = batches[0]
    batches = [(record, values) for record, values in batches if record["parameters"] == metadata["parameters"]]

    def execute(graph_digest=False):
        started = time.perf_counter()
        inputs = object.__new__(bbo.BboResponseInputs)
        for name in ("ts", "seq", "bid", "ask", "bid_changed", "delta", "strength"):
            setattr(inputs, name, arrays["input__" + name])
        inputs.orders = pd.DataFrame(dict(order_id=arrays["order_ids"], submit_ts=arrays["order_submit_ts"].view("datetime64[ns]"))).set_index("order_id", drop=False)
        inputs.event_count = metadata["event_count"]
        inputs.seq_monotonic = metadata["seq_monotonic"]
        inputs.changed_axes = {flag: np.flatnonzero(inputs.bid_changed == flag) for flag in (False, True)}
        inputs.clear_batch()
        collector = bbo.BboResponseCollector(SimpleNamespace(), ScoreParameters(**metadata["parameters"]), inputs=inputs)
        initialized = time.perf_counter()
        for _, batch in batches:
            for name in ("ts", "seq", "bid", "ask", "bid_changed", "delta", "strength"):
                np.testing.assert_array_equal(getattr(inputs, name), batch["input__" + name])
            prepared = {name.removeprefix("prepared__"): value for name, value in batch.items() if name.startswith("prepared__")}
            collector._consume_grouped(prepared)
            inputs.clear_batch()
        storage = collector._accumulator
        consumed = time.perf_counter()
        retained = storage.retained_bytes()
        digest = None
        if graph_digest:
            graph = storage.frame(inputs.ts, inputs.seq)
            digest = frame_exactness_identity(graph)
            del graph
        matching_started = time.perf_counter()
        result = collector.finish()
        matched = time.perf_counter()
        observation = dict(graph=digest, matching=frame_exactness_identity(result.matches),
            best_sha256=hashlib.sha256(collector.best.view(np.uint64).tobytes()).hexdigest(),
            counts={name: result.telemetry[name] for name in ("positive_response_candidates", "penalty_rejected_candidates", "matching_graph_edges", "matched_edges")})
        return retained, observation, dict(initialize=initialized-started, consume=consumed-initialized, match=matched-matching_started)

    _, exact, _ = execute(graph_digest=True)
    gc.collect()
    if sys.platform == "linux":
        import ctypes
        ctypes.CDLL(None).malloc_trim(0)
    process = psutil.Process()
    start_rss = process.memory_info().rss
    peak = [start_rss]
    stopped = threading.Event()
    def sample():
        while not stopped.wait(.005):
            peak[0] = max(peak[0], process.memory_info().rss)
    observer = threading.Thread(target=sample, daemon=True)
    observer.start()
    started = time.perf_counter()
    try:
        retained, observation, phases = execute()
    finally:
        seconds = time.perf_counter() - started
        peak[0] = max(peak[0], process.memory_info().rss)
        stopped.set()
        observer.join()
    observation["graph"] = exact["graph"]
    assert observation == exact
    return dict(revision=revision, seconds=seconds, peak_rss_bytes=peak[0], start_rss_bytes=start_rss,
        incremental_peak_bytes=peak[0]-start_rss, retained_graph_bytes=retained, exact_observation=exact,
        phase_seconds=phases,
        capture_sha256=[metadata["sha256"] for metadata, _ in batches], python=sys.version)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--worker")
    parser.add_argument("--baseline", default="b00b10e5e82d8a243c9cde848fbb1de4a5dbefef")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(worker(args.capture, args.worker)))
        return
    if args.output is None:
        parser.error("--output is required")
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    rows = []
    for revision in (args.baseline, "working", "working", args.baseline, args.baseline, "working"):
        result = subprocess.run([sys.executable, __file__, "--capture", str(args.capture), "--worker", revision],
            capture_output=True, text=True, creationflags=flags, check=True, timeout=180)
        row = json.loads(result.stdout.strip().splitlines()[-1])
        rows.append(row)
        args.output.write_text(json.dumps(rows, indent=2)+"\n")
        print(json.dumps(row), flush=True)
    assert all(row["exact_observation"] == rows[0]["exact_observation"] for row in rows)


if __name__ == "__main__":
    main()
