"""从账本回放的数值列编码完整子事件身份，保留 v1 JSON 类型和字段顺序。"""

from functools import lru_cache

import numpy as np

from .formal_numeric_cell_hash import _hash_bytes, _integer, _literal, prepare_numeric_cell_hash_kernel
from .formal_numeric_hash import _compile, njit


_MAX_CELL_BUFFER_BYTES = 64 * 1024 * 1024
_TRADE_FIELDS = (
    "counterparty_order_id", "formal_aggressor_determined", "formal_aggressor_order_id",
    "formal_aggressor_reason", "formal_aggressor_side", "price_tick", "qty",
    "remaining_after", "remaining_before", "seq", "side_role", "ts",
    "vendor_aggressor_side_raw", "vendor_agrees_formal",
)
_CANCEL_FIELDS = ("qty", "remaining_after", "remaining_before", "seq", "ts", "vendor_cancel_side_raw")


@_compile
def _copy_token(buffer, cursor, tokens, offsets, code):
    for pos in range(offsets[code], offsets[code + 1]):
        buffer[cursor] = tokens[pos]
        cursor += 1
    return cursor


@_compile
def _child_hashes(data, offsets, kinds, keys, key_offsets, tokens, token_offsets, capacity):
    result = np.empty(len(offsets) - 1, dtype=np.uint64)
    buffer = np.empty(capacity, dtype=np.uint8)
    for row in range(len(result)):
        cursor = _literal(buffer, 0, b'{"kind":"sequence","value":[')
        for pos in range(offsets[row], offsets[row + 1]):
            if pos != offsets[row]:
                buffer[cursor] = 44
                cursor += 1
            cursor = _literal(buffer, cursor, b'{"kind":"mapping","value":{')
            for field in range(len(kinds)):
                if field:
                    buffer[cursor] = 44
                    cursor += 1
                cursor = _copy_token(buffer, cursor, keys, key_offsets, field)
                value, kind = data[pos, field], kinds[field]
                if kind == 3:
                    cursor = _copy_token(buffer, cursor, tokens, token_offsets, value)
                    continue
                if kind == 2:
                    cursor = _literal(buffer, cursor, b'{"kind":"bool","value":true}' if value else b'{"kind":"bool","value":false}')
                    continue
                if kind == 4 and value == 0:
                    cursor = _literal(buffer, cursor, b'{"kind":"null"}')
                    continue
                if kind == 1:
                    if value == np.iinfo(np.int64).min:
                        cursor = _literal(buffer, cursor, b'{"kind":"NaTType","value":"NaT"}')
                        continue
                    cursor = _literal(buffer, cursor, b'{"kind":"timestamp","value":')
                else:
                    cursor = _literal(buffer, cursor, b'{"kind":"int","value":')
                cursor = _integer(buffer, cursor, value)
                buffer[cursor] = 125
                cursor += 1
            cursor = _literal(buffer, cursor, b'}}')
        cursor = _literal(buffer, cursor, b']}')
        result[row] = _hash_bytes(buffer, cursor)
    return result


def _pack(tokens):
    offsets = np.r_[np.int64(0), np.cumsum([len(token) for token in tokens], dtype=np.int64)]
    return np.frombuffer(b"".join(tokens), dtype=np.uint8), offsets


@lru_cache(maxsize=1)
def prepare_lifecycle_identity_kernel():
    if njit is None or not prepare_numeric_cell_hash_kernel():
        return False
    from numba import types
    integer = types.Array(types.int64, 1, "A", readonly=True)
    matrix = types.Array(types.int64, 2, "A", readonly=True)
    byte = types.Array(types.uint8, 1, "A", readonly=True)
    _child_hashes.compile((matrix, integer, integer, byte, integer, byte, integer, types.int64))
    _child_hashes.disable_compile()
    return True


def _column_hashes(data, offsets, fields, kinds, token_values):
    import json
    keys, key_offsets = _pack([json.dumps(name).encode("ascii") + b":" for name in fields])
    tokens, token_offsets = _pack(token_values)
    # 每个数字 token 至多 96 字节；字符串使用完整 UTF-8 token 的真实上界。
    width = len(keys) + 32 + len(fields) * (1 + max(96, int(np.diff(token_offsets).max(initial=0))))
    capacity = 64 + int(np.diff(offsets).max(initial=0)) * width
    if capacity > _MAX_CELL_BUFFER_BYTES:
        return None
    result = _child_hashes(data, offsets, np.array(kinds, dtype=np.int64), keys, key_offsets,
        tokens, token_offsets, capacity)
    result.flags.writeable = False
    return result


