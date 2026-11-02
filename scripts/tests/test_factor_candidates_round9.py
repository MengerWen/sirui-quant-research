from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from check_factor_candidates_round9 import classification
import json


def test_discrepancy_classification_uses_historical_name_and_rounded_pair():
    assert classification('*ST示例',2.03,2.13,1.93)==('风险警示漏标',True)
    assert classification('普通名称',2.03,2.13,1.93)==('其他',True)
    assert classification('普通名称',2.03,2.23,1.83)==('涨跌停价数据问题',False)
    assert classification(None,float('nan'),2.,1.)==('涨跌停价数据问题',False)


def test_signed_ruleset_manifest_can_be_resolved_from_committed_acceptance():
    root=Path(__file__).resolve().parents[2]
    proof=json.loads((root/'research/factor-candidates/reviews/2026-11-02-batch1c-ruleset06-acceptance.json').read_text(encoding='utf-8'))
    rows=proof['acceptance']['native_manifest_readback']
    assert len(rows)==1 and rows[0]['path'].endswith('fc-batch1c-ruleset06-20261102-r02/values/manifest.json')
    assert len(rows[0]['sha256'])==64
