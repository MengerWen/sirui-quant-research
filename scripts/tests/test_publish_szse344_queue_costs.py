"""压缩源可原字节恢复，共同停止差异必须拒绝。"""
import gzip
from pathlib import Path
import sys
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from publish_szse344_queue_costs import compressed_copy,stop_comparison,ContractError


def test_cost_trace_compression_is_reusable_and_preserves_bytes(tmp_path):
    source=tmp_path/'phases.jsonl';source.write_bytes(b'{"cpu":1}\n'*100)
    target=tmp_path/'packed/trace.gz'
    first=compressed_copy(source,target)
    assert compressed_copy(source,target)==first
    assert gzip.decompress(target.read_bytes())==source.read_bytes()
    source.write_bytes(b'changed')
    with pytest.raises(ContractError,match='原始字节'):compressed_copy(source,target)


def test_complete_stops_compare_exactly_and_censoring_is_not_a_stop():
    row=dict(id='unit',censored=False,stopped_iteration=460,stop_reason='complete_oof_patience')
    assert stop_comparison(dict(measurements=[row]),dict(measurements=[row]))['comparisons']==1
    assert stop_comparison(dict(measurements=[row]),dict(measurements=[dict(row,censored=True)]))['comparisons']==0
    with pytest.raises(ContractError,match='停止轮次'):
        stop_comparison(dict(measurements=[row]),dict(measurements=[dict(row,stopped_iteration=470)]))
