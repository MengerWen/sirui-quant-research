"""Synthetic input sufficiency probes against the existing factor kernels."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys

for variable in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[variable] = "1"

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

import numpy as np
import pandas as pd
from algobench.depth_match_factors import score_depth_match
from algobench.depth_match_registry import NAMES
from algobench.formal_primitives import event_time_distance


def row(quantity: int, reach_second: int) -> dict:
    return dict(Q=quantity, D1=1000, D2=2000, A=1, R2=reach_second,
                B1=1-reach_second, E=1, excess_cancel=0,
                lag_observable=True, lag_D1=900, lag_p1=100000,
                p1=100000, p2=100100,
                submit_ns=pd.Timestamp("2026-06-30 09:31:00").value,
                side=1, channel_no=5, state_reason="observed")


def main() -> None:
    cases = []
    for quantity in (1000, 995):
        outputs = [score_depth_match(pd.DataFrame([row(quantity, reach)]))[0][0]
                   for reach in (0, 1)]
        stable = np.isclose(outputs[0], outputs[1], rtol=0, atol=0, equal_nan=True)
        changed = [name for name, same in zip(NAMES, stable) if not same]
        expected = ["dm03_price_room", "dm04_price_cap"] if quantity == 1000 else []
        assert changed == expected
        cases.append(dict(quantity=quantity, fixed_opponent_depth=1000,
                          uncertain_attribute="R2; B1=1-R2",
                          invariant_order_score_count=int(stable.sum()),
                          changed_order_scores=changed,
                          scores_by_reach={str(reach): dict(zip(NAMES, values.tolist()))
                                           for reach, values in enumerate(outputs)}))
    source_files = [
        "因子/algobench/src/algobench/depth_match_factors.py",
        "因子/algobench/src/algobench/depth_match_registry.py",
        "因子/algobench/src/algobench/formal_primitives.py",
    ]
    result = dict(
        data_kind="synthetic_kernel_inputs",
        scope="Only R2 varies; quantity, marketability, time, book, execution and population are assumed known. No market-data or full-bank acceptance.",
        cases=cases,
        source_event_distance=dict(original=event_time_distance(100, 103),
                                   after_one_inserted_message=event_time_distance(100, 104)),
        source_sha256={name: hashlib.sha256((ROOT/name).read_bytes()).hexdigest()
                       for name in source_files},
    )
    target = Path(__file__).with_name("factor_sufficiency.json")
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(dict(cases=len(cases), invariant_score_counts=[c["invariant_order_score_count"] for c in cases], output=str(target))))


if __name__ == "__main__":
    main()
