import json
import seal_storage_cleanup as job


def test_receipt_accounts_for_its_own_encoded_bytes():
    raw=job.self_counted_receipt(dict(removed_s3_bytes=10_000,other_added_bytes=987,account='wangly'))
    value=json.loads(raw)
    assert value['receipt_bytes']==len(raw)
    assert value['added_bytes']==987+len(raw)
    assert value['net_s3_released_bytes']==10_000-987-len(raw)
