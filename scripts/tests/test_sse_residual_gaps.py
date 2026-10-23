import sys
from pathlib import Path

import numpy as np
import json

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import diagnose_sse_residual_gaps as d


def test_residual_selection_covers_both_sides_and_keeps_missing_state_changes():
    columns=[d.MEMBER+'__side_'+s+'__den_all_orders' for s in ('buy','sell')]
    def vector(values): return dict(zip(columns,values))
    refs=dict(r2=dict(vectors={('000001','native'):vector([.2,.3]),
        ('000002','native'):vector([np.nan,.4]),('000003','native'):vector([np.nan,0.])}),
        v5=dict(columns=columns,vectors={('000001','px'):vector([.1,.3]),
        ('000002','px'):vector([.1,.5]),('000003','px'):vector([np.nan,0.])}))
    selection,counts=d.select_residual(refs)
    assert counts==dict(buy=2,sell=1)
    assert selection=={'000001':[columns[0]],'000002':columns}


def test_response_trigger_id_arrays_can_be_persisted(tmp_path):
    output=tmp_path/'winner.json'
    d.a.write(output,d.jsonable(dict(records=[dict(trigger_order_ids=np.array([101,202],np.int64))])))
    assert json.loads(output.read_text())['records'][0]['trigger_order_ids']==[101,202]
