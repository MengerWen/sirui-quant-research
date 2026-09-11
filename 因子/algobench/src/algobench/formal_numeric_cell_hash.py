"""在有界字节缓冲区内编码数值序列并保持 pandas v1 单元格哈希。"""

from functools import lru_cache

import numpy as np
import pandas as pd

from .formal_numeric_hash import _compile, _mix, njit


@_compile
def _rotate(value, count):
    return (value << np.uint64(count)) | (value >> np.uint64(64 - count))


@_compile
def _round(a, b, c, d):
    a += b
    b = _rotate(b, 13) ^ a
    a = _rotate(a, 32)
    c += d
    d = _rotate(d, 16) ^ c
    a += d
    d = _rotate(d, 21) ^ a
    c += b
    b = _rotate(b, 17) ^ c
    c = _rotate(c, 32)
    return a, b, c, d


@_compile
def _hash_bytes(buffer, size):
    # pandas 的默认 16 字节键及 SipHash-2-4，之后执行相同的数值混合。
    key0 = np.uint64(0x3736353433323130)
    key1 = np.uint64(0x3635343332313938)
    a = np.uint64(0x736F6D6570736575) ^ key0
    b = np.uint64(0x646F72616E646F6D) ^ key1
    c = np.uint64(0x6C7967656E657261) ^ key0
    d = np.uint64(0x7465646279746573) ^ key1
    stop = size - size % 8
    for start in range(0, stop, 8):
        word = np.uint64(0)
        for index in range(8):
            word |= np.uint64(buffer[start + index]) << np.uint64(index * 8)
        d ^= word
        for _ in range(2):
            a, b, c, d = _round(a, b, c, d)
        a ^= word
    word = np.uint64(size) << np.uint64(56)
    for index in range(size - stop):
        word |= np.uint64(buffer[stop + index]) << np.uint64(index * 8)
    d ^= word
    for _ in range(2):
        a, b, c, d = _round(a, b, c, d)
    a ^= word
    c ^= np.uint64(255)
    for _ in range(4):
        a, b, c, d = _round(a, b, c, d)
    return _mix(a ^ b ^ c ^ d)


@_compile
def _literal(buffer, cursor, value):
    for char in value:
        buffer[cursor] = char
        cursor += 1
    return cursor


