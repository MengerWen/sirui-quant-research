"""在固定事件模块版本上重现相关测试，区分新增回归。"""
import os
from pathlib import Path
import subprocess
import sys
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(repo/"因子/algobench/src"), str(repo/"因子/lowlat/src"), str(repo/"lv2_snapshot_workspace/src")]
from lowlat import events
source = subprocess.check_output(["git", "show", "433f017f:因子/lowlat/src/lowlat/events.py"], cwd=repo).decode()
exec(compile(source, "<events-433f017f>", "exec"), events.__dict__)
import pytest
raise SystemExit(pytest.main([
    "因子/algobench/tests/test_attention_panel.py::test_table_event_vendor_side_mapping_is_opt_in_and_keeps_order_side_semantics",
    "因子/lowlat/tests/test_lowlat_runs.py::test_vendor_side_passthrough_is_explicit_and_default_off",
    "因子/lowlat/tests/test_lowlat_runs.py::test_batch_evidence_queries_each_date_table_once", "-q", "--tb=short"]))
