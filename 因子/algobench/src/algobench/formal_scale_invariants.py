"""Order inequalities and their coverage-aware common-denominator bounds."""

import numpy as np


def fast_cancel_scale_invariant(raw_scores, observed, context):
    lower = np.asarray(raw_scores["f04_fastcancel_1s_c"], dtype=float)
    upper = np.asarray(raw_scores["f04_fastcancel_3s_c"], dtype=float)
    low_seen = np.asarray(observed["f04_fastcancel_1s_c"], dtype=bool)
    high_seen = np.asarray(observed["f04_fastcancel_3s_c"], dtype=bool)
    if (any(values.shape != context.count_base_mask.shape for values in (lower, upper, low_seen, high_seen))
        or np.any(low_seen & ~np.isfinite(lower)) or np.any(high_seen & ~np.isfinite(upper))):
        raise ValueError("fast cancellation score or coverage differs from the order axis")
    finite = np.isfinite(lower) & np.isfinite(upper)
    if np.any(lower[finite] > upper[finite] + 1e-12):
        raise ValueError("3s cancellation kernel is below 1s on the same order")
    rows = {}
    for side, mask in (("buy", context.buy_side_mask), ("sell", context.sell_side_mask)):
        selected = context.count_base_mask & mask
        denominator = context.window_count
        def mean(values):
            return float(np.sum(values[selected]) / denominator) if denominator else float("nan")
        rows[side] = dict(
            public_orders=int(selected.sum()), jointly_observed_orders=int((selected & low_seen & high_seen).sum()),
            lower_only_observed_orders=int((selected & low_seen & ~high_seen).sum()),
            upper_only_observed_orders=int((selected & ~low_seen & high_seen).sum()),
            lower_mean=mean(np.where(low_seen, lower, 0.)), upper_mean=mean(np.where(high_seen, upper, 0.)),
            lower_only_contribution=mean(np.where(low_seen & ~high_seen, lower, 0.)))
    return dict(raw_order_inequality_passed=True, compared_finite_orders=int(finite.sum()), by_side=rows)
