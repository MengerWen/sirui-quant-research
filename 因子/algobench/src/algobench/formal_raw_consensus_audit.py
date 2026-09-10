"""Direction-aware sufficient telemetry for the frozen observable raw maximum."""

import hashlib
import numpy as np


def value_summary(values):
    values = np.asarray(values, dtype=float)
    values = np.sort(values[np.isfinite(values)])
    probabilities = (0., .25, .5, .75, .9, .99, 1.)
    return dict(count=len(values), total=float(values.sum()),
        quantiles=dict(zip(map(str, probabilities), np.quantile(values, probabilities).tolist())) if len(values) else {})


def maximum_audit(order_ids, members, columns, observables, base_mask, side_masks):
    """Retain every tied member set as a lossless counted category per side."""
    count = len(order_ids)
    if not 0 < len(members) <= 63 or len(set(members)) != len(members):
        raise ValueError("maximum audit requires 1 to 63 unique canonical members")
    maximum = np.full(count, -np.inf)
    second = np.full(count, -np.inf)
    ties = np.zeros(count, dtype=np.uint64)
    observed_count = np.zeros(count, dtype=np.int16)
    for position, name in enumerate(members):
        raw = np.asarray(columns[name], dtype=float)
        valid = np.asarray(observables[name], dtype=bool) & np.isfinite(raw)
        if raw.shape != (count,) or valid.shape != (count,):
            raise ValueError("member evidence differs from the order axis")
        value = np.where(valid, raw, -np.inf)
        greater = valid & (value > maximum)
        equal = valid & (value == maximum)
        second = np.where(greater, maximum, np.maximum(second, value))
        bit = np.uint64(1 << position)
        ties = np.where(greater, bit, np.where(equal, ties | bit, ties))
        maximum = np.maximum(maximum, value)
        observed_count += valid
    gap = np.full(count, np.nan)
    usable = observed_count >= 2
    gap[usable] = maximum[usable] - second[usable]
    rows = {}
    for side, side_mask in side_masks.items():
        selected = np.asarray(base_mask, dtype=bool) & np.asarray(side_mask, dtype=bool)
        observable = selected & (observed_count > 0)
        patterns, counts = np.unique(ties[observable], return_counts=True)
        tie_sets = []
        canonical = dict.fromkeys(members, 0)
        for pattern, number in zip(patterns.tolist(), counts.tolist()):
            tied = [name for position, name in enumerate(members) if pattern & (1 << position)]
            canonical[tied[0]] += number
            tie_sets.append(dict(members=tied, count=number))
        order = np.argsort(np.asarray(order_ids)[selected], kind="stable")
        # The trace identity binds order attribution without retaining raw L2 rows.
        digest = hashlib.sha256()
        for array in (np.asarray(order_ids)[selected][order].astype("<i8"),
                      ties[selected][order].astype("<u8"),
                      maximum[selected][order].astype("<f8"),
                      second[selected][order].astype("<f8")):
            digest.update(array.tobytes())
        rows[side] = dict(order_count=int(selected.sum()), observable_count=int(observable.sum()),
            positive_count=int((observable & (maximum > 0)).sum()),
            canonical_winner_counts=canonical, tied_member_sets=tie_sets,
            observed_member_count_histogram=np.bincount(observed_count[selected], minlength=len(members)+1).tolist(),
            maximum=value_summary(maximum[observable]), runner_up=value_summary(second[observable]),
            winner_gap=value_summary(gap[observable]), order_winner_sha256=digest.hexdigest())
    return dict(canonical_members=list(members), by_side=rows)
