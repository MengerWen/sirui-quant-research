"""为直接执行或按文件加载的脚本选择同一检出的源码。"""
from pathlib import Path
import sys


CHECKOUT_ROOT = Path(__file__).resolve().parents[1]
for source in (
    CHECKOUT_ROOT / "scripts",
    CHECKOUT_ROOT / "因子/algobench/src",
    CHECKOUT_ROOT / "因子/lowlat/src",
    CHECKOUT_ROOT / "lv2_snapshot_workspace/src",
):
    text = str(source)
    sys.path[:] = [entry for entry in sys.path if entry != text]
    sys.path.insert(0, text)
