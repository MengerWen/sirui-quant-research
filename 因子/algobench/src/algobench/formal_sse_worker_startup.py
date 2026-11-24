"""在沪市业务 forkserver 中共享盘口回放和生命周期的编译签名。"""

import json
import os
from time import perf_counter

from .event_prestate_accel import NUMBA_EVENT_PRESTATE_AVAILABLE, prepare_event_prestate_kernel
from .formal_lifecycle_accel import prepare_lifecycle_kernel

started = perf_counter()
prepare_event_prestate_kernel()
prepare_lifecycle_kernel()
print(json.dumps(dict(event='sse_stock_worker_kernels_ready', pid=os.getpid(),
    compiled=NUMBA_EVENT_PRESTATE_AVAILABLE, wall_seconds=perf_counter()-started)), flush=True)
