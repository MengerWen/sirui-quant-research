"""在完整单股诊断入口的 forkserver 中加载有界 BBO 输入采集器。"""
import multiprocessing
import os
from pathlib import Path
import runpy
import sys


if __name__ == "__main__":
    if "--diagnostic-stock" not in sys.argv or not os.environ.get("SIRUI_BBO_CAPTURE_ROOT"):
        raise ValueError("BBO capture requires an explicitly marked single-stock diagnostic")
    original = multiprocessing.set_forkserver_preload
    def preload(modules):
        original([*modules, "bbo_capture_preload"])
    multiprocessing.set_forkserver_preload = preload
    source = Path('/home/wenjie/src/sirui-quant-research/scripts/run_open5m_raw_bank.py')
    sys.path.insert(0, str(source.parent))
    runpy.run_path(str(source), run_name="__main__")
