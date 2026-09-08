import math
from dataclasses import replace

import numpy as np
import pandas as pd

from algobench.formal_pairing import score_candidate_components, reduce_local_best
from algobench.formal_pair_reducers import PairScoreSignature
from algobench.formal_engine import ScoreParameters
from algobench.formal_scoring_workspace import pair_score_key


def test_residual_gate_precedes_local_best_and_preserves_inclusive_boundary():
    frame = pd.DataFrame({"cancel_order_id": [1,1], "cancel_seq": [1,1], "replacement_order_id": [2,3],
        "replacement_submit_seq": [2,3], "abs_delta_t_seconds": [0.,1.], "abs_delta_event_count": [0.,1.],
        "abs_log_qty_ratio_residual": [math.log(2),math.log1p(.1)]})
    scored = score_candidate_components(frame, theta_wall_seconds=1, theta_events=1, theta_qty=100,
        quantity_component="residual", include_price=False, quantity_gate_fraction=.1)
    assert np.isnan(scored.edge_score.iloc[0])
    assert np.isfinite(scored.edge_score.iloc[1])
    assert reduce_local_best(None, scored).replacement_order_id.tolist() == [3]


def test_cancelled_and_residual_scoring_have_distinct_cache_and_stream_keys():
    base = ScoreParameters(1,1,contract_version=2,registered_logic="soft_repost")
    residual = replace(base, registered_logic="residual_size_repost")
    left, right = [PairScoreSignature.from_parameters(p) for p in (base,residual)]
    assert left.quantity_component == "cancelled" and right.quantity_component == "residual"
    assert left.quantity_gate_fraction == right.quantity_gate_fraction == .1
    assert pair_score_key(base,quantity_component="best_of_cancelled_or_residual",include_price=True) != pair_score_key(residual,quantity_component="best_of_cancelled_or_residual",include_price=True)
