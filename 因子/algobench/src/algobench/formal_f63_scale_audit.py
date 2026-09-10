"""Compare frozen F63 marketability scales on the shared public order axis."""

import numpy as np
import pandas as pd

from .formal_exactness import frame_exactness_identity, identities_sha256
from .formal_raw_consensus_audit import value_summary


def build_scale_audit(contexts, mechanisms, aggregation, specification, scale):
    if (contexts.scale_comparison is None
        or not np.array_equal(contexts.order_ids, aggregation.order_id)
        or not np.array_equal(mechanisms.order_ids, aggregation.order_id)):
        raise ValueError("F63 comparison requires the shared order axis")
    selected = aggregation.count_base_mask
    side = np.select([aggregation.buy_side_mask, aggregation.sell_side_mask], [1, -1], default=0).astype(np.int8)
    data = dict(order_id=aggregation.order_id, side_code=side,
        **contexts.scale_comparison, mechanism=mechanisms.union,
        mechanism_observed=mechanisms.observable)
    for version in ("old", "new"):
        data[version + "_contribution"] = np.where(
            data[version + "_coverage"] & mechanisms.observable,
            mechanisms.union * data[version + "_context"], 0.)
    frame = pd.DataFrame({key: np.asarray(value)[selected] for key, value in data.items()})
    frame = frame.sort_values("order_id", kind="stable").reset_index(drop=True)
    comparison = specification["scale_comparison"]
    reference = dict(specification=specification,
        specification_id=comparison["reference_specification_id"], scale_ticks=1.)
    current = dict(specification=specification,
        specification_id=specification["specification_id"], scale_ticks=float(scale))
    audit = dict(order_count=int(aggregation.window_count), reference=reference, current=current,
        reference_spec_hash=identities_sha256(reference), current_spec_hash=identities_sha256(current),
        frame_identity=frame_exactness_identity(frame), by_side={})
    for name, code in (("buy", 1), ("sell", -1), ("unknown", 0)):
        rows = frame.loc[frame.side_code == code]
        observed = rows.old_coverage & rows.mechanism_observed
        delta = (rows.new_contribution - rows.old_contribution)[observed].to_numpy()
        context_delta = (rows.new_context - rows.old_context)[rows.old_coverage].to_numpy()
        audit["by_side"][name] = dict(order_count=len(rows), observed_count=int(observed.sum()),
            changed_count=int(np.count_nonzero(delta)), difference=value_summary(delta),
            max_absolute_difference=float(np.max(np.abs(delta), initial=0.)),
            context_changed_count=int(np.count_nonzero(context_delta)), context_difference=value_summary(context_delta),
            context_max_absolute_difference=float(np.max(np.abs(context_delta), initial=0.)),
            coverage_changed_count=int((rows.old_coverage != rows.new_coverage).sum()),
            context_zero_to_positive=int(((rows.old_context == 0) & (rows.new_context > 0) & rows.old_coverage).sum()),
            context_positive_to_zero=int(((rows.old_context > 0) & (rows.new_context == 0) & rows.old_coverage).sum()),
            old_contribution=value_summary(rows.old_contribution[observed]),
            new_contribution=value_summary(rows.new_contribution[observed]),
            zero_to_positive=int(((rows.old_contribution == 0) & (rows.new_contribution > 0) & observed).sum()),
            positive_to_zero=int(((rows.old_contribution > 0) & (rows.new_contribution == 0) & observed).sum()))
    verify_scale_audit(frame, audit)
    return frame, audit


def verify_scale_audit(frame, audit):
    frame = frame.drop(columns=[c for c in ("date", "code") if c in frame]).sort_values("order_id", kind="stable").reset_index(drop=True)
    if (len(frame) != audit["order_count"] or frame.order_id.duplicated().any()
        or not set(frame.side_code).issubset({-1, 0, 1})
        or not np.array_equal(frame.old_coverage, frame.new_coverage)):
        raise ValueError("F63 comparison changes the public order or coverage contract")
    for version in ("old", "new"):
        m = frame[version + "_marketability"].to_numpy()
        context = frame[version + "_context"].to_numpy()
        observed = frame[version + "_coverage"].to_numpy()
        expected = np.where(np.isfinite(m) & frame.near_touch.to_numpy(), 1. - m, 0.)
        contribution = np.where(observed & frame.mechanism_observed.to_numpy(), frame.mechanism.to_numpy() * context, 0.)
        if (not np.array_equal(context, expected)
            or not np.array_equal(frame[version + "_contribution"].to_numpy(), contribution)
            or np.any(context < 0) or np.any(context > 1)):
            raise ValueError("F63 comparison changes the shared mechanism or context formula")
    if float(audit["current"]["scale_ticks"]) >= 1.:
        valid = np.isfinite(frame.old_marketability) & np.isfinite(frame.new_marketability)
        if ((frame.new_marketability[valid] < frame.old_marketability[valid]).any()
            or (frame.new_context > frame.old_context).any()):
            raise ValueError("F63 scale comparison violates marketability monotonicity")
    if frame_exactness_identity(frame) != audit["frame_identity"]:
        raise ValueError("persisted F63 comparison differs from scored order evidence")
    for key in ("reference", "current"):
        if identities_sha256(audit[key]) != audit[key + "_spec_hash"]:
            raise ValueError("F63 comparison specification identity differs")
    return len(frame)
