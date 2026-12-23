"""Windows 下确保 pytest 收集测试前先绑定 lib_lightgbm.dll，规避 OpenMP/CRT 符号冲突。"""
from __future__ import annotations

from pathlib import Path
import sys

if sys.platform == "win32":
    try:
        import lightgbm as _lgb_preload  # noqa: F401
    except ImportError:
        pass

_REPO_ROOT = str(Path(__file__).resolve().parents[3])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
