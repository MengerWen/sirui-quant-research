"""兼容旧入口；复用实现位于 algobench.audits.visibility_reuse。"""
import importlib as _importlib
import sys as _sys

_implementation = _importlib.import_module("algobench.audits.visibility_reuse")
if __name__ == "__main__":
    raise SystemExit(_implementation.main())
_sys.modules[__name__] = _implementation
globals().update({k: v for k, v in vars(_implementation).items() if not k.startswith("__")})
