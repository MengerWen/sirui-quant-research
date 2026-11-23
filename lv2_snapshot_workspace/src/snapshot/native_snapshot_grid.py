"""Runtime access to the C++ Shenzhen snapshot grid."""
import ctypes as ct
from functools import lru_cache
import hashlib
import os
from pathlib import Path

import numpy as np


@lru_cache(maxsize=1)
def snapshot_grid_build():
    mode = os.environ.get("SIRUI_SNAPSHOT_GRID_ENGINE", "auto")
    if mode not in ("auto", "native", "python"):
        raise ValueError("snapshot grid engine must be auto, native or python")
    if mode == "python":
        return None
    workspace = Path(__file__).resolve().parents[2]
    filename = "snapshot_grid.dll" if os.name == "nt" else "libsnapshot_grid.so"
    explicit = os.environ.get("SIRUI_SNAPSHOT_GRID_LIBRARY")
    path = Path(explicit) if explicit else workspace.parent / ".local-output/native/bin" / filename
    if mode == "auto" and not explicit and not path.is_file():
        return None
    library = ct.CDLL(str(path.resolve(strict=True)))
    library.snapshot_grid_source.restype = ct.c_char_p
    expected = hashlib.sha256((workspace / "native/snapshot_grid.cpp").read_bytes()).hexdigest()
    if library.snapshot_grid_source() != expected.encode("ascii"):
        raise ValueError("snapshot grid library differs from its source")
    library.snapshot_grid_offsets.argtypes = (ct.c_int64, ct.c_void_p, ct.c_int64)
    library.snapshot_grid_offsets.restype = ct.c_int64
    return library


def grid_offsets(step):
    library = snapshot_grid_build()
    if library is None:
        return None
    count = library.snapshot_grid_offsets(step, None, 0)
    if count <= 0:
        raise ValueError("invalid native snapshot grid step")
    points = np.empty(count, dtype=np.int64)
    if library.snapshot_grid_offsets(step, points.ctypes.data, count) != count:
        raise RuntimeError("native snapshot grid size changed")
    return points
