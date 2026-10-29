"""Direction-aware sufficient telemetry for the frozen observable raw maximum."""

import hashlib
from functools import lru_cache
import numpy as np

_SUMMARY_PROBABILITIES = (0., .25, .5, .75, .9, .99, 1.)
_SUMMARY_QUANTILE_NAMES = tuple(map(str, _SUMMARY_PROBABILITIES))


@lru_cache(maxsize=512)
def _summary_quantile_positions(count):
    virtual = (count - 1) * np.asarray(_SUMMARY_PROBABILITIES)
    previous = np.floor(virtual).astype(np.intp)
    following = previous + 1
    previous[virtual >= count - 1] = -1
    following[virtual >= count - 1] = -1
    fraction = virtual - previous
    for values in (previous, following, fraction):
        values.setflags(write=False)
    return previous, following, fraction


def _sorted_summary_quantiles(values):
    # 保持 NumPy linear 分位数的运算顺序；已排序数据无需再次 partition。
    # partition 可能交换同值的正负零，其符号交回原入口处理。
    if np.signbit(values[values == 0]).any():
        return np.quantile(values, _SUMMARY_PROBABILITIES)
    previous, following, fraction = _summary_quantile_positions(len(values))
    left, right = values[previous], values[following]
    difference = right - left
    result = left + difference * fraction
    np.subtract(right, difference * (1 - fraction), out=result, where=fraction >= .5)
    return result


def verify_order_audit(frame, audit):
    """Bind persisted attribution to the independently scored directional traces."""
    groups = audit["order_audit_group_order"]
    if frame.duplicated(["mechanism_group", "order_id"]).any():
        raise ValueError("duplicate order attribution")
    if not set(frame["mechanism_group"]).issubset(range(len(groups))):
        raise ValueError("unknown mechanism group")
    if not set(frame["side_code"]).issubset({-1, 0, 1}):
        raise ValueError("unknown order side code")
    for index, group in enumerate(groups):
        evidence = frame.loc[frame["mechanism_group"] == index].sort_values("order_id", kind="stable")
        expected = audit["directional_maxima"][group]
        count = evidence["observed_member_count"].to_numpy()
        bits = evidence["tied_member_bits"].to_numpy(dtype=np.uint64)
        maximum = evidence["maximum"].to_numpy(float)
        runner = evidence["runner_up"].to_numpy(float)
        if (np.any(count < 0) or np.any(count > len(expected["canonical_members"]))
            or np.any(bits >> np.uint64(len(expected["canonical_members"])))
            or not np.array_equal(bits > 0, count > 0)
            or not np.array_equal(np.isfinite(maximum), count > 0)
            or not np.array_equal(np.isfinite(runner), count > 1)
            or np.any(runner > maximum)):
            raise ValueError("invalid persisted maximum or tied-member evidence")
        for side, side_code in (("buy", 1), ("sell", -1), ("unknown", 0)):
            rows = evidence.loc[evidence["side_code"] == side_code]
            target = expected["by_side"][side]
            patterns, counts = np.unique(rows.loc[rows.tied_member_bits > 0, "tied_member_bits"], return_counts=True)
            counted_ties = {int(pattern): int(count) for pattern, count in zip(patterns, counts)}
            declared_ties = {_tied_member_bitmap(item, expected["canonical_members"]): item["count"]
                for item in target["tied_member_sets"]}
            if counted_ties != declared_ties or len(declared_ties) != len(target["tied_member_sets"]):
                raise ValueError("counted tie sets differ from persisted order attribution")
            digest = hashlib.sha256()
            for name, dtype in (("order_id", "<i8"), ("tied_member_bits", "<u8"),
                                ("maximum", "<f8"), ("runner_up", "<f8")):
                values = rows[name].to_numpy(dtype=dtype)
                if name in ("maximum", "runner_up"):
                    values = np.where(np.isnan(values), -np.inf, values).astype(dtype)
                digest.update(values.tobytes())
            if len(rows) != target["order_count"] or digest.hexdigest() != target["order_winner_sha256"]:
                raise ValueError("persisted order attribution differs from the scored trace")
    return len(frame)


def value_summary(values, *, histogram_domain=None):
    from .formal_array_native import current_array_native_execution
    settings = current_array_native_execution()
    if (settings.enabled and settings.audit_summary_manifest and histogram_domain is None
            and np.ndim(values)==1 and len(values)<=settings.audit_summary_maximum_rows):
        from .formal_audit_summary_native import load_audit_summary_library
        return load_audit_summary_library(settings.audit_summary_manifest).summary(values)
    return _value_summary_python(values,histogram_domain=histogram_domain)


