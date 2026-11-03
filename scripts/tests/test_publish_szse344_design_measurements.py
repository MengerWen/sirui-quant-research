"""控制快照恢复须补齐清单，并拒绝副本字节变化。"""
from pathlib import Path
import sys
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from publish_szse344_design_measurements import freeze_control_snapshot,ContractError


def test_control_snapshot_resumes_complete_files_and_binds_frozen_bytes(tmp_path):
    source=tmp_path/'source';source.mkdir();small=tmp_path/'copy';small.mkdir()
    (source/'cost.json').write_text('{"complete":true}')
    (source/'scope.log').write_text('normal exit\n')
    (source/'b5-publish-live.log').write_text('live')
    (small/'cost.json').write_bytes((source/'cost.json').read_bytes())
    index=tmp_path/'index.json';rows=freeze_control_snapshot(source,small,index)
    assert {r['name'] for r in rows}=={'cost.json','scope.log'}
    assert (small/'scope.log').read_bytes()==(source/'scope.log').read_bytes()
    (source/'later.json').write_text('{}')
    assert freeze_control_snapshot(source,small,index)==rows
    assert not (small/'later.json').exists()
    (small/'scope.log').write_text('changed')
    with pytest.raises(ContractError,match='冻结控制副本'):freeze_control_snapshot(source,small,index)
