"""Multiprocessing preload: compile shared replay before workers are forked.

The forkserver imports this module inside the timed business command. The
parent may stream inputs concurrently; no market events enter this module.
"""
from . import c33_state, prescreen_inputs
from .event_prestate_accel import prepare_event_prestate_kernel

prepare_event_prestate_kernel()