def _value_summary_python(values, *, histogram_domain=None):
    values = np.asarray(values, dtype=float)
    population = len(values)
    values = np.sort(values[np.isfinite(values)])
    result = dict(count=len(values), total=float(values.sum()),
        quantiles=dict(zip(_SUMMARY_QUANTILE_NAMES, _sorted_summary_quantiles(values).tolist())) if len(values) else {})
    if histogram_domain is not None:
        left, right = map(float, histogram_domain)
        if not np.isfinite([left, right]).all() or left >= right:
            raise ValueError("histogram domain must have ordered finite bounds")
        edges = np.linspace(left, right, 101)
        if np.isfinite(edges).all():
            positions = np.searchsorted(values, edges, side="left")
            positions[-1] = np.searchsorted(values, edges[-1], side="right")
            counts = np.diff(positions)
            underflow, overflow = int(positions[0]), len(values)-int(positions[-1])
        else:
            counts, _ = np.histogram(values, bins=edges)
            underflow, overflow = int(np.sum(values < left)), int(np.sum(values > right))
        result["fixed_histogram"] = dict(domain=[left, right], bin_count=100, counts=counts.tolist(),
            missing_count=population-len(values), underflow_count=underflow,
            overflow_count=overflow)
    return result


def tied_members(record, canonical_members):
    """Decode the complete counted tie set against its declared member axis."""
    bits = _tied_member_bitmap(record, canonical_members)
    return [name for index, name in enumerate(canonical_members) if bits & (1 << index)]


def _tied_member_bitmap(record, canonical_members):
    if "member_bits" not in record:
        members = list(record["members"])
        if members != [name for name in canonical_members if name in members] or not members:
            raise ValueError("tie members differ from the canonical member axis")
        return sum(1 << index for index, name in enumerate(canonical_members) if name in members)
    token = record["member_bits"]
    if not isinstance(token, str) or len(token) != 16 or any(c not in "0123456789abcdef" for c in token):
        raise ValueError("tie member bitmap must be a canonical 64-bit hexadecimal string")
    bits = int(token, 16)
    if not bits or bits >> len(canonical_members):
        raise ValueError("tie member bitmap exceeds the canonical member axis")
    return bits


def _maximum_primitives(columns, observables, members, count):
    from .formal_array_native import current_array_native_execution, load_array_library
    native = current_array_native_execution()
    if native.enabled:
        return load_array_library(native.build_manifest).maximum_primitives(columns, observables, members, count)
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
    return maximum, second, ties, observed_count


def maximum_audit(order_ids, members, columns, observables, base_mask, side_masks, *, evidence_sink=None):
    """Retain every tied member set as a lossless counted category per side."""
    count = len(order_ids)
    if not 0 < len(members) <= 63 or len(set(members)) != len(members):
        raise ValueError("maximum audit requires 1 to 63 unique canonical members")
    maximum, second, ties, observed_count = _maximum_primitives(columns, observables, members, count)
    gap = np.full(count, np.nan)
    usable = observed_count >= 2
    gap[usable] = maximum[usable] - second[usable]
    if evidence_sink is not None:
        selected = np.asarray(base_mask, dtype=bool)
        side_codes = np.zeros(count, dtype=np.int8)
        side_codes[np.asarray(side_masks.get("buy", np.zeros(count)), dtype=bool)] = 1
        side_codes[np.asarray(side_masks.get("sell", np.zeros(count)), dtype=bool)] = -1
        order = np.argsort(np.asarray(order_ids)[selected], kind="stable")
        evidence_sink({"order_id": np.asarray(order_ids)[selected][order].astype(np.int64),
            "side_code": side_codes[selected][order], "tied_member_bits": ties[selected][order],
            "maximum": np.where(np.isfinite(maximum), maximum, np.nan)[selected][order],
            "runner_up": np.where(np.isfinite(second), second, np.nan)[selected][order],
            "observed_member_count": observed_count[selected][order]})
    rows = {}
    for side, side_mask in side_masks.items():
        selected = np.asarray(base_mask, dtype=bool) & np.asarray(side_mask, dtype=bool)
        observable = selected & (observed_count > 0)
        patterns, counts = np.unique(ties[observable], return_counts=True)
        tie_sets = []
        canonical = dict.fromkeys(members, 0)
        for pattern, number in zip(patterns.tolist(), counts.tolist()):
            winner = (pattern & -pattern).bit_length() - 1
            canonical[members[winner]] += number
            tie_sets.append(dict(member_bits=format(pattern, "016x"), count=number))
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
    return dict(canonical_members=list(members), tied_member_set_encoding="canonical_hex_bitmap_v1", by_side=rows)
