from __future__ import annotations

import sys

if sys.platform == "win32":
    try:
        import lightgbm as _lgb_preload  # noqa: F401
    except ImportError:
        pass
