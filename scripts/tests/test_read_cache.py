import hashlib

from algobench.anchors.rqdata_fetch import _sha256_file as minute_hash
from algobench.read_cache import set_read_cache_policy
from result_transfer_contract import _sha256_file as contract_hash


def test_streaming_hashes_preserve_full_content_with_both_cache_policies(tmp_path):
    payload = bytes(range(256))*8193
    expected = hashlib.sha256(payload).hexdigest()
    path = tmp_path/"bars.parquet"
    path.write_bytes(payload)
    try:
        for drop_cache in (False, True):
            set_read_cache_policy(drop_cache=drop_cache)
            assert minute_hash(path) == contract_hash(path) == expected
    finally:
        set_read_cache_policy(drop_cache=False)
