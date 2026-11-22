"""Stable stock grouping for bounded in-memory gateway pages."""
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
    return lib,dict(source_sha256=source,library_sha256=hashlib.sha256(path.read_bytes()).hexdigest())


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
