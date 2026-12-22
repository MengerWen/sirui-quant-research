"""C++20 截面核的有界数组接口。"""
import ctypes
import numpy as np


def load_kernel(path):
    fn = ctypes.CDLL(str(path)).t0_surface
    i32 = np.ctypeslib.ndpointer(dtype=np.int32, ndim=1, flags="C_CONTIGUOUS")
    f64 = np.ctypeslib.ndpointer(dtype=np.float64, ndim=2, flags="C_CONTIGUOUS")
    u8 = np.ctypeslib.ndpointer(dtype=np.uint8, ndim=2, flags="C_CONTIGUOUS")
    fn.argtypes = [ctypes.c_int, ctypes.c_int, i32, i32, f64, f64, u8, u8, f64]
    fn.restype = ctypes.c_int

    def kernel(close, amount, locked, t, u):
        if (close.shape[0] != 240 or len(t) != len(u) or len(locked) != 2 or
                any(a.T.shape != close.shape for a in (amount, *locked))):
            raise ValueError("行情矩阵未对齐")
        out = np.empty((len(t), 10), float)
        status = fn(close.shape[1], len(t), np.ascontiguousarray(t, np.int32),
                    np.ascontiguousarray(u, np.int32), close, np.ascontiguousarray(amount.T, float),
                    *(np.ascontiguousarray(x.T, np.uint8) for x in locked), out)
        if status:
            raise ValueError(f"地形内核失败 {status}")
        return out
    return kernel
