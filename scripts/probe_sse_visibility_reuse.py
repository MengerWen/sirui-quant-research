"""兼容旧入口；复用实现位于 algobench.audits.visibility_reuse。"""
import importlib as _importlib

import sys as _sys
from pathlib import Path as _Path
import runpy as _runpy
_runpy.run_path(str(_Path(__file__).resolve().with_name("_bootstrap.py")))
_implementation = _importlib.import_module("algobench.audits.visibility_reuse")
if __name__ == "__main__":
    raise SystemExit(_implementation.main())
_sys.modules[__name__] = _implementation
globals().update({k: v for k, v in vars(_implementation).items() if not k.startswith("__")})
