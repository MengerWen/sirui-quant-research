"""公共文件协议的历史导入入口。"""
from importlib import import_module as _import_module
import sys as _sys

_implementation = _import_module(".artifact_io", __package__)
_sys.modules[__name__] = _implementation
globals().update({k: v for k, v in vars(_implementation).items() if not k.startswith("__")})
