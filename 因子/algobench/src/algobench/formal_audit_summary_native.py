"""短数组沿用同样的有限值排序、分位数插值及 NumPy 求和。"""
import ctypes as ct
from functools import lru_cache
import json
from pathlib import Path
import platform

import numpy as np

from .formal_array_native import _sha
from .formal_pair_native import FROZEN_FLAGS

SOURCE = Path(__file__).resolve().parents[2] / 'native/audit_summary.cpp'


class NativeAuditSummaryLibrary:
    def __init__(self, manifest):
        path = Path(manifest).resolve(strict=True)
        payload = json.loads(path.read_text(encoding='utf-8'))
        library = path.parent / payload['library']
        if (platform.python_implementation() != 'CPython'
                or payload.get('schema_version') != 'formal-audit-summary-native-build-v1'
                or payload.get('abi') != 1 or payload.get('flags') != list(FROZEN_FLAGS)
                or payload.get('source_sha256') != _sha(SOURCE)
                or payload.get('library_sha256') != _sha(library)):
            raise ValueError('native audit summary build differs')
        self.library = ct.PyDLL(str(library))
        self.library.audit_summary_abi.restype = ct.c_int64
        if self.library.audit_summary_abi() != 1:
            raise ValueError('native audit summary ABI differs')
        self.library.audit_sorted_summary.argtypes = [ct.c_int64]*2+[ct.c_void_p]*4
        self.library.audit_sorted_summary.restype = None
        self.identity = dict(manifest=str(path),manifest_sha256=_sha(path),**payload)

    def summary(self, values, *, histogram_domain=None):
        from .formal_raw_consensus_audit import _value_summary_python, _SUMMARY_QUANTILE_NAMES
        values = np.asarray(values,dtype=float)
        if histogram_domain is not None or values.ndim!=1:
            return _value_summary_python(values,histogram_domain=histogram_domain)
        values = np.require(values,requirements=['ALIGNED'])
        sorted_values = np.empty(len(values),dtype=np.float64)
        quantiles = np.empty(7,dtype=np.float64)
        counts = np.empty(2,dtype=np.int64)
        self.library.audit_sorted_summary(len(values),values.strides[0],
            *(ct.c_void_p(value.ctypes.data) for value in (values,sorted_values,quantiles,counts)))
        if counts[1]:
            return _value_summary_python(values)
        count = int(counts[0])
        # 求和继续用相同的已排序 NumPy 数组，保留其 pairwise 次序。
        return dict(count=count,total=float(sorted_values[:count].sum()),
            quantiles=dict(zip(_SUMMARY_QUANTILE_NAMES,quantiles.tolist())) if count else {})


@lru_cache(maxsize=4)
def load_audit_summary_library(manifest):
    return NativeAuditSummaryLibrary(manifest)
