"""Stable, non-raw identities used by real-stock exactness canaries."""

from __future__ import annotations

import hashlib
from functools import lru_cache
from itertools import chain
import json
import math
import struct
from typing import Mapping

import numpy as np
import pandas as pd

from .formal_numeric_hash import hash_array


EXACTNESS_IDENTITY_SCHEMA_VERSION = "formal-exactness-identity-v1"
_OBJECT_HASH_BLOCK_ROWS = 32768
_OBJECT_ARRAY_HASH_BYTES = 64 * 1024 * 1024


def frame_exactness_identity(frame: pd.DataFrame) -> dict[str, object]:
    """Hash ordered dataframe values and null masks without retaining raw rows."""

    if not isinstance(frame, pd.DataFrame):
        raise TypeError("frame exactness identity requires a pandas DataFrame")
    return frame_exactness_identities(frame, {"frame": tuple(frame.columns)})["frame"]


@lru_cache(maxsize=1024)
def _scalar_cell_hash(value):
    normalized = np.array([_canonical_cell(value)], dtype=object)
    return hash_array(normalized)[0]


def _update_constant_values(digest, value, rows):
    if rows:
        block = np.full(min(rows, _OBJECT_HASH_BLOCK_ROWS), _scalar_cell_hash(value), dtype="<u8")
        data = memoryview(block).cast("B")
        repeats, remainder = divmod(rows, len(block))
        for _ in range(repeats):
            digest.update(data)
        digest.update(data[:remainder * 8])