def lifecycle_child_hashes(*, selected, ids, side, seq, timestamp_ns, quantities, prices,
        trade_pos, cancel_pos, bid, ask, owner, before, after, reasons, aggressors,
        vendor_trade, vendor_cancel, reason_names):
    """Hash exactly the child lists constructed by the proven clean-ledger replay."""
    if not prepare_lifecycle_identity_kernel():
        return {}
    from .formal_exactness import _canonical_cell
    target = np.full(len(ids), -1, dtype=np.int64)
    target[selected] = np.arange(len(selected), dtype=np.int64)
    dictionary, token_values = {}, []

    def token(value):
        if value not in dictionary:
            dictionary[value] = len(token_values)
            token_values.append(_canonical_cell(value).encode("utf-8"))
        return dictionary[value]

    def grouped(owners):
        kept = np.flatnonzero(target[owners] >= 0)
        kept = kept[np.argsort(target[owners[kept]], kind="stable")]
        counts = np.bincount(target[owners[kept]], minlength=len(selected))
        return kept, np.r_[np.int64(0), np.cumsum(counts, dtype=np.int64)]

    # 顺序与原回放的 event -> bid/ask 循环一致，包括两腿属于同一订单的情况。
    positions = np.repeat(trade_pos, 2)
    roles = np.tile(np.array([0, 1], dtype=np.int64), len(trade_pos))
    owners = np.column_stack((bid[trade_pos], ask[trade_pos])).reshape(-1)
    kept, offsets = grouped(owners)
    pos, role = positions[kept], roles[kept]
    candidate = aggressors[pos]
    determined = candidate >= 0
    safe = np.maximum(candidate, 0)
    data = np.empty((len(pos), len(_TRADE_FIELDS)), dtype=np.int64)
    data[:, 0] = ids[np.where(role == 0, ask[pos], bid[pos])]
    data[:, 1] = determined
    data[:, 2] = np.where(determined, ids[safe], 0)
    reason_codes = np.array([token(value) for value in reason_names], dtype=np.int64)
    data[:, 3] = reason_codes[reasons[pos]]
    side_codes = np.array([token(str(value)) for value in side], dtype=np.int64)
    data[:, 4] = np.where(determined, side_codes[safe], token(""))
    data[:, 5], data[:, 6] = prices[pos], quantities[pos]
    data[:, 7], data[:, 8], data[:, 9] = after[pos, role], before[pos, role], seq[pos]
    data[:, 10] = np.where(role == 0, token("bid"), token("ask"))
    data[:, 11] = timestamp_ns[pos]
    vendor_codes = np.array([token(value) for value in vendor_trade], dtype=np.int64)
    data[:, 12] = vendor_codes[kept // 2]
    vendor = np.asarray(vendor_trade, dtype=object)[kept // 2]
    agreement = np.full(len(pos), token("vendor_missing"), dtype=np.int64)
    agreement[vendor == "N"] = token("vendor_n")
    known = (vendor == "B") | (vendor == "S")
    agreement[known & ~determined] = token("formal_undetermined")
    agrees = vendor == side[safe]
    agreement[known & determined & agrees] = token("agree")
    agreement[known & determined & ~agrees] = token("disagree")
    data[:, 13] = agreement
    result = {}
    hashes = _column_hashes(data, offsets, _TRADE_FIELDS, (0, 2, 4, 3, 3, 0, 0, 0, 0, 0, 3, 1, 3, 3), token_values)
    if hashes is not None:
        result["trade_events"] = hashes
    kept, offsets = grouped(owner[cancel_pos])
    pos = cancel_pos[kept]
    data = np.empty((len(pos), len(_CANCEL_FIELDS)), dtype=np.int64)
    data[:, 0], data[:, 1], data[:, 2] = quantities[pos], after[pos, 0], before[pos, 0]
    data[:, 3], data[:, 4] = seq[pos], timestamp_ns[pos]
    vendor_codes = np.array([token(value) for value in vendor_cancel], dtype=np.int64)
    data[:, 5] = vendor_codes[kept]
    hashes = _column_hashes(data, offsets, _CANCEL_FIELDS, (0, 0, 0, 0, 1, 3), token_values)
    if hashes is not None:
        result["cancel_events"] = hashes
    return result
