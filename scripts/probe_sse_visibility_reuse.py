"""兼容旧入口；复用实现位于 algobench.audits.visibility_reuse。"""
import importlib as _importlib

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
_implementation = _importlib.import_module("algobench.audits.visibility_reuse")
if __name__ == "__main__":
    raise SystemExit(_implementation.main())
_sys.modules[__name__] = _implementation
globals().update({k: v for k, v in vars(_implementation).items() if not k.startswith("__")})
