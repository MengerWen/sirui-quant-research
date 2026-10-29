"""多列矩阵的同顺序校验与方向归约。"""
import ctypes as ct
from functools import lru_cache
import json
import math
from pathlib import Path

import numpy as np

from .formal_array_native import _sha
from .formal_pair_native import FROZEN_FLAGS

SOURCE=Path(__file__).resolve().parents[2]/'native/directional_reduction.cpp'


class NativeDirectionalLibrary:
    def __init__(self,manifest):
        path=Path(manifest).resolve(strict=True)
        payload=json.loads(path.read_text(encoding='utf-8'))
        library=path.parent/payload['library']
        if (payload.get('schema_version')!='formal-directional-native-build-v1'
                or payload.get('abi')!=1 or payload.get('flags')!=list(FROZEN_FLAGS)
                or payload.get('source_sha256')!=_sha(SOURCE)
                or payload.get('library_sha256')!=_sha(library)):
            raise ValueError('native directional build identity differs')
        self.library=ct.CDLL(str(library))
        self.library.directional_reduction_abi.restype=ct.c_int64
        if self.library.directional_reduction_abi()!=1:
            raise ValueError('native directional ABI differs')
        self.library.factor_directional_sums.argtypes=[ct.c_int64]*4+[ct.c_void_p]*5+[ct.c_double]*2+[ct.c_void_p]*2
        self.library.factor_directional_sums.restype=ct.c_int
        self.identity=dict(manifest=str(path),manifest_sha256=_sha(path),**payload)

    def reduce(self,context,contributions,*,minimum=0.,maximum=1.,preserve_column_sum_order=False,execution=None):
        from .formal_aggregation import AggregationContext,CountDirectionalProjection,_reduce_count_directional_matrix_reference
        if not isinstance(context,AggregationContext):
            raise TypeError('context must be an AggregationContext')
        matrix=np.asarray(contributions,dtype=np.float64)
        if matrix.ndim==1:
            matrix=matrix[:,None]
        if matrix.ndim!=2 or matrix.shape[0]!=len(context.order_id):
            raise ValueError('contribution matrix must have one row per lifecycle order')
        if preserve_column_sum_order or matrix.shape[1]<=1:
            return _reduce_count_directional_matrix_reference(context,contributions,minimum=minimum,
                maximum=maximum,preserve_column_sum_order=preserve_column_sum_order)
        if execution is not None:
            selected=(matrix.size>=execution.directional_minimum_c_cells if matrix.flags.c_contiguous
                else matrix.flags.f_contiguous and matrix.shape[1]==execution.directional_f_columns
                    and len(matrix)>=execution.directional_minimum_f_rows)
            if not selected:
                return _reduce_count_directional_matrix_reference(context,contributions,minimum=minimum,maximum=maximum)
        try:
            lower,upper=float(minimum),float(maximum)
        except (ValueError,TypeError,OverflowError):
            return _reduce_count_directional_matrix_reference(context,contributions,minimum=minimum,maximum=maximum)
        matrix=np.require(matrix,requirements=['ALIGNED'])
        raw_masks=tuple(np.asarray(value) for value in
            (context.count_base_mask,context.buy_side_mask,context.sell_side_mask,context.unknown_side_mask))
        if any(value.dtype!=np.dtype(bool) or value.shape!=(len(matrix),) for value in raw_masks):
            return _reduce_count_directional_matrix_reference(context,contributions,minimum=minimum,maximum=maximum)
        masks=[np.require(value,requirements=['C','ALIGNED']) for value in raw_masks]
        buy_sum,sell_sum=(np.zeros(matrix.shape[1],dtype=np.float64) for _ in range(2))
        status=self.library.factor_directional_sums(*matrix.shape,*matrix.strides,
            ct.c_void_p(matrix.ctypes.data),*(ct.c_void_p(value.ctypes.data) for value in masks),
            lower,upper,ct.c_void_p(buy_sum.ctypes.data),ct.c_void_p(sell_sum.ctypes.data))
        if status&1:
            raise ValueError('count/all-orders contributions must be finite')
        if not math.isfinite(lower) or not math.isfinite(upper) or lower>upper:
            raise ValueError('invalid contribution bounds')
        if status&2:
            raise ValueError('count/all-orders contributions exceed declared bounds')
        if status&4:
            raise ValueError('unknown-side orders cannot carry directional activity')
        denominator=float(context.window_count)
        if denominator==0.:
            missing=np.full(matrix.shape[1],np.nan,dtype=np.float64)
            return CountDirectionalProjection(total=missing.copy(),buy=missing.copy(),sell=missing.copy(),
                net=missing.copy(),absnet=missing.copy(),denominator=0.)
        buy,sell=buy_sum/denominator,sell_sum/denominator
        total,net=buy+sell,buy-sell
        absnet=np.abs(net)
        if not np.allclose(total,buy+sell,rtol=0.,atol=1e-15):
            raise AssertionError('directional total identity failed')
        if not np.allclose(absnet,np.abs(buy-sell),rtol=0.,atol=1e-15):
            raise AssertionError('directional absnet identity failed')
        return CountDirectionalProjection(total=total,buy=buy,sell=sell,net=net,
            absnet=absnet,denominator=denominator)


@lru_cache(maxsize=4)
def load_directional_library(manifest):
    return NativeDirectionalLibrary(manifest)
