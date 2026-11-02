import pytest

from verify_r05_retirement_gate import signed_receipt
from algobench.formal_model328_manifest import content_hash


def test_receipt_requires_accepted_identity_and_daily_inventory_hash():
    identity = dict(canonical_dates=['2024-01-02'])
    inv = dict(date='2024-01-02', run_identity_sha256=content_hash(identity), source_receipts=dict(model328='a'*64))
    receipt = dict(date='2024-01-02', source='model328', status='accepted',
        run_identity_sha256=content_hash(identity), business_correctness_passed=True, resource_passed=True)
    assert signed_receipt(receipt, 'a'*64, inv, identity, '2024-01-02', 'model328') == receipt
    for change in (dict(status='computed'), dict(resource_passed=False), dict(run_identity_sha256='b'*64)):
        changed = {**receipt, **change}
        with pytest.raises(ValueError):
            signed_receipt(changed, 'a'*64, inv, identity, '2024-01-02', 'model328')
    with pytest.raises(ValueError):
        signed_receipt(receipt, 'b'*64, inv, identity, '2024-01-02', 'model328')
