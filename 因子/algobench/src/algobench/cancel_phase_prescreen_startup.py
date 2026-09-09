"""业务进程内准备共享签名，forkserver 向所有 worker 继承。"""
import numpy as np
from .event_prestate_accel import prepare_event_prestate_kernel
from .cancel_phase_prescreen_market import _trade_directions

prepare_event_prestate_kernel()
_trade_directions(np.empty(0,np.int8),np.empty(0,np.int64),np.empty(0,np.int64),
    np.empty(0,np.int64),np.empty(0,np.int64),np.empty(0,np.int8),np.empty(0,np.int8),
    np.empty(0,np.int64),np.empty(0,np.int64),np.empty((0,6),np.int64),0)
