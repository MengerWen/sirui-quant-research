import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip('resource')

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import verify_sse_calibration_pilot as pilot


@pytest.mark.parametrize('status,output,error',[(0,b'',None),(0,b'{"key":"summary.json"}',ValueError),
    (1,b'',RuntimeError)])
def test_result_prefix_checks_object_namespace_before_writing(monkeypatch,status,output,error):
    calls=[]
    def run(args,**kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=status,stdout=output)
    monkeypatch.setattr(pilot.subprocess,'run',run)
    publication=SimpleNamespace(executable='mc',target=lambda root:'quota/wenjie/outputs/pilot')
    if error:
        with pytest.raises(error):
            pilot.require_empty_result_prefix(Path('/not-mounted/pilot'),publication)
    else:
        pilot.require_empty_result_prefix(Path('/not-mounted/pilot'),publication)
    assert calls==[['mc','ls','--json','--recursive','quota/wenjie/outputs/pilot/']]
