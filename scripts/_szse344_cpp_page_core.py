"""Python binding for the experiment's Arrow page core."""
import ctypes as ct
from functools import cached_property

import numpy as np
import pyarrow as pa


class NativePageError(ValueError):
    """The native engine rejected the page or its options."""


class _OutputLease:
    def __init__(self, release, handle):
        self.release = release
        self.handle = handle

    def __del__(self):
        self.release(self.handle)


class NativePageCore:
    def __init__(self, library):
        self._library = ct.CDLL(str(library))
        self._run = self._library.szse344_page_run
        self._run.argtypes = (ct.c_void_p, ct.c_int64, ct.c_char_p, ct.c_int,
            ct.POINTER(ct.c_char_p), ct.POINTER(ct.c_void_p), ct.POINTER(ct.c_int64), ct.POINTER(ct.c_void_p))
        self._run.restype = ct.c_int
        self._release = self._library.szse344_page_release
        self._release.argtypes = (ct.c_void_p,)
        self._release.restype = None
        self._last_error = self._library.szse344_page_last_error
        self._last_error.argtypes = ()
        self._last_error.restype = ct.c_char_p

    @cached_property
    def _hash_numeric(self):
        operation = self._library.szse344_page_numeric_hash
        operation.argtypes = (ct.c_void_p, ct.c_int64, ct.c_int, ct.c_void_p)
        operation.restype = ct.c_int
        return operation

    def numeric_hash(self, values):
        if (values.ndim != 1 or not values.dtype.isnative or values.dtype.kind not in "iufmM"
                or values.itemsize not in (4, 8)):
            raise ValueError("native page hashes require a primitive 32-bit or 64-bit column")
        values = np.ascontiguousarray(values)
        hashes = np.empty(len(values), dtype=np.uint64)
        if self._hash_numeric(values.ctypes.data, len(values), values.itemsize, hashes.ctypes.data):
            raise NativePageError("native page numeric hash rejected the column")
        return hashes

    def run(self, payload: bytes, mode: str = "events", options=()) -> pa.Buffer:
        encoded = (ct.c_char_p * len(options))(*(option.encode("ascii") for option in options))
        output, length, handle = ct.c_void_p(), ct.c_int64(), ct.c_void_p()
        status = self._run(ct.c_char_p(payload), len(payload), mode.encode("ascii"), len(options), encoded,
                           ct.byref(output), ct.byref(length), ct.byref(handle))
        if status:
            raise NativePageError(self._last_error().decode("utf-8", errors="replace"))
        lease = _OutputLease(self._release, handle)
        return pa.foreign_buffer(output.value, length.value, base=lease)
