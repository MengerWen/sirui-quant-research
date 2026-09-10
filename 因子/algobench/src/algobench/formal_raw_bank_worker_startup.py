"""Prepare existing numeric kernels once inside the business forkserver."""

import os
from time import perf_counter
import numpy as np

from .event_prestate_accel import prepare_event_prestate_kernel
from .formal_response_templates import prewarm_response_factor_bank_kernel
from .formal_primitives import exponential_array_exact
from .formal_bbo_matching import _edge_winner_positions, _packed_edge_winner_positions, _product_ranges
from .formal_response_audit import _any_triggered

started = perf_counter()
prepare_event_prestate_kernel()
book_seconds = perf_counter() - started
prewarm_response_factor_bank_kernel()
exponential_array_exact(np.zeros(1, dtype=np.float64))
integer = np.zeros(1, dtype=np.int64)
_edge_winner_positions(np.zeros(1, dtype=np.int8), integer, integer,
    np.ones(1, dtype=np.float64), integer, integer, integer, integer, integer)
_product_ranges(np.ones(1), np.array([0, 1], dtype=np.int64), integer, np.ones(1), 0.)
_packed_edge_winner_positions(integer, np.ones(1), integer, integer, integer, integer, integer)
offsets = np.array([0, 0], dtype=np.int32)
triggers = np.empty(0, dtype=np.int64)
offsets.setflags(write=False)
triggers.setflags(write=False)
_any_triggered(integer, integer, offsets, triggers)
startup_profile = dict(prepared_pid=os.getpid(), book_seconds=book_seconds,
    preparation_seconds=perf_counter()-started)
