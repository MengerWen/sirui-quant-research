"""原生回放的历史模块入口，保持同一模块对象。"""
import sys
from .paths import ensure_reuse_paths
ensure_reuse_paths()
from snapshot.replay import options as _implementation
sys.modules[__name__] = _implementation