def primitive_arrow_exactness_identity(table, *, stock_code_string=False, numeric_hash=None,
                                     leading_strings: Mapping[str, str] | None = None,
                                     stock_code: str | None = None) -> dict[str, object] | None:
    """Compute the ordered v1 identity for Arrow's primitive audit columns."""
    import pyarrow as pa
    import pyarrow.compute as pc

    if numeric_hash is None:
        numeric_hash = hash_array
    table_columns = table.column_names
    columns = [*leading_strings, *table_columns] if leading_strings else table_columns
    if len(set(columns)) != len(columns) or table.schema.metadata:
        return None
    if stock_code_string and ("code" not in table_columns or table["code"].type != pa.string()):
        return None
    numeric_types = {pa.int32(): "int32", pa.int64(): "int64", pa.float64(): "float64",
                     pa.timestamp("ns"): "datetime64[ns]"}
    string_dtype, string_missing = _arrow_string_contract(pd.options.future.infer_string)
    code_dtype = pd.StringDtype() if stock_code_string else None
    header = json.dumps(columns, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    values_digest, null_digest = hashlib.sha256(header), hashlib.sha256(header)
    dtypes = {}
    if leading_strings:
        rows = len(table)
        for label, value in leading_strings.items():
            if not isinstance(label, str) or not isinstance(value, str):
                raise TypeError("leading audit columns require string labels and values")
            key = label.encode("utf-8") + b"\0"
            dtypes[label] = string_dtype
            values_digest.update(key + string_dtype.encode("utf-8") + b"\0")
            _update_constant_values(values_digest, value, rows)
            null_digest.update(key + bytes((rows + 7) // 8))
    for label, array in zip(table_columns, table.columns, strict=True):
        kind = array.type
        is_stock_code = stock_code_string and label == "code"
        if kind == pa.string():
            dtype = str(code_dtype) if is_stock_code else string_dtype
        else:
            dtype = numeric_types.get(kind)
            if dtype is None or (pa.types.is_integer(kind) and array.null_count):
                return None
        values_digest.update(label.encode("utf-8") + b"\0" + dtype.encode("utf-8") + b"\0")
        dtypes[label] = dtype
        null_key = label.encode("utf-8") + b"\0"
        if (is_stock_code and stock_code is not None and array.null_count == 0
                and (len(array) == 0 or pc.all(pc.equal(array, stock_code)).as_py() is True)):
            _update_constant_values(values_digest, stock_code, len(array))
            null_digest.update(null_key + bytes((len(array) + 7) // 8))
            continue
        nulls = None if pa.types.is_integer(kind) else np.empty(len(array), dtype=np.bool_)
        offset = 0
        for chunk in array.chunks:
            positions = slice(offset, offset + len(chunk))
            if kind == pa.string():
                encoded = pc.dictionary_encode(chunk, null_encoding="encode")
                missing_value = code_dtype.na_value if is_stock_code else string_missing
                dictionary = np.array([_scalar_cell_hash(missing_value if value is None else value)
                                       for value in encoded.dictionary.to_pylist()], dtype=np.uint64)
                hashes = dictionary[encoded.indices.to_numpy()]
                nulls[positions] = chunk.is_null().to_numpy(zero_copy_only=False)
            else:
                values = chunk.to_numpy(zero_copy_only=False)
                hashes = numeric_hash(values)
                if pa.types.is_floating(kind):
                    nulls[positions] = np.isnan(values)
                elif pa.types.is_timestamp(kind):
                    nulls[positions] = np.isnat(values)
            values_digest.update(hashes.astype("<u8", copy=False))
            offset += len(chunk)
        mask = bytes((len(array) + 7) // 8) if nulls is None else np.packbits(nulls, bitorder="little").tobytes()
        null_digest.update(null_key + mask)
    return {"schema_version": EXACTNESS_IDENTITY_SCHEMA_VERSION,
            "rows": len(table), "columns": columns, "dtypes": dtypes,
            "values_sha256": values_digest.hexdigest(), "null_mask_sha256": null_digest.hexdigest()}


def raw_stock_arrow_identity(table, *, numeric_hash=None, stock_code=None) -> dict[str, object] | None:
    """Hash owned raw stock buffers with the signed stock-page dtype contract."""
    return primitive_arrow_exactness_identity(table, stock_code_string=True, numeric_hash=numeric_hash, stock_code=stock_code)


def frame_input_identities(frame: pd.DataFrame) -> dict[str, dict]:
    """Retain ordered diagnostics and a dtype-preserving raw-row multiset identity."""
    if not isinstance(frame, pd.DataFrame) or not frame.columns.is_unique:
        raise ValueError('input identities require a dataframe with unique columns')
    if frame.attrs:
        frame = pd.DataFrame(frame, copy=False)
    hashes = {column: hash_array(_hashable_series(frame[column])._values).astype('<u8', copy=False)
        for column in frame.columns}
    ordered = frame_exactness_identities(frame, {'frame': tuple(frame.columns)}, _column_hashes=hashes)['frame']
    keys = [hashes[column] for column in frame.columns]
    positions = np.lexsort(tuple(reversed(keys))) if keys else np.arange(len(frame))
    header = json.dumps([str(c) for c in frame.columns], ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    values, nulls = hashlib.sha256(header), hashlib.sha256(header)
    for column in frame.columns:
        label = str(column).encode('utf-8')
        values.update(label + b'\0' + str(frame[column].dtype).encode('utf-8') + b'\0')
        values.update(hashes[column][positions].tobytes())
        nulls.update(label + b'\0' + np.packbits(_column_null_mask(frame[column])[positions], bitorder='little').tobytes())
    multiset = dict(schema_version='formal-input-row-multiset-v1', rows=len(frame),
        columns=ordered['columns'], dtypes=ordered['dtypes'], values_sha256=values.hexdigest(),
        null_mask_sha256=nulls.hexdigest())
    return dict(ordered=ordered, multiset=multiset)


def frame_exactness_identities(frame: pd.DataFrame, projections: Mapping, *, row_positions: Mapping | None = None,
        _column_hashes=None) -> dict:
    """Compute ordered column projections, optionally over bounded contiguous row slices."""
    if not isinstance(frame, pd.DataFrame) or not frame.columns.is_unique:
        raise ValueError("exactness projections require a dataframe with unique columns")
    # 身份只读取列值；内部视图不传播可能很大的回放属性，源表保持原样。
    if frame.attrs:
        frame = pd.DataFrame(frame, copy=False)
    states = {}
    positions_by_name = {} if row_positions is None else dict(row_positions)
    if positions_by_name.keys() - projections.keys():
        raise ValueError("exactness row projection must name an existing column projection")
    consumers = {column: [] for column in frame.columns}
    for name, selected in projections.items():
        selected = tuple(selected)
        if len(set(selected)) != len(selected) or tuple(c for c in frame.columns if c in selected) != selected:
            raise ValueError("exactness projection must preserve existing column order")
        columns = [str(column) for column in selected]
        header = json.dumps(columns, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        positions = positions_by_name.get(name)
        rows = len(frame)
        if isinstance(positions, slice):
            lower, upper = positions.start, positions.stop
            if (type(lower) is not int or type(upper) is not int or not 0 <= lower <= upper <= rows
                    or positions.step not in (None, 1)):
                raise ValueError("exactness row slice must contain explicit increasing bounds and a unit step")
            rows = upper - lower
        elif positions is not None:
            positions = np.asarray(positions)
            if (positions.ndim != 1 or positions.dtype.kind not in "iu"
                or (len(positions) and (positions[0] < 0 or positions[-1] >= len(frame)
                    or np.any(positions[1:] <= positions[:-1])))):
                raise ValueError("exactness row positions must be strictly increasing valid integers")
            rows = len(positions)
        state = (hashlib.sha256(header), hashlib.sha256(header), columns, {}, positions, rows)
        states[name] = state
        for column in selected:
            consumers[column].append(state)
    for column in frame.columns:
        targets = consumers[column]
        if not targets:
            continue
        label = str(column)
        series = frame[column]
        dtype = str(series.dtype)
        if _arrow_int64_list(series) is not None:
            dtype = "object"
        elif _arrow_string(series):
            dtype = _arrow_string_contract(pd.options.future.infer_string)[0]
        header = label.encode("utf-8") + b"\0" + dtype.encode("utf-8") + b"\0"
        for values_digest, _, _, dtypes, _, _ in targets:
            dtypes[label] = dtype
            values_digest.update(header)
        object_values = _arrow_string(series) or dtype == "object" or pd.api.types.is_string_dtype(series.dtype)
        block_rows = _OBJECT_HASH_BLOCK_ROWS if object_values else max(1, len(series))
        for start in range(0, len(series), block_rows):
            hashes = None if _column_hashes is None or column not in _column_hashes else _column_hashes[column][start:start+block_rows]
            if hashes is None and not object_values:
                hashes = hash_array(series._values)
            if hashes is None:
                block = series if start == 0 and len(series) <= block_rows else series.iloc[start:start+block_rows]
                hashes = _int64_array_column_hashes(block) if object_values else None
                if hashes is None and object_values:
                    from .formal_exactness_native import native_numeric_sequence_column_hashes
                    hashes = native_numeric_sequence_column_hashes(block)
                if hashes is None and object_values:
                    hashes = _plain_numeric_sequence_column_hashes(block)
                if hashes is None and object_values:
                    from .formal_exactness_native import native_object_column_hashes
                    hashes = native_object_column_hashes(block)
                if hashes is None:
                    normalized = _hashable_series(block)
                    hashes = hash_array(normalized._values)
                    del normalized
            hashes = hashes.astype("<u8", copy=False)
            # Per-cell hashes are independent of block boundaries; only the
            # bounded canonical strings remain live while updating the v1 digest.
            payload = hashes if hashes.flags.c_contiguous else hashes.tobytes()
            for values_digest, _, _, _, positions, _ in targets:
                if positions is None:
                    values_digest.update(payload)
                elif isinstance(positions, slice):
                    lower = max(positions.start - start, 0)
                    upper = min(positions.stop - start, len(hashes))
                    if lower < upper:
                        selected = hashes[lower:upper]
                        values_digest.update(selected if selected.flags.c_contiguous else selected.tobytes())
                        del selected
                else:
                    left, right = np.searchsorted(positions, (start, start + len(hashes)))
                    values_digest.update(hashes[positions[left:right] - start].tobytes())
            del hashes, payload
        nulls = _column_null_mask(series)
        for _, null_digest, _, _, positions, _ in targets:
            selected_nulls = nulls if positions is None else nulls[positions]
            null_digest.update(label.encode("utf-8") + b"\0"
                + np.packbits(selected_nulls, bitorder="little").tobytes())
    return {name: {
        "schema_version": EXACTNESS_IDENTITY_SCHEMA_VERSION,
        "rows": rows,
        "columns": columns,
        "dtypes": dtypes,
        "values_sha256": values_digest.hexdigest(),
        "null_mask_sha256": null_digest.hexdigest(),
    } for name, (values_digest, null_digest, columns, dtypes, _, rows) in states.items()}


def _column_null_mask(series: pd.Series) -> np.ndarray:
    return np.asarray(pd.isna(series._values), dtype=np.uint8)


def canonical_table_frame(table, *, arrow_int64_lists=False, arrow_strings=False, use_threads=True):
    """Keep native buffers while retaining the v1 pandas object value contract."""
    if not (arrow_int64_lists or arrow_strings):
        return table.to_pandas(use_threads=use_threads)
    import pyarrow as pa
    # Pandas metadata can declare a StringDtype or category. Preserve those
    # declared types; raw audit tables use the canonical object string contract.
    native_strings = arrow_strings and b"pandas" not in (table.schema.metadata or {})
    def mapper(dtype):
        if arrow_int64_lists and pa.types.is_list(dtype) and pa.types.is_int64(dtype.value_type):
            return pd.ArrowDtype(dtype)
        if native_strings and _is_arrow_string_type(dtype):
            return pd.ArrowDtype(dtype)
        return None
    return table.to_pandas(types_mapper=mapper, use_threads=use_threads)


def _is_arrow_string_type(dtype):
    import pyarrow as pa
    if pa.types.is_dictionary(dtype):
        dtype = dtype.value_type
    return pa.types.is_string(dtype) or pa.types.is_large_string(dtype)


def _arrow_string(series):
    return isinstance(series.dtype, pd.ArrowDtype) and _is_arrow_string_type(series.dtype.pyarrow_dtype)


@lru_cache(maxsize=2)
def _arrow_string_contract(infer_string):
    """Use the installed pandas reader's dtype and missing scalar for v1."""
    import pyarrow as pa
    canonical = pa.array([None], type=pa.string()).to_pandas()
    return str(canonical.dtype), canonical.iloc[0]


def _arrow_int64_list(series):
    if not isinstance(series.dtype, pd.ArrowDtype):
        return None
    import pyarrow as pa
    dtype = series.dtype.pyarrow_dtype
    return series.array.__arrow_array__() if pa.types.is_list(dtype) and pa.types.is_int64(dtype.value_type) else None


def table_exactness_identities(table, projections: Mapping, *, column_hashes=None,
        arrow_int64_lists=False, arrow_strings=False):
    """Return the canonical pandas view and v1 identities of the same Arrow buffers."""
    canonical = canonical_table_frame(table, arrow_int64_lists=arrow_int64_lists, arrow_strings=arrow_strings)
    if column_hashes is not None:
        for name, values in column_hashes.items():
            if (name not in table.column_names or not isinstance(values, np.ndarray)
                or values.shape != (len(table),) or values.dtype != np.dtype("uint64")):
                raise ValueError("owned canonical column hashes differ from the Arrow column axis")
    return canonical, frame_exactness_identities(canonical, projections, _column_hashes=column_hashes)


def numeric_sequence_column_hashes(values: np.ndarray, lengths: np.ndarray) -> np.ndarray:
    """Hash native depth prefixes as the exact v1 Python-list cell values."""
    from .formal_numeric_cell_hash import numeric_sequence_hashes
    if (values.ndim != 2 or values.dtype not in (np.dtype("int64"), np.dtype("float64"))
        or lengths.shape != (len(values),) or lengths.dtype.kind not in "iu"
        or np.any(lengths < 0) or np.any(lengths > values.shape[1])):
        raise ValueError("numeric sequence hashes require int64/float64 rows and valid lengths")
    result = np.empty(len(values), dtype=np.uint64)
    width = values.shape[1]
    token_type = "d" if values.dtype.kind == "f" else "q"
    for start in range(0, len(values), _OBJECT_HASH_BLOCK_ROWS):
        block = values[start:start + _OBJECT_HASH_BLOCK_ROWS]
        counts = lengths[start:start + len(block)]
        # Include length and erase unused cells before grouping fixed-width bytes.
        # This preserves numeric bits while ignoring replay-buffer padding.
        records = np.zeros((len(block), width + 1), dtype="<i8")
        records[:, 0] = counts
        payload = block.astype("<f8" if token_type == "d" else "<i8", copy=False).view("<i8")
        records[:, 1:] = np.where(np.arange(width)[None, :] < counts[:, None], payload, 0)
        record_bytes = records.dtype.itemsize * records.shape[1]
        codes, unique = pd.factorize(records.view("S" + str(record_bytes)).reshape(-1), sort=False)
        unique_records = np.frombuffer(unique.tobytes(), dtype="<i8").reshape(-1, width + 1)
        native = numeric_sequence_hashes(unique_records[:, 1:].view("<f8" if token_type == "d" else "<i8"),
            unique_records[:, 0])
        if native is not None:
            result[start:start + len(block)] = native[codes]
            continue
        tokens = []
        for item in unique:
            raw = bytes(item).ljust(record_bytes, b"\0")
            count = int.from_bytes(raw[:8], "little", signed=True)
            tokens.append(_canonical_empty_sequence() if count == 0 else
                _canonical_numeric_sequence(token_type, raw[8:8 + count * 8]))
        result[start:start + len(block)] = hash_array(np.asarray(tokens, dtype=object))[codes]
    result.setflags(write=False)
    return result


def identities_sha256(values: Mapping[str, object]) -> str:
    """Hash a mapping of already non-raw identities in stable key order."""

    encoded = json.dumps(
        values,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def constant_string_column_hashes(value: str, rows: int) -> np.ndarray:
    """Broadcast the v1 hash for a string column constructed as a constant."""
    if type(value) is not str or rows < 0:
        raise ValueError("constant string hashes require a string and nonnegative row count")
    scalar = hash_array(np.asarray([_canonical_cell(value)], dtype=object))
    return np.broadcast_to(scalar, (rows,))


def empty_sequence_column_hashes(rows: int) -> np.ndarray:
    """Broadcast the v1 hash for a column constructed from empty sequences."""
    if type(rows) is not int or rows < 0:
        raise ValueError("empty sequence hashes require a nonnegative integer row count")
    scalar = hash_array(np.asarray([_canonical_empty_sequence()], dtype=object))
    return np.broadcast_to(scalar, (rows,))


def dictionary_string_column_hashes(values, codes: np.ndarray) -> np.ndarray:
    """Hash a string column constructed from an owned dictionary and integer codes."""
    values = tuple(values)
    codes = np.asarray(codes)
    if (any(type(value) is not str for value in values) or codes.ndim != 1
            or codes.dtype.kind not in "iu" or np.any(codes < 0) or np.any(codes >= len(values))):
        raise ValueError("dictionary string hashes require string tokens and valid integer codes")
    dictionary = hash_array(np.asarray([_canonical_cell(value) for value in values], dtype=object))
    result = dictionary[codes]
    result.setflags(write=False)
    return result


def _hashable_series(series: pd.Series) -> pd.Series:
    arrow = _arrow_int64_list(series)
    if arrow is not None:
        return _hashable_series(pd.Series(arrow.to_pandas(), index=series.index, name=series.name))
    if not (
        _arrow_string(series)
        or pd.api.types.is_object_dtype(series.dtype)
        or pd.api.types.is_string_dtype(series.dtype)
    ):
        return series
    native_strings = (_arrow_string(series) or
        isinstance(series.dtype, pd.StringDtype) and series.dtype.storage == "pyarrow")
    raw = None if native_strings else series.to_numpy(dtype=object, copy=False)
    if native_strings or (pd.api.types.infer_dtype(series, skipna=True) == "string"
        and set(map(type, raw)).issubset((str, type(None), type(pd.NA), float))):
        codes, values = pd.factorize(series, sort=False)
        dictionary = [_canonical_cell(value) for value in values]
        # pandas groups all missing sentinels together; the v1 value identity
        # distinguishes floating NaN from None/pd.NA, so encode them separately.
        missing = codes < 0
        if missing.any():
            if native_strings:
                codes[missing] = len(dictionary)
                missing_scalar = (_arrow_string_contract(pd.options.future.infer_string)[1]
                    if _arrow_string(series) else series.dtype.na_value)
                dictionary.append(_canonical_cell(missing_scalar))
            else:
                missing_codes, missing_values = pd.factorize(
                    np.asarray([_canonical_cell(value) for value in raw[missing]], dtype=object), sort=False)
                codes[missing] = missing_codes + len(dictionary)
                dictionary.extend(missing_values)
        # 分类哈希只编码唯一 token，再按行恢复原 v1 哈希；空值也有显式 token。
        normalized = pd.Categorical.from_codes(codes, categories=dictionary)
        return pd.Series(normalized, index=series.index, name=series.name)
    numeric_sequences = _hashable_numeric_sequences(raw, series)
    if numeric_sequences is not None:
        return numeric_sequences
    return series.map(_canonical_cell)


def _int64_array_column_hashes(series):
    arrow = _arrow_int64_list(series)
    if arrow is not None:
        from .formal_numeric_cell_hash import int64_ragged_array_hashes
        array = arrow.combine_chunks()
        if array.null_count or array.values.null_count:
            return None
        offsets = array.offsets.to_numpy()
        start, stop = int(offsets[0]), int(offsets[-1])
        return int64_ragged_array_hashes(array.values.to_numpy()[start:stop], offsets - start,
            np.arange(len(array), dtype=np.int64))
    if not len(series) or not isinstance(series.iloc[0], np.ndarray):
        return None
    from .formal_numeric_cell_hash import int64_ragged_array_hashes, prepare_numeric_cell_hash_kernel
    if not prepare_numeric_cell_hash_kernel():
        return None
    arrays = series.to_numpy(dtype=object, copy=False)
    lengths = np.empty(len(arrays), dtype=np.int64)
    total = 0
    for position, value in enumerate(arrays):
        if (not isinstance(value, np.ndarray) or value.ndim != 1 or value.dtype != np.dtype("int64")
                or value.size > 262144):
            return None
        total += value.nbytes
        if total > _OBJECT_ARRAY_HASH_BYTES:
            return None
        lengths[position] = value.size
    offsets = np.r_[np.int64(0), np.cumsum(lengths)]
    values = np.concatenate(arrays)
    return int64_ragged_array_hashes(values, offsets, np.arange(len(arrays), dtype=np.int64))


def _plain_numeric_sequence_column_hashes(series):
    if (not len(series) or len(series) > _OBJECT_HASH_BLOCK_ROWS
            or type(series.iloc[0]) not in (list, tuple)):
        return None
    raw = series.to_numpy(dtype=object, copy=False)
    if not set(map(type, raw)).issubset((list, tuple)):
        return None
    lengths = np.fromiter(map(len, raw), dtype=np.int64, count=len(raw))
    width = int(lengths.max())
    if width > 20:
        return None
    item_types = set(map(type, chain.from_iterable(raw)))
    if not item_types.issubset((int,)) and not item_types.issubset((float,)):
        return None
    dtype = np.float64 if item_types == {float} else np.int64
    try:
        flat = np.fromiter(chain.from_iterable(raw), dtype=dtype, count=int(lengths.sum()))
    except (OverflowError, TypeError, ValueError):
        return None
    if np.all(lengths == width):
        values = flat.reshape(len(raw), width)
    else:
        values = np.zeros((len(raw), width), dtype=dtype)
        rows = np.repeat(np.arange(len(raw), dtype=np.intp), lengths)
        columns = np.arange(len(flat), dtype=np.intp) - np.repeat(np.r_[0, lengths.cumsum()[:-1]], lengths)
        values[rows, columns] = flat
        del rows, columns, flat
    return numeric_sequence_column_hashes(values, lengths)


def _hashable_numeric_sequences(raw, series):
    keys = []
    for value in raw:
        if not isinstance(value, (list, tuple)) or len(value) > 20:
            return None
        if not value:
            keys.append(b"e")
            continue
        item_type = type(value[0])
        if item_type not in (int, float) or any(type(item) is not item_type for item in value):
            return None
        token_type = "d" if item_type is float else "q"
        try:
            keys.append(token_type.encode() + struct.pack("<" + token_type * len(value), *value))
        except (OverflowError, struct.error):
            return None
    # 先在短数值字节上去重，避免每个盘口快照都生成完整 JSON token。
    codes, unique = pd.factorize(np.asarray(keys, dtype=object), sort=False)
    tokens = [_canonical_empty_sequence() if key == b"e" else
        _canonical_numeric_sequence(chr(key[0]), key[1:]) for key in unique]
    # 不同 NaN 位型具有相同的 v1 token，字典还需按逻辑值合并。
    token_codes, dictionary = pd.factorize(np.asarray(tokens, dtype=object), sort=False)
    normalized = pd.Categorical.from_codes(token_codes[codes], categories=dictionary)
    return pd.Series(normalized, index=series.index, name=series.name)


def _canonical_cell(value: object) -> str:
    if value is None or value is pd.NA:
        return '{"kind":"null"}'
    kind = type(value)
    if kind is int:
        return '{"kind":"int","value":' + str(value) + '}'
    if kind is float:
        number = value
        rendered = ('nan' if math.isnan(number) else 'inf' if number == math.inf
            else '-inf' if number == -math.inf else number.hex())
        return '{"kind":"float","value":"' + rendered + '"}'
    if kind is str and len(value) <= 4096:
        return _canonical_string(value)
    if kind is dict:
        plan = _canonical_mapping_plan(tuple(value))
        if plan is not None:
            return '{"kind":"mapping","value":{' + ','.join(
                prefix + _canonical_cell(value[key]) for key, prefix in plan) + '}}'
    if isinstance(value, (list, tuple)):
        return ('{"kind":"sequence","value":[' + ','.join(map(_canonical_cell, value)) + ']}'
            if value else _canonical_empty_sequence())
    if isinstance(value, (np.bool_, bool)):
        return '{"kind":"bool","value":' + ('true' if value else 'false') + '}'
    if isinstance(value, (np.integer, int)):
        return _canonical_cell(int(value))
    if isinstance(value, (np.floating, float)):
        return _canonical_cell(float(value))
    if isinstance(value, (pd.Timestamp, np.datetime64)):
        timestamp = pd.Timestamp(value)
        if pd.isna(timestamp):
            return '{"kind":"timestamp","value":"nat"}'
        return '{"kind":"timestamp","value":' + str(timestamp.value) + '}'
    if isinstance(value, np.ndarray) and value.size == 0:
        return _canonical_empty_array(str(value.dtype), tuple(value.shape))
    if isinstance(value, np.ndarray) and value.dtype.kind in "iubf" and value.size <= 20:
        return _canonical_small_numeric_array(value.dtype.str, value.shape, value.tobytes())
    return json.dumps(
        _canonical_value(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


@lru_cache(maxsize=1024)
def _canonical_key(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


@lru_cache(maxsize=256)
def _canonical_mapping_plan(keys):
    if not all(type(key) is str for key in keys):
        return None
    return tuple((key, _canonical_key(key) + ':') for key in sorted(keys))


@lru_cache(maxsize=1024)
def _canonical_string(value: str) -> str:
    return json.dumps({"kind": "str", "value": value}, ensure_ascii=False,
        sort_keys=True, separators=(",", ":"))


@lru_cache(maxsize=1)
def _canonical_empty_sequence() -> str:
    return json.dumps({"kind": "sequence", "value": []}, ensure_ascii=False,
        sort_keys=True, separators=(",", ":"))


@lru_cache(maxsize=8192)
def _canonical_numeric_sequence(token_type: str, payload: bytes) -> str:
    # 内容字节保留符号零和数值类型；缓存不持有可变盘口列表。
    values = struct.unpack("<" + token_type * (len(payload) // 8), payload)
    return '{"kind":"sequence","value":[' + ','.join(map(_canonical_cell, values)) + ']}'


@lru_cache(maxsize=32)
def _canonical_empty_array(dtype, shape) -> str:
    return json.dumps({"kind": "array", "dtype": dtype, "shape": list(shape), "value": []},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@lru_cache(maxsize=32768)
def _canonical_small_numeric_array(dtype, shape, values) -> str:
    array = np.frombuffer(values, dtype=np.dtype(dtype))
    if array.dtype.kind == "f":
        rendered = []
        numbers = array.tolist() if array.dtype.itemsize <= 8 else map(float, array)
        for number in numbers:
            value = ("nan" if math.isnan(number) else "inf" if number == math.inf
                else "-inf" if number == -math.inf else number.hex())
            rendered.append('{"kind":"float","value":"' + value + '"}')
    elif array.dtype.kind == "b":
        rendered = ['{"kind":"bool","value":' + ("true" if item else "false") + '}' for item in array.tolist()]
    else:
        rendered = ['{"kind":"int","value":' + str(item) + '}' for item in array.tolist()]
    # Numeric tokens cannot contain JSON escapes; key order follows the v1 encoder.
    return _canonical_array_prefix(str(array.dtype), shape) + ','.join(rendered) + ']}'


@lru_cache(maxsize=128)
def _canonical_array_prefix(dtype, shape):
    return ('{"dtype":' + json.dumps(dtype) + ',"kind":"array","shape":'
        + json.dumps(list(shape), separators=(",", ":")) + ',"value":[')


def _canonical_value(value: object) -> object:
    if value is None or value is pd.NA:
        return {"kind": "null"}
    if isinstance(value, (np.bool_, bool)):
        return {"kind": "bool", "value": bool(value)}
    if isinstance(value, (np.integer, int)):
        return {"kind": "int", "value": int(value)}
    if isinstance(value, (np.floating, float)):
        number = float(value)
        if math.isnan(number):
            rendered = "nan"
        elif math.isinf(number):
            rendered = "inf" if number > 0 else "-inf"
        else:
            rendered = number.hex()
        return {"kind": "float", "value": rendered}
    if isinstance(value, (pd.Timestamp, np.datetime64)):
        timestamp = pd.Timestamp(value)
        return {
            "kind": "timestamp",
            "value": "nat" if pd.isna(timestamp) else int(timestamp.value),
        }
    if isinstance(value, Mapping):
        return {
            "kind": "mapping",
            "value": {
                str(key): _canonical_value(item)
                for key, item in sorted(
                    value.items(), key=lambda pair: str(pair[0])
                )
            },
        }
    if isinstance(value, (list, tuple)):
        return {
            "kind": "sequence",
            "value": [_canonical_value(item) for item in value],
        }
    if isinstance(value, np.ndarray):
        return {
            "kind": "array",
            "dtype": str(value.dtype),
            "shape": list(value.shape),
            "value": [_canonical_value(item) for item in value.reshape(-1)],
        }
    if isinstance(value, bytes):
        return {"kind": "bytes", "value": value.hex()}
    return {"kind": type(value).__name__, "value": str(value)}
