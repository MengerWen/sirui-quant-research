import sys
from pathlib import Path

import pytest

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'scripts'))
from render_open5m_depth_match_launcher import validate_paths,PUBLISHED,SCRATCH


def test_launcher_paths_and_guard_contract():
    validate_paths(PUBLISHED/'run',SCRATCH/'run',SCRATCH/'run')
    with pytest.raises(ValueError):validate_paths(PUBLISHED,SCRATCH,SCRATCH)
    with pytest.raises(ValueError):validate_paths(PUBLISHED/'run',SCRATCH/'run',Path('/tmp/run'))
    shell=(ROOT/'scripts/run_open5m_depth_match_server_task.sh').read_text()
    for required in ('--memory-max 100G','--lock-name heavy_task','--watchdog-timeout 900',
                     '--watchdog-check-interval 30','--watchdog-cpu-progress','git status --porcelain=v1',
                     'pip check','findmnt','--approval-record'):
        assert required in shell
    assert '--allow-fallback' not in shell
