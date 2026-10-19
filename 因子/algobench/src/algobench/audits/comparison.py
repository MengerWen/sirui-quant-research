"""可见性审计的截面误差统计，不提供取数入口。"""
import numpy as np


def error_summary(original, changed, *, scale_reference=None):
    """按当日原值截面尺度比较，缺失变化与有限值误差分别计数。"""
    a, b = np.asarray(original, float), np.asarray(changed, float)
    finite_a, finite_b = np.isfinite(a), np.isfinite(b)
    both = finite_a & finite_b
    scale_values = a if scale_reference is None else np.asarray(scale_reference, float)
    absolute = np.abs(scale_values[np.isfinite(scale_values)])
    scale = float(np.median(absolute)) if len(absolute) else 1.0
    scale_rule = "median_abs_finite_original"
    if scale == 0:
        positive = absolute[absolute > 0]
        scale = float(np.median(positive)) if len(positive) else 1.0
        scale_rule = "median_positive_abs_original" if len(positive) else "all_zero_scale_1"
    error = np.abs(b[both]-a[both])/np.maximum(np.abs(a[both]), scale)
    bit_equal = np.zeros(len(a), dtype=bool)
    bit_equal[both] = a[both].view(np.uint64) == b[both].view(np.uint64)
    both_nan = np.isnan(a) & np.isnan(b)
    bit_equal[both_nan] = True
    return dict(scale=scale, scale_rule=scale_rule, observations=len(a), paired_finite=int(both.sum()),
        equal_fraction=float(bit_equal.mean()), missing_changes=int(np.sum(finite_a != finite_b)),
        original_missing_to_finite=int(np.sum(~finite_a & finite_b)),
        finite_to_missing=int(np.sum(finite_a & ~finite_b)),
        median=float(np.median(error)) if len(error) else None,
        p99=float(np.quantile(error, .99)) if len(error) else None,
        maximum=float(error.max()) if len(error) else None,
        maximum_position=int(np.flatnonzero(both)[np.argmax(error)]) if len(error) else None)
