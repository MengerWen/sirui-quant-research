"""按结构提速合同比较两市场的列值与离散决策。"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import hashlib
import math
from typing import Iterable, Sequence

import numpy as np
import pandas as pd

from .formal_exactness import _canonical_cell, canonical_table_frame, frame_exactness_identity


RELATIVE_TOLERANCE = 1e-12
COMPARISON_SCHEMA = "formal-structural-tolerance-v1"


@dataclass(frozen=True)
class DecisionBoundary:
    """row 是对齐后的位置；boundary 为门槛或次优分数。"""

    column: str
    row: int
    kind: str
    left_value: float
    left_boundary: float
    right_value: float
    right_boundary: float
    median_nonzero: float
    left_key: object = None
    right_key: object = None
    downstream_rows: tuple[int, ...] = ()

    def __post_init__(self):
        if self.kind not in ("threshold", "ranking", "tie"):
            raise ValueError("boundary kind must be threshold, ranking or tie")
        if type(self.row) is not int or self.row < 0:
            raise ValueError("boundary row must be a nonnegative aligned position")
        values = (self.left_value, self.left_boundary, self.right_value,
                  self.right_boundary, self.median_nonzero)
        if not all(math.isfinite(x) for x in values) or self.median_nonzero < 0:
            raise ValueError("boundary evidence must be finite with a nonnegative median")
        rows = tuple(self.downstream_rows)
        if len(set(rows)) != len(rows) or any(type(row) is not int or row < 0 for row in rows):
            raise ValueError('boundary downstream rows must be distinct nonnegative positions')
        object.__setattr__(self, 'downstream_rows', rows)


def _render(value):
    """精确编码可安全写入 JSON，保留大整数、嵌套值及缺失类别。"""
    return json.loads(_canonical_cell(value))


def _discrete_identity(frame):
    identity = frame_exactness_identity(frame)
    # nullable/Arrow 整数的身份补充整数 buffer，避免通用 hash 转换经过浮点。
    digest = hashlib.sha256(identity['values_sha256'].encode('ascii'))
    for column in frame:
        series = frame[column]
        if pd.api.types.is_integer_dtype(series.dtype) or pd.api.types.is_bool_dtype(series.dtype):
            unsigned = pd.api.types.is_unsigned_integer_dtype(series.dtype)
            values = series.to_numpy(dtype='<u8' if unsigned else '<i8', na_value=0)
            digest.update(str(column).encode('utf-8') + b'\0' + str(series.dtype).encode('utf-8') + b'\0')
            digest.update(values.tobytes())
            digest.update(np.packbits(series.isna().to_numpy(), bitorder='little').tobytes())
    return dict(identity, schema_version='formal-discrete-tolerance-identity-v1', values_sha256=digest.hexdigest())


def _relative_errors(x, y, median):
    # 同号先作差以保留接近门槛时的精度；异号先缩放以防溢出。
    scale = np.maximum(np.maximum(np.abs(x), np.abs(y)), median)
    result = np.zeros(len(x), dtype=np.float64)
    nonzero = scale != 0
    same = nonzero & (np.signbit(x) == np.signbit(y))
    opposite = nonzero & ~same
    result[same] = np.abs(x[same] - y[same]) / scale[same]
    result[opposite] = np.abs(x[opposite] / scale[opposite]) + np.abs(y[opposite] / scale[opposite])
    return result


def _median_nonzero(x, y):
    values = np.concatenate((np.abs(x[np.isfinite(x) & (x != 0)]),
                             np.abs(y[np.isfinite(y) & (y != 0)])))
    if not len(values):
        return 0.0
    # 避免中间两个极大有限值求和溢出，也保留次正规数。
    middle = len(values) // 2
    values.partition((middle - 1, middle) if len(values) % 2 == 0 else middle)
    if len(values) % 2:
        return values[middle]
    low, high = values[middle - 1], values[middle]
    return low + (high - low) / 2


def _boundary_payload(evidence):
    margins, tolerances = [], []
    for value, boundary in ((evidence.left_value, evidence.left_boundary),
                            (evidence.right_value, evidence.right_boundary)):
        scale = max(abs(value), abs(boundary), evidence.median_nonzero)
        relative = _relative_errors(np.array([value]), np.array([boundary]), evidence.median_nonzero)[0]
        if relative > RELATIVE_TOLERANCE:
            return None
        margins.append(_render(value - boundary))
        tolerances.append(scale * RELATIVE_TOLERANCE)
    return dict(evidence={k: _render(v) if k.endswith("_key") else v
                          for k, v in asdict(evidence).items()},
                margins=margins, absolute_tolerances=tolerances)


def _aligned_frames(left, right, keys, ordered):
    if not ordered and not keys:
        raise ValueError("unordered comparison requires explicit unique row keys")
    if len(set(keys)) != len(keys) or any(k not in left for k in keys):
        raise ValueError("row keys must name unique existing columns")
    if not keys:
        return left, right, None
    tokens = []
    for frame in (left, right):
        if frame[list(keys)].isna().any().any():
            raise ValueError("row keys must not contain missing values")
        rows = [tuple(_canonical_cell(frame[k].iloc[i]) for k in keys) for i in range(len(frame))]
        if len(set(rows)) != len(rows):
            raise ValueError("row keys must uniquely identify every row")
        tokens.append(rows)
    if set(tokens[0]) != set(tokens[1]):
        return left, right, dict(reason="row_set", left_only=[list(k) for k in sorted(set(tokens[0])-set(tokens[1]))],
                                 right_only=[list(k) for k in sorted(set(tokens[1])-set(tokens[0]))])
    if ordered:
        if tokens[0] != tokens[1]:
            return left, right, dict(reason="row_order")
        return left, right, None
    lookup = {token: i for i, token in enumerate(tokens[1])}
    return left, right.iloc[[lookup[token] for token in tokens[0]]], None


def frame_tolerance_comparison(
    left: pd.DataFrame, right: pd.DataFrame, *, key_columns: Sequence[str] = (),
    ordered: bool = True, discrete_columns: Iterable[str] = (),
    boundaries: Iterable[DecisionBoundary] = (),
) -> dict:
    """返回完整差异；边界翻转需要人工审阅，永远不自动放行。

    浮点 dtype 的计数、门槛判定、匹配、选择和排序列必须显式列入
    discrete_columns。DataFrame index 不作为输出列，行身份通过 key_columns 声明。
    """
    if not isinstance(left, pd.DataFrame) or not isinstance(right, pd.DataFrame):
        raise TypeError("tolerance comparison requires two pandas DataFrames")
    if not left.columns.is_unique or not right.columns.is_unique:
        raise ValueError("comparison requires unique columns")
    result = dict(schema_version=COMPARISON_SCHEMA, rtol=RELATIVE_TOLERANCE,
                  median_policy="pooled_finite_nonzero_absolute", passed=False,
                  status="defect", rows=len(left), columns={}, schema_differences=[],
                  discrete_differences=[], boundary_flips=[], float_differences=[])
    if list(left.columns) != list(right.columns) or left.shape != right.shape:
        result["schema_differences"].append(dict(reason="columns_or_shape",
            left_columns=list(left.columns), right_columns=list(right.columns),
            left_shape=list(left.shape), right_shape=list(right.shape)))
        return result
    discrete = set(discrete_columns) | set(key_columns)
    if discrete - set(left.columns):
        raise ValueError("discrete columns must exist in both frames")
    left, right, alignment = _aligned_frames(left, right, tuple(key_columns), ordered)
    if alignment is not None:
        result["schema_differences"].append(alignment)
        return result
    evidence = {}
    for boundary in boundaries:
        if not isinstance(boundary, DecisionBoundary) or boundary.row >= len(left) or boundary.column not in left:
            raise ValueError("boundary evidence must identify an existing aligned cell")
        if any(row >= len(left) for row in boundary.downstream_rows):
            raise ValueError('boundary downstream rows must exist in the aligned output')
        key = (boundary.column, boundary.row)
        if key in evidence:
            raise ValueError("duplicate boundary evidence")
        evidence[key] = boundary
    changes = {}
    boundary_rows = np.zeros(len(left), dtype=bool)
    for boundary in evidence.values():
        boundary_rows[boundary.row] = True
        boundary_rows[list(boundary.downstream_rows)] = True
    discrete_names = []
    for column in left:
        a, b = left[column], right[column]
        category_equal = True
        if isinstance(a.dtype, pd.CategoricalDtype) and isinstance(b.dtype, pd.CategoricalDtype):
            category_equal = (a.cat.ordered == b.cat.ordered and
                [_canonical_cell(v) for v in a.cat.categories] == [_canonical_cell(v) for v in b.cat.categories])
        if a.dtype != b.dtype or not category_equal:
            result["schema_differences"].append(dict(column=column, reason="dtype_or_categories",
                left=str(a.dtype), right=str(b.dtype)))
            continue
        null_a, null_b = a.isna().to_numpy(), b.isna().to_numpy()
        missing = null_a != null_b
        floating = pd.api.types.is_float_dtype(a.dtype) and column not in discrete
        summary = dict(dtype=str(a.dtype), kind="float" if floating else "discrete",
                       missing_mismatch=int(missing.sum()), value_mismatch=0,
                       max_relative_error=0.0, over_tolerance_count=0)
        result["columns"][column] = summary
        if floating:
            x, y = (s.to_numpy(dtype=np.float64, na_value=np.nan) for s in (a, b))
            finite = np.isfinite(x) & np.isfinite(y)
            median = _median_nonzero(x, y)
            errors = np.zeros(len(a))
            errors[finite] = _relative_errors(x[finite], y[finite], median)
            nonfinite = ~finite & ~null_a & ~null_b & (x != y)
            bad = missing | nonfinite | (errors > RELATIVE_TOLERANCE)
            summary.update(median_nonzero=float(median),
                max_relative_error=float(errors.max(initial=0.0)) if not nonfinite.any() else "inf",
                over_tolerance_count=int((errors > RELATIVE_TOLERANCE).sum()),
                nonfinite_mismatch=int(nonfinite.sum()), value_mismatch=int(bad.sum()))
            changed = missing | (~null_a & ~null_b & (x != y))
            # 容差内的普通浮点变化只进入列统计；仅为边界审阅收集逐行载荷。
            for i in np.flatnonzero(bad | (changed & boundary_rows)):
                row = dict(column=column, row=int(i), left=_render(a.iloc[i]), right=_render(b.iloc[i]),
                           relative_error=float(errors[i]) if finite[i] else None,
                           reason="missing" if missing[i] else "nonfinite" if nonfinite[i] else "float")
                if boundary_rows[i]:
                    changes.setdefault(int(i), []).append(row)
                if bad[i]:
                    result["float_differences"].append(row)
        else:
            discrete_names.append(column)
            # 递归身份保留嵌套 ID 和整数精度；不把对象浮点放入容差路径。
            if pd.api.types.is_integer_dtype(a.dtype) or pd.api.types.is_bool_dtype(a.dtype):
                compared = a.array == b.array
                if hasattr(compared, 'fillna'):
                    compared = compared.fillna(False)
                equal = np.asarray(compared, dtype=bool) | (null_a & null_b)
            else:
                equal = np.fromiter((_canonical_cell(x) == _canonical_cell(y)
                    for x, y in zip(a, b)), dtype=bool, count=len(a))
            bad = missing | ~equal
            summary["value_mismatch"] = int(bad.sum())
            for i in np.flatnonzero(bad):
                row = dict(column=column, row=int(i), left=_render(a.iloc[i]), right=_render(b.iloc[i]),
                           reason="missing" if missing[i] else "discrete")
                if boundary_rows[i]:
                    changes.setdefault(int(i), []).append(row)
                result["discrete_differences"].append(row)
    used = set()
    for row in result["discrete_differences"]:
        key = (row["column"], row["row"])
        boundary = evidence.get(key)
        payload = None if boundary is None or row["reason"] == "missing" else _boundary_payload(boundary)
        if boundary is not None:
            used.add(key)
        if payload is not None:
            positions = tuple(dict.fromkeys((boundary.row, *boundary.downstream_rows)))
            result["boundary_flips"].append(dict(**row, **payload,
                downstream=[change for position in positions for change in changes.get(position, ())]))
    if evidence.keys() - used:
        raise ValueError("boundary evidence must correspond to a discrete value difference")
    if discrete_names:
        result["discrete_identities"] = dict(left=_discrete_identity(left[discrete_names]),
                                              right=_discrete_identity(right[discrete_names]))
    defects = (result["schema_differences"] or result["float_differences"] or
               len(result["discrete_differences"]) != len(result["boundary_flips"]))
    result["status"] = "defect" if defects else "review_required" if result["boundary_flips"] else "passed"
    result["passed"] = result["status"] == "passed"
    return result


def table_tolerance_comparison(left, right, **kwargs) -> dict:
    """按 Arrow schema 和原始 null mask 核对，再使用规范 pandas 视图。"""
    import pyarrow as pa
    if not isinstance(left, (pa.Table, pa.RecordBatch)) or not isinstance(right, (pa.Table, pa.RecordBatch)):
        raise TypeError("table comparison requires Arrow tables or record batches")
    if not left.schema.equals(right.schema, check_metadata=False) or len(left) != len(right):
        return dict(schema_version=COMPARISON_SCHEMA, passed=False, status="defect", reason="schema_or_shape")
    frames = []
    for table in (left, right):
        frame = canonical_table_frame(table).reset_index(drop=True)
        # pandas metadata 可把存储列恢复为 index；Arrow 表合同仍包含这些列。
        for field in table.schema:
            if field.name not in frame.columns:
                frame[field.name] = pd.Series(table.column(field.name), dtype=pd.ArrowDtype(field.type))
        frames.append(frame.loc[:, table.schema.names])
    result = frame_tolerance_comparison(*frames, **kwargs)
    a, b, alignment = _aligned_frames(*frames, tuple(kwargs.get("key_columns", ())), kwargs.get("ordered", True))
    if alignment is None:
        # null 与有效 NaN 在 pandas 中都呈现 NaN，须另外保留 Arrow 区别。
        positions = b.index.to_numpy() if not kwargs.get("ordered", True) else np.arange(len(right))
        for name in left.schema.names:
            null_a = left.column(name).is_null().to_numpy(zero_copy_only=False)
            null_b = right.column(name).is_null().to_numpy(zero_copy_only=False)[positions]
            if not np.array_equal(null_a, null_b):
                result["schema_differences"].append(dict(column=name, reason="arrow_null_mask",
                    rows=np.flatnonzero(null_a != null_b).tolist()))
                result.update(passed=False, status="defect")
    return result


def stock_support_tolerance_comparison(left, right) -> dict:
    """比较等权单股样本的游程编码，按原始观察序位核对浮点值。

    每段权重必须逐位等于整数次数乘 1/N；一般层级加权支持应使用
    其原始观察轴比较，不能在这里反推整数次数。
    """
    def decode(run):
        n = int(run.eligible_observations)
        if n < 0 or n > 2**52: raise ValueError('stock support count is outside exact float64 integers')
        values,weights = np.asarray(run.values),np.asarray(run.weights)
        if values.dtype != np.float64 or weights.dtype != np.float64 or values.ndim != 1 or values.shape != weights.shape:
            raise ValueError('stock support requires float64 value and weight axes')
        if not n:
            if len(values): raise ValueError('empty stock support has nonempty runs')
            return values,np.empty(0,np.int64)
        if not np.isfinite(values).all() or not np.isfinite(weights).all() or np.any(values[1:] <= values[:-1]):
            raise ValueError('stock support runs must be finite and strictly increasing')
        counts = np.rint(weights*n).astype(np.int64)
        if np.any(counts <= 0) or int(counts.sum()) != n or not np.array_equal(weights,counts*(1./n)):
            raise ValueError('support weights do not encode exact equal-weight stock multiplicities')
        return values,counts
    x,nx = decode(left);y,ny = decode(right)
    n = int(left.eligible_observations)
    result = dict(schema_version='formal-stock-support-tolerance-v1',rtol=RELATIVE_TOLERANCE,
        median_policy='pooled_finite_nonzero_absolute_by_observation',expanded_rows=n,
        left_runs=len(x),right_runs=len(y),passed=False,status='defect',float_differences=[])
    if n != right.eligible_observations:
        return dict(result,reason='eligible_observation_count')
    if not n: return dict(result,passed=True,status='passed',max_relative_error=0.)
    values = np.concatenate((np.abs(x),np.abs(y)))
    counts = np.concatenate((nx,ny))
    active = values != 0
    values,counts = values[active],counts[active]
    if len(values):
        order = np.argsort(values,kind='stable');values,counts = values[order],counts[order]
        cumulative = counts.cumsum();total = int(cumulative[-1])
        low,high = values[np.searchsorted(cumulative,[(total-1)//2,total//2],side='right')]
        median = float(low+(high-low)/2)
    else: median = 0.
    cx,cy = nx.cumsum(),ny.cumsum()
    ends = np.union1d(cx,cy)
    starts = np.r_[0,ends[:-1]]
    a,b = x[np.searchsorted(cx,starts,side='right')],y[np.searchsorted(cy,starts,side='right')]
    errors = _relative_errors(a,b,median)
    for i in np.flatnonzero(errors > RELATIVE_TOLERANCE):
        result['float_differences'].append(dict(row_start=int(starts[i]),row_stop=int(ends[i]),
            left=float(a[i]),right=float(b[i]),relative_error=float(errors[i])))
    result.update(median_nonzero=median,max_relative_error=float(errors.max()),
        passed=not result['float_differences'],status='defect' if result['float_differences'] else 'passed')
    return result
