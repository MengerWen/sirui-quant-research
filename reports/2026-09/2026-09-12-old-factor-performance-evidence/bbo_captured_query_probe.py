"""在真实完整批次上对照现有 BBO 图归并与索引查询路径。"""
import gc
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import time
from types import SimpleNamespace

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
import numpy as np
import pandas as pd
import algobench.formal_bbo_matching as bbo
from algobench.formal_engine import ScoreParameters
from algobench.formal_exactness import frame_exactness_identity


def inputs_for(arrays, metadata):
    inputs = object.__new__(bbo.BboResponseInputs)
    for name in ("ts", "seq", "bid", "ask", "bid_changed", "delta", "strength"):
        setattr(inputs, name, arrays["input__" + name])
    inputs.orders = pd.DataFrame(dict(order_id=arrays["order_ids"],
        submit_ts=arrays["order_submit_ts"].view("datetime64[ns]"))).set_index("order_id", drop=False)
    inputs.event_count = metadata["event_count"]
    inputs.seq_monotonic = metadata["seq_monotonic"]
    inputs.changed_axes = {flag: np.flatnonzero(inputs.bid_changed == flag) for flag in (False, True)}
    inputs.clear_batch()
    return inputs


capture = Path(sys.argv[1])
output = Path(sys.argv[2])
rows = []
for path in sorted(capture.glob("batch-*.json")):
    metadata = json.loads(path.read_text())
    source = path.with_suffix(".npz")
    with source.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == metadata["sha256"]
    with np.load(source, allow_pickle=False) as archive:
        arrays = dict(archive)
    prepared = {name.removeprefix("prepared__"): value for name,value in arrays.items() if name.startswith("prepared__")}
    expected = None
    modes = (("interval",1000000,16),("hash-events",2**62,16),("hash-index",1000000,16),("hash-index-dense4",65536,4))
    for mode, minimum, density in modes:
        bbo._INDEXED_MIN_CANDIDATES, bbo._INDEXED_MIN_DENSITY = minimum, density
        samples = []
        for repeat in range(4):
            gc.collect()
            started = time.perf_counter()
            inputs = inputs_for(arrays, metadata)
            collector = bbo.BboResponseCollector(SimpleNamespace(), ScoreParameters(**metadata["parameters"]), inputs=inputs)
            if mode != "interval":
                collector._accumulator = bbo.BboEdgeAccumulator()
            initialized = time.perf_counter()
            collector._consume_grouped(prepared)
            consumed = time.perf_counter()
            graph = collector._accumulator.frame(inputs.ts, inputs.seq)
            identity = frame_exactness_identity(graph)
            retained = collector._accumulator.retained_bytes()
            graph_edges = len(graph)
            del graph
            matched = collector.finish()
            observation = dict(graph=identity, matching=frame_exactness_identity(matched.matches),
                best_sha256=hashlib.sha256(collector.best.view(np.uint64).tobytes()).hexdigest(),
                counts={name:matched.telemetry[name] for name in ("positive_response_candidates",
                    "penalty_rejected_candidates", "matching_graph_edges", "matched_edges")})
            if expected is None:
                expected = observation
            assert expected == observation
            traversal = matched.telemetry["traversal_diagnostics"]
            samples.append(dict(initialize_seconds=initialized-started,consume_seconds=consumed-initialized,
                initialize_and_consume_seconds=consumed-started))
            del inputs,collector,matched
        row = dict(capture=metadata["file"],capture_sha256=metadata["sha256"],mode=mode,
            medians={key:statistics.median(sample[key] for sample in samples[1:]) for key in samples[0]},
            samples=samples,graph_edges=graph_edges,retained_bytes=retained,traversal=traversal,exact_observation=expected)
        rows.append(row)
        output.write_text(json.dumps(dict(scope="complete captured BBO batch and exact global matching; warmed diagnostic only",rows=rows),indent=2)+"\n")
        print(json.dumps({key:row[key] for key in ("mode","medians","graph_edges","retained_bytes","traversal")}),flush=True)
bbo._INDEXED_MIN_CANDIDATES, bbo._INDEXED_MIN_DENSITY = 1000000,16
