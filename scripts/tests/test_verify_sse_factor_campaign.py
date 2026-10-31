import importlib.util
from pathlib import Path
import hashlib

import numpy as np
import pandas as pd
import pytest

spec=importlib.util.spec_from_file_location('sse_final_verification',Path(__file__).parents[1]/'verify_sse_factor_campaign.py')
entry=importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)


def evidence():
    names=[f'f{i}' for i in range(340)]
    values=np.arange(340,dtype=float);values[1]=np.nan;values[2]=-0.
    table=pd.DataFrame([values],columns=names)
    audit=dict(passed=True,tables={kind:dict(passed=True,anomaly_count=0)
        for kind in entry.RAW_BANK_AUDIT_SCHEMAS})
    audit['content_sha256']=entry.content_hash(audit)
    row=dict(code='600000',status='computed',factor_column_count=340,factor_nan_count=1,
        factor_values_sha256=hashlib.sha256(values.astype('<f8').tobytes()).hexdigest(),
        audit=audit,special_positive_gap_edges=0,pair_counts={'pair_reduction_accepted_pair_rows':123})
    return names,table,[row]


def test_final_readback_preserves_negative_zero_and_checks_frozen_candidates():
    names,panel,rows=evidence()
    assert entry.verify_stock_rows('2024-01-02',['600000'],rows,panel,names,{'600000':123})['computed']==1
    with pytest.raises(ValueError,match='候选计数'):
        entry.verify_stock_rows('2024-01-02',['600000'],rows,panel,names,{'600000':124})
    panel.loc[0,'f2']=0.
    with pytest.raises(ValueError,match='浮点位'):
        entry.verify_stock_rows('2024-01-02',['600000'],rows,panel,names,{'600000':123})


def test_final_readback_rejects_a_changed_order_audit_summary():
    names,panel,rows=evidence()
    rows[0]['audit']['tables'][next(iter(entry.RAW_BANK_AUDIT_SCHEMAS))]['passed']=False
    with pytest.raises(ValueError,match='科学审计'):
        entry.verify_stock_rows('2024-01-02',['600000'],rows,panel,names,{'600000':123})
