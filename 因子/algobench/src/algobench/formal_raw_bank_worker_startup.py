"""Prepare existing numeric kernels once inside the business forkserver."""

import os
from time import perf_counter
import numpy as np

from .event_prestate_accel import prepare_event_prestate_kernel
from .formal_response_templates import prewarm_response_factor_bank_kernel
from .formal_primitives import exponential_array_exact
from .formal_bbo_matching import _edge_winner_positions

started = perf_counter()
prepare_event_prestate_kernel()
book_seconds = perf_counter() - started
prewarm_response_factor_bank_kernel()
exponential_array_exact(np.zeros(1, dtype=np.float64))
integer = np.zeros(1, dtype=np.int64)
_edge_winner_positions(np.zeros(1, dtype=np.int8), integer, integer,
    np.ones(1, dtype=np.float64), integer, integer, integer, integer, integer)
startup_profile = dict(prepared_pid=os.getpid(), book_seconds=book_seconds,
    preparation_seconds=perf_counter()-started)
