"""在明确指定的单股诊断中采集完整 BBO 批次。"""
import multiprocessing
import os
from pathlib import Path
import runpy
import sys

if __name__ == "__main__":
    if "--diagnostic-stock" not in sys.argv or not os.environ.get("SIRUI_BBO_CAPTURE_ROOT"):
        raise ValueError("完整 BBO 采集需要显式单股诊断与采集目录")
    original = multiprocessing.set_forkserver_preload
    def preload(modules):
        original([*modules, "complete_bbo_capture_preload"])
    multiprocessing.set_forkserver_preload = preload
    repo = Path(os.environ["SIRUI_REPO_ROOT"])
    runpy.run_path(str(repo / "scripts/run_open5m_raw_bank.py"), run_name="__main__")
