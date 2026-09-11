"""测量完整响应批次及获胜审计；包含预查、归约和完整身份，不计输入构造。"""
import json
import os
from pathlib import Path
import statistics
import sys
import time
for key in ("NUMBA_NUM_THREADS", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[key] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(repo / "因子/algobench/src"), str(repo / "因子/algobench/tests")]
import numpy as np
import pandas as pd
from test_formal_response_capture import capture_case
from algobench.formal_response_engine import ResponseBatchEvaluator, ResponseArrayLocalBestReducer, ScoredPairArrays
from algobench.formal_pair_reducers import _response_winner_exactness_evidence
rows = []
for mode in ("random", "ties", "unavailable"):
    context, plan, signature, columns = capture_case(735, mode, count=300000)
    frame = ScoredPairArrays(columns)
    expected = None
    for adaptive in (False, True):
        times = []
        for repeat in range(4):
            begin = time.perf_counter()
            evaluator = ResponseBatchEvaluator(context=context, plan=plan, execution_mode="optimized",
                enable_adaptive_prelookup=adaptive, adaptive_prelookup_min_edges=262144)
            reducers = {output.output_identity: ResponseArrayLocalBestReducer() for output in plan.outputs}
            for reducer in reducers.values():
                reducer.bind_context(context)
            outputs = evaluator.evaluate(None, {signature: frame})
            result = {}
            for key, reducer in reducers.items():
                reducer.consume_response(frame, outputs[key])
                winner = reducer.finish(stats=None)
                result[key] = winner, _response_winner_exactness_evidence(winner)
            duration = time.perf_counter() - begin
            if expected is None:
                expected = result
            for key in result:
                pd.testing.assert_frame_equal(result[key][0], expected[key][0], check_exact=True)
                assert result[key][1] == expected[key][1]
            if repeat:
                times.append(duration)
        telemetry = evaluator.telemetry()
        rows.append(dict(mode=mode, adaptive=adaptive, input_rows=frame.num_rows,
            seconds=times, median_seconds=statistics.median(times),
            telemetry={key:value for key,value in telemetry.items() if key.startswith("response_adaptive")
                or key in ("response_query_count", "response_time_weighted_batch_edges")},
            all_winner_rows=sum(len(value[0]) for value in result.values())))
output = dict(scope="complete synthetic response evaluation, winner reduction and full identity; warmed; not business acceptance",
    exact=True, rows=rows)
Path(sys.argv[1]).write_text(json.dumps(output, indent=2)+"\n")
print(json.dumps(output))
