from pathlib import Path
import sys
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from render_open5m_cancel_phase_launcher import render_launcher


def args():
    return dict(revision="a"*40,run_root="/home/wangly/hdd-store/outputs/sirui/benchmark-test",scratch_root="/home/wangly/hdd-store/scratch/sirui/benchmark-test")


def test_benchmark_is_physically_separate():
    script = render_launcher(mode="single_day_benchmark",**args())
    assert "--benchmark-single-day" in script and "--memory-max 100G" in script
    assert "h1_evaluation" not in script
    assert "evaluate_open5m" not in script
    assert "--resume" not in script
    assert "pip install" not in script
    assert "--watchdog-timeout 900" in script
    assert '--name "cancel-phase-$(date -u +%Y%m%dT%H%M%SZ)"' in script


def test_h1_requires_separate_approval_and_published_root():
    with pytest.raises(ValueError):
        render_launcher(mode="h1_evaluation",**args())
    a=args(); a["run_root"]="/home/wangly/hdd-store/outputs/sirui/published/open5m-cancel-phase-2026h1/run"
    script=render_launcher(mode="h1_evaluation",approval_file="/tmp/manual-approval.json",label_root="/tmp/labels",**a)
    assert "accepted_benchmark_result" in script and "--start 2026-01-05" in script
    assert "--benchmark-single-day" not in script
