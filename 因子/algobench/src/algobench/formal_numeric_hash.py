"""与 pandas 数值列哈希及逐列组合逐位一致的编译循环。"""

from itertools import chain
from dataclasses import dataclass

import numpy as np
import pandas as pd
from pandas.core.util.hashing import combine_hash_arrays

try:
    from numba import njit
except ImportError:
    njit = None


def _compile(function):
    return njit(cache=True, nogil=True)(function) if njit else function


@_compile
def _mix(value):
    value = np.uint64(value)
    value ^= value >> np.uint64(30)
    value *= np.uint64(0xBF58476D1CE4E5B9)
    value ^= value >> np.uint64(27)
    value *= np.uint64(0x94D049BB133111EB)
    return value ^ (value >> np.uint64(31))


@_compile
def _hash_numeric(bits):
    output = np.empty(len(bits), dtype=np.uint64)
    for row in range(len(bits)):
        output[row] = _mix(bits[row])
    return output


@_compile
def _combine_numeric(output, bits, multiplier):
    for row in range(len(bits)):
        output[row] = (output[row] ^ _mix(bits[row])) * multiplier


@_compile
def _combine_prehashed(output, hashes, multiplier):
    for row in range(len(hashes)):
        output[row] = (output[row] ^ hashes[row]) * multiplier


@_compile
def _combine_constant(output, value_hash, multiplier):
    for row in range(len(output)):
        output[row] = (output[row] ^ value_hash) * multiplier


@dataclass(frozen=True)
class ConstantObjectArray:
    value: str
    rows: int

    def __len__(self):
        return self.rows


def _expanded(value):
    return np.full(value.rows, value.value, dtype=object) if isinstance(value, ConstantObjectArray) else value


def _numeric_bits(values):
    if not isinstance(values, np.ndarray) or values.ndim != 1:
        return None
    dtype = values.dtype
    if dtype.kind == "b":
        # bool 的底层字节可以不是 0/1；遵循 pandas 的布尔数值转换。
        return values.astype(np.uint64)
    if dtype.kind in "iufMm" and dtype.itemsize in (1, 2, 4, 8):
        # 与 pandas 的原生无符号 view 相同，保留负零、NaN 位型和窄整数位宽。
        return values.view("u" + str(dtype.itemsize))
    return None


def hash_array(values):
    if isinstance(values, np.ndarray) and values.ndim == 1 and len(values) and values.strides[0] == 0:
        scalar_hash = pd.util.hash_array(values[:1], categorize=True)[0]
        return np.full(len(values), scalar_hash, dtype=np.uint64)
    bits = _numeric_bits(values) if njit else None
    return _hash_numeric(bits) if bits is not None else pd.util.hash_array(values, categorize=True)


def combined_array_hashes(arrays, num_items):
    if not njit:
        return combine_hash_arrays((pd.util.hash_array(_expanded(value), categorize=True) for value in arrays), num_items)
    iterator = iter(arrays)
    try:
        first = next(iterator)
    except StopIteration:
        return np.empty(0, dtype=np.uint64)
    output = np.full(len(first), np.uint64(0x345678), dtype=np.uint64)
    multiplier = 1000003
    count = 0
    for value in chain((first,), iterator):
        if len(value) != len(output):
            raise ValueError("row hash columns must have equal lengths")
        if isinstance(value, ConstantObjectArray):
            value_hash = pd.util.hash_array(np.array([value.value], dtype=object), categorize=True)[0]
            _combine_constant(output, value_hash, np.uint64(multiplier))
        elif isinstance(value, np.ndarray) and value.ndim == 1 and len(value) and value.strides[0] == 0:
            value_hash = pd.util.hash_array(value[:1], categorize=True)[0]
            _combine_constant(output, value_hash, np.uint64(multiplier))
        else:
            bits = _numeric_bits(value)
            if bits is None:
                _combine_prehashed(output, pd.util.hash_array(value, categorize=True), np.uint64(multiplier))
            else:
                _combine_numeric(output, bits, np.uint64(multiplier))
        multiplier += 82520 + 2 * (num_items - count)
        count += 1
    if count != num_items:
        raise ValueError("row hash column count differs")
    output += np.uint64(97531)
    return output