@_compile
def _integer(buffer, cursor, value):
    if value < 0:
        buffer[cursor] = 45
        cursor += 1
        magnitude = np.uint64(-(value + 1)) + np.uint64(1)
    else:
        magnitude = np.uint64(value)
    start = cursor
    while True:
        buffer[cursor] = 48 + magnitude % np.uint64(10)
        cursor += 1
        magnitude //= np.uint64(10)
        if magnitude == 0:
            break
    for index in range((cursor - start) // 2):
        left, right = start + index, cursor - index - 1
        buffer[left], buffer[right] = buffer[right], buffer[left]
    return cursor


@_compile
def _ragged_hashes(values, offsets, selected):
    result = np.empty(len(selected), dtype=np.uint64)
    buffer = np.empty(128, dtype=np.uint8)
    for row, position in enumerate(selected):
        start, stop = offsets[position], offsets[position + 1]
        count = stop - start
        capacity = 96 + count * 44
        if capacity > len(buffer):
            buffer = np.empty(capacity, dtype=np.uint8)
        cursor = _literal(buffer, 0, b'{"dtype":"int64","kind":"array","shape":[')
        cursor = _integer(buffer, cursor, count)
        cursor = _literal(buffer, cursor, b'],"value":[')
        for index in range(start, stop):
            if index != start:
                buffer[cursor] = 44
                cursor += 1
            cursor = _literal(buffer, cursor, b'{"kind":"int","value":')
            cursor = _integer(buffer, cursor, values[index])
            buffer[cursor] = 125
            cursor += 1
        cursor = _literal(buffer, cursor, b']}')
        result[row] = _hash_bytes(buffer, cursor)
    return result


@lru_cache(maxsize=1)
def prepare_numeric_cell_hash_kernel():
    if njit is None:
        return False
    from numba import types
    integer = types.Array(types.int64, 1, "A", readonly=True)
    _ragged_hashes.compile((integer, integer, integer))
    _ragged_hashes.disable_compile()
    matrix = types.Array(types.int64, 2, "A", readonly=True)
    _sequence_hashes.compile((matrix, integer, types.boolean))
    _sequence_hashes.disable_compile()
    # 入口验证实际安装的 pandas；若其哈希约定变化，则保留通用规范编码。
    from .formal_exactness import _canonical_cell
    values = np.array([np.iinfo(np.int64).min, 0, np.iinfo(np.int64).max], dtype=np.int64)
    offsets = np.array([0, 0, 1, 3], dtype=np.int64)
    selected = np.arange(3, dtype=np.int64)
    expected = pd.util.hash_array(np.array([
        _canonical_cell(values[offsets[i]:offsets[i + 1]]) for i in selected], dtype=object))
    if not np.array_equal(_ragged_hashes(values, offsets, selected), expected):
        return False
    for data in (values.reshape(1, -1), np.array([[0., -0., np.inf, -np.inf, np.nan,
            np.nextafter(0., 1.), -np.nextafter(0., 1.), 1., 1.5, np.finfo(float).max]])):
        expected = pd.util.hash_array(np.array([_canonical_cell(data[0].tolist())], dtype=object))
        actual = _sequence_hashes(data.view(np.int64), np.array([data.shape[1]], dtype=np.int64), data.dtype.kind == "f")
        if not np.array_equal(actual, expected):
            return False
    return True


def int64_ragged_array_hashes(values, offsets, selected):
    if not prepare_numeric_cell_hash_kernel():
        return None
    values = np.asarray(values)
    offsets = np.asarray(offsets)
    selected = np.asarray(selected)
    if (values.ndim != 1 or values.dtype != np.dtype("int64") or offsets.ndim != 1
            or offsets.dtype.kind not in "iu" or selected.ndim != 1 or selected.dtype.kind not in "iu"):
        raise ValueError("array identity requires int64 values and integer offsets and positions")
    if (not len(offsets) or offsets[0] != 0 or offsets[-1] != len(values)
            or np.any(offsets[1:] < offsets[:-1]) or np.any(selected < 0)
            or np.any(selected >= len(offsets) - 1)):
        raise ValueError("array identity offsets or selected positions are invalid")
    result = _ragged_hashes(values, offsets.astype(np.int64, copy=False), selected.astype(np.int64, copy=False))
    result.setflags(write=False)
    return result


@_compile
def _float_hex(buffer, cursor, bits):
    sign = bits >> np.uint64(63)
    exponent = int((bits >> np.uint64(52)) & np.uint64(2047))
    fraction = bits & np.uint64(0xFFFFFFFFFFFFF)
    if exponent == 2047 and fraction != 0:
        return _literal(buffer, cursor, b'nan')
    if sign:
        buffer[cursor] = 45
        cursor += 1
    if exponent == 2047:
        return _literal(buffer, cursor, b'inf')
    if exponent == 0 and fraction == 0:
        return _literal(buffer, cursor, b'0x0.0p+0')
    cursor = _literal(buffer, cursor, b'0x0.' if exponent == 0 else b'0x1.')
    digits = b'0123456789abcdef'
    for index in range(13):
        digit = int((fraction >> np.uint64(48 - index * 4)) & np.uint64(15))
        buffer[cursor] = digits[digit]
        cursor += 1
    buffer[cursor] = 112
    cursor += 1
    power = -1022 if exponent == 0 else exponent - 1023
    if power >= 0:
        buffer[cursor] = 43
        cursor += 1
    return _integer(buffer, cursor, power)


@_compile
def _sequence_hashes(bits, lengths, floats):
    result = np.empty(len(bits), dtype=np.uint64)
    buffer = np.empty(64 + bits.shape[1] * 56, dtype=np.uint8)
    for row in range(len(bits)):
        cursor = _literal(buffer, 0, b'{"kind":"sequence","value":[')
        for column in range(lengths[row]):
            if column:
                buffer[cursor] = 44
                cursor += 1
            if floats:
                cursor = _literal(buffer, cursor, b'{"kind":"float","value":"')
                cursor = _float_hex(buffer, cursor, np.uint64(bits[row, column]))
                cursor = _literal(buffer, cursor, b'"}')
            else:
                cursor = _literal(buffer, cursor, b'{"kind":"int","value":')
                cursor = _integer(buffer, cursor, bits[row, column])
                buffer[cursor] = 125
                cursor += 1
        cursor = _literal(buffer, cursor, b']}')
        result[row] = _hash_bytes(buffer, cursor)
    return result


def numeric_sequence_hashes(values, lengths):
    if not prepare_numeric_cell_hash_kernel():
        return None
    if (values.ndim != 2 or values.dtype not in (np.dtype("int64"), np.dtype("float64"))
            or lengths.shape != (len(values),) or lengths.dtype.kind not in "iu"
            or np.any(lengths < 0) or np.any(lengths > values.shape[1])):
        raise ValueError("numeric sequence identity requires int64/float64 rows and valid lengths")
    result = _sequence_hashes(values.view(np.int64), lengths.astype(np.int64, copy=False), values.dtype.kind == "f")
    result.setflags(write=False)
    return result
