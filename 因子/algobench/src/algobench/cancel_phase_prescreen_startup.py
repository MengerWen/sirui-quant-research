"""业务进程内准备共享签名，forkserver 向所有 worker 继承。"""
from time import perf_counter
from numba import types
from .event_prestate_accel import prepare_event_prestate_kernel
from .cancel_phase_prescreen_market import _trade_directions

started=perf_counter()
prepare_event_prestate_kernel()
book_preparation_seconds=perf_counter()-started
signature=tuple(types.Array(dtype,dimension,'A',readonly=True) for dtype,dimension in (
    (types.int8,1),(types.int64,1),(types.int64,1),(types.int64,1),(types.int64,1),
    (types.int8,1),(types.int8,1),(types.int64,1),(types.int64,1),(types.int64,2)))+(types.int64,)
_trade_directions.compile(signature)
_trade_directions.disable_compile()
startup_profile=dict(book_preparation_seconds=book_preparation_seconds,
                     shared_preparation_seconds=perf_counter()-started)
