"""Stable stock grouping for bounded in-memory gateway pages."""
from dataclasses import dataclass
import ctypes as ct
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import numpy as np


@lru_cache(maxsize=1)
def page_group_build():
    mode = os.environ.get("SIRUI_PAGE_GROUP_ENGINE","auto")
    if mode not in ("auto","native","python"):
        raise ValueError("page group engine must be auto, native or python")
    if mode == "python": return None
    workspace = Path(__file__).resolve().parents[2]
    name = "code_page_groups.dll" if os.name=="nt" else "libcode_page_groups.so"
    explicit = os.environ.get("SIRUI_PAGE_GROUP_LIBRARY")
    path = Path(explicit) if explicit else workspace.parent/".local-output/native/bin"/name
    if mode=="auto" and not explicit and not path.exists(): return None
    source = hashlib.sha256((workspace/"native/code_page_groups.cpp").read_bytes()).hexdigest()
    lib = ct.CDLL(str(path.resolve(strict=True)))
    lib.code_page_group_source.restype=ct.c_char_p
    if lib.code_page_group_source() != source.encode("ascii"):
        raise ValueError("stock page grouping library differs from its registered source")
    for fn in (lib.code_page_group32,lib.code_page_group64):
        fn.argtypes = [ct.c_void_p,ct.c_size_t,ct.c_void_p,ct.c_size_t,ct.c_size_t,ct.c_void_p,ct.c_void_p]
        fn.restype=ct.c_int
    lib.bounded_page_read.argtypes = [ct.c_ssize_t, ct.c_void_p, ct.c_size_t, ct.c_size_t, ct.POINTER(_PageRead)]
    lib.bounded_page_read.restype = ct.c_int
    return lib,dict(source_sha256=source,library_sha256=hashlib.sha256(path.read_bytes()).hexdigest())


class _PageRead(ct.Structure):
    _fields_ = [("bytes", ct.c_uint64), ("newlines", ct.c_uint64), ("first_seconds", ct.c_double),
                ("last_seconds", ct.c_double), ("partial_line", ct.c_int), ("system_error", ct.c_int)]


@dataclass(frozen=True)
class PipePage:
    data: np.ndarray
    rows: int


def read_pipe_page(library, fd, max_bytes, max_rows, raw):
    from time import perf_counter
    from .bounded_page_io import PageBudgetExceeded

    if os.name == "nt":
        import msvcrt
        fd = msvcrt.get_osfhandle(fd)
    data = np.empty(max_bytes + 1, dtype=np.uint8)
    observed = _PageRead()
    before = perf_counter() - raw.started
    status = library.bounded_page_read(fd, data.ctypes.data, max_bytes, max_rows, ct.byref(observed))
    raw.bytes_read, raw.lines = observed.bytes, observed.newlines
    if observed.bytes:
        raw.first_byte_seconds = before + observed.first_seconds
        raw.last_byte_seconds = before + observed.last_seconds
        raw.last_byte = bytes(data[observed.bytes-1:observed.bytes])
    if status == 2:
        raise PageBudgetExceeded("Doris page exceeded row or byte budget")
    if status == 3:
        raise OSError(observed.system_error, "Doris stdout pipe read failed")
    if status:
        raise ValueError("invalid bounded pipe read")
    return PipePage(data[:observed.bytes], observed.newlines + observed.partial_line)


def group_indices(library,positions,normalized,expected):
    # Only the page dictionary requires string normalization. Rows retain their input order.
    allowed=set(expected)
    names=sorted({v for v in normalized if v in allowed})
    if not names: return {},0,np.empty(0,dtype=np.int64)
    ranks={name:i for i,name in enumerate(names)}
    mapping=np.array([ranks.get(v,-1) for v in normalized],dtype=np.int32)
    dtype=np.int32 if positions.dtype==np.dtype("int32") else np.int64
    ids=np.ascontiguousarray(positions,dtype=dtype)
    offsets=np.empty(len(names)+1,dtype=np.int64)
    permutation=np.empty(len(ids),dtype=np.int64)
    fn=library.code_page_group32 if dtype==np.int32 else library.code_page_group64
    status=fn(ids.ctypes.data,len(ids),mapping.ctypes.data,len(mapping),len(names),offsets.ctypes.data,permutation.ctypes.data)
    if status==2: raise MemoryError("insufficient memory for stock page grouping")
    if status: raise ValueError("invalid bounded page dictionary indices")
    retained=int(offsets[-1])
    return {name:permutation[offsets[i]:offsets[i+1]] for i,name in enumerate(names) if offsets[i]<offsets[i+1]},retained,permutation[:retained]
