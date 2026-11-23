"""Merge exact public price-level changes with ordered pre-state requests."""
import ctypes as ct
from functools import lru_cache
import json
from pathlib import Path

import numpy as np

from .formal_array_native import _sha
from .formal_pair_native import FROZEN_FLAGS


SOURCE = Path(__file__).resolve().parents[2] / 'native/sse_public_levels.cpp'


class NativePublicLevels:
    def __init__(self, manifest):
        path = Path(manifest).resolve(strict=True)
        payload = json.loads(path.read_text(encoding='utf-8'))
        library = path.parent / payload['library']
        if (payload.get('schema_version') != 'sse-public-levels-native-build-v1'
                or payload.get('abi') != 1 or payload.get('flags') != list(FROZEN_FLAGS)
                or payload.get('source_sha256') != _sha(SOURCE)
                or payload.get('library_sha256') != _sha(library)):
            raise ValueError('native public price-level build identity differs')
        self.library = ct.CDLL(str(library))
        self.library.sse_public_levels_abi.restype = ct.c_int64
        if self.library.sse_public_levels_abi() != 1:
            raise ValueError('native public price-level ABI differs')
        self.project = self.library.sse_public_level_before
        self.project.argtypes = [ct.c_size_t, ct.c_void_p, ct.c_void_p] * 3 + [ct.c_void_p]
        self.project.restype = ct.c_int
        self.identity = dict(manifest=str(path), manifest_sha256=_sha(path), **payload)

    def before(self, events, facts, rows):
        """Return None outside the verified integer and sequence contract."""
        resting = facts.loc[facts.has_add]
        sequence = rows.seq.to_numpy()
        frame_columns = ('seq', 'qty', 'bid_id', 'ask_id', 'order_id')
        fact_columns = ('initial_end_seq', 'quantity', 'initial_quantity')
        messages = [events[name].to_numpy() for name in frame_columns]
        ends, quantity, initial = (resting[name].to_numpy() for name in fact_columns)
        ids = resting.index.to_numpy()
        arrays = (sequence, *messages, ends, quantity, initial, ids)
        if (any(value.dtype != np.dtype('int64') for value in arrays)
                or np.any(sequence[1:] < sequence[:-1]) or np.any(messages[1] < 0)
                or np.any(initial < 0) or np.any(quantity < initial)):
            return None
        fact_price = resting.display_price.to_numpy(dtype=np.float64, na_value=np.nan)
        query_price = rows.price_tick.to_numpy(dtype=np.float64, na_value=np.nan)
        query_price = np.where(np.isfinite(query_price) & (query_price > 0), query_price, 0.)
        if (not np.isfinite(fact_price).all() or np.any(fact_price <= 0)
                or any(np.any(np.abs(values) > 2**53) or np.any(values != np.floor(values))
                       for values in (fact_price, query_price))):
            return None
        fact_side = resting.side.map({'B': 1, 'S': -1})
        if fact_side.isna().any():
            return None
        query_side = rows.action_side.map({'B': 1, 'S': -1}).fillna(0)
        kind = events.etype.map({'trade': 1, 'cancel': 2}).fillna(0)
        fact_inputs = (ids, ends, fact_price.astype(np.int64), quantity-initial)
        output = np.zeros(len(rows), dtype=np.int64)

        def columns(values):
            return tuple(np.require(value, requirements=['C', 'ALIGNED']) for value in values)

        def pointers(values):
            return (ct.c_void_p * len(values))(*(value.ctypes.data for value in values))

        fact_inputs = columns(fact_inputs)
        messages = columns(messages)
        requests = columns((sequence, query_price.astype(np.int64)))
        fact_side, kind, query_side = columns(tuple(value.to_numpy(dtype=np.int8)
            for value in (fact_side, kind, query_side)))
        status = self.project(len(resting), pointers(fact_inputs), fact_side.ctypes.data, len(events),
            pointers(messages), kind.ctypes.data, len(rows), pointers(requests), query_side.ctypes.data,
            output.ctypes.data)
        if status == 1:
            return None
        if status:
            raise MemoryError('native public price-level workspace allocation failed')
        return output


@lru_cache(maxsize=4)
def load_public_levels(manifest):
    return NativePublicLevels(manifest)
