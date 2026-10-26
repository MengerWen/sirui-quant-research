from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

from algobench.formal_object_inventory import measure_registered_artifacts


def test_bounded_inventory_keeps_exact_bytes_order_and_path_checks(tmp_path):
    bank=tmp_path/'bank';paths={bank/str(i) for i in range(17)}
    active=peak=0;lock=threading.Lock()
    def head(key):
        nonlocal active,peak
        with lock:active+=1;peak=max(peak,active)
        time.sleep(.002)
        with lock:active-=1
        return dict(uid='1005',mode=str(0o100644),bytes=int(key.rsplit('/',1)[-1]))
    def run(workers,chosen=paths):
        return measure_registered_artifacts(SimpleNamespace(head=head),bank,chosen,set(),{},
            mount=tmp_path,uid=1005,read=lambda op,*a:op(*a),workers=workers)
    assert run(1)==run(8)
    assert 1<peak<=8
    with pytest.raises(ValueError,match='escapes'):
        run(8,{tmp_path/'outside'})
