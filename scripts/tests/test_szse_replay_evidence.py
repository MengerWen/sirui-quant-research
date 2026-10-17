from pathlib import Path
import gzip
import json
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from export_szse_replay_evidence import public_summary,export,sha,resting_inventory


def test_public_summary_preserves_counts_and_drops_private_axes():
    value=dict(counts=dict(passive_price=2),records=[dict(order_id=77)],
        raw_samples=[dict(private='private-source-row')],nested=dict(values=[1,2],source_sha='abc'))
    assert public_summary(value)==dict(counts=dict(passive_price=2),nested=dict(source_sha='abc'))


def test_resting_inventory_separates_cutoff_balance_from_lost_market_inventory():
    fixed=dict(source_quantity=1000,traded_legs_quantity=300,cancelled_quantity=100,
        final_resting_quantity=500,final_unrested_quantity=100,conservation_violations=0)
    rows=[dict(code='000001',status='complete',validation=dict(
        original=dict(final_unrested_quantity=150),AC=fixed)),
        dict(code='302132',status='known_reference_gap')]
    result=resting_inventory(rows,{'000001':dict(cutoff_unpublished_quantity=100)})
    assert len(result)==1
    assert result[0]['original_final_unrested_quantity']==150
    assert result[0]['AC_final_unrested_quantity']==100
    assert result[0]['AC_unexplained_unrested_quantity']==0
    assert result[0]['AC_aggregate_balance_error']==0


def test_evidence_export_is_readback_verified_and_never_exports_source_samples(tmp_path):
    root=tmp_path/'source';root.mkdir();out=tmp_path/'public'
    source=dict(schema='test',date='2026-06-30',active_orders=3,invalid_blocks=0,
        records=[dict(order_id=77)],raw_samples=[dict(private='private-source-row')])
    (root/'continuity-full.json.gz').write_bytes(gzip.compress(json.dumps(source).encode()))
    for _ in range(2):
        result=export(root,out)
        assert result['files']>0
        assert all(b'private-source-row' not in p.read_bytes() for p in out.iterdir())
        inventory=json.loads((out/'inventory.json').read_text())
        assert 'inventory.json' not in [r['file'] for r in inventory['files']]
        assert all(sha(out/r['file'])==r['sha256'] for r in inventory['files'])
