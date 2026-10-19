"""兼容历史导入路径；实现位于 algobench.formal.intraday_labels。"""
import importlib as _importlib
import sys as _sys

_implementation = _importlib.import_module("algobench.formal.intraday_labels")
_sys.modules[__name__] = _implementation
globals().update({k: v for k, v in vars(_implementation).items() if not k.startswith("__")})
