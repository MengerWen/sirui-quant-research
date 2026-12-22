"""沪深日内评价、开发期物理二极管、原始因子变换和双锚配对检验。"""
from __future__ import annotations

import sys

if sys.platform == "win32":
    # Windows 下先绑定 lib_lightgbm.dll，规避 conda pyarrow 先加载引发的 OpenMP/CRT 符号冲突
    try:
        import lightgbm as _lgb_preload  # noqa: F401
    except ImportError:
        pass
