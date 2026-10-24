from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from _storage_reads import storage_read
from cleanup_wangly_s3 import StorageError


def test_transient_read_preserves_arguments_and_succeeds_on_third_try():
    calls=[];delays=[];retries=[]
    def read(prefix,*,token):
        calls.append((prefix,token))
        if len(calls)<3:raise StorageError(0,'TimeoutError')
        return {'bytes':17}
    assert storage_read(read,'bound/',token='same',pause=delays.append,
        on_retry=lambda attempt,error:retries.append((attempt,error.status)))=={'bytes':17}
    assert calls==[('bound/','same')]*3
    assert delays==[1,2] and retries==[(1,0),(2,0)]


@pytest.mark.parametrize('error,count',[(StorageError(0,'TimeoutError'),3),
    (StorageError(403,'AccessDenied'),1),(ValueError('identity differs'),1)])
def test_retry_budget_and_nontransient_failures(error,count):
    calls=[]
    def read():calls.append(1);raise error
    with pytest.raises(type(error)) as raised:storage_read(read,pause=lambda _:None)
    assert raised.value is error and len(calls)==count
