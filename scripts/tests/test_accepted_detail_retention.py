import copy
import gzip
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import compact_accepted_day_details as operation
from algobench import formal_accepted_detail_retention as m


def test_summary_keeps_identity_and_exactness_digests():
    value = dict(date="2024-01-02",status="success",expected_codes=["000001"],formal_columns=["f1"],
        stock_proxy_bank_telemetry=[dict(code="000001",huge="x"*100)],stock_day_phase_rows=[{}],
        stock_day_exactness_evidence=[dict(code="000001",stock_day_sha256="a"*64,response_winners=[1,2])])
    result = m.summarize(value,"telemetry",original_sha256="a"*64)
    assert result["expected_codes"] == value["expected_codes"]
    assert result["formal_columns"] == value["formal_columns"]
    assert result["stock_day_exactness_identities"] == [dict(code="000001",stock_day_sha256="a"*64)]
    assert not set(m.DETAIL_FIELDS) & result.keys()
    assert "response_winners" in value["stock_day_exactness_evidence"][0]


def test_manifest_summary_preserves_scientific_counts_and_codes():
    result = m.summarize(dict(metadata=dict(entries={"kind":{"000001":dict(row_count=3,details=[1])}},date="2024-01-02",
        entry_metadata_pool={'identity':{'successful_stock_detail':'x'*10000}},entry_metadata_encoding='shared-v1'),components=[]),
                         "manifest",original_sha256="b"*64)
    assert result["metadata"]["entries_summary"] == dict(kind=dict(stocks=1,rows=3,codes=["000001"]))
    assert "entries" not in result["metadata"]
    assert 'entry_metadata_pool' not in result['metadata'] and 'entry_metadata_encoding' not in result['metadata']
    assert result['detail_retention']['retired_fields']['metadata.entry_metadata_pool']==1


def test_migration_requires_old_reference_and_current_physical_hash(tmp_path,monkeypatch):
    monkeypatch.setenv("SIRUI_ACCEPTED_DETAIL_REGISTRY",str(tmp_path))
    path=m.BANK+"old256/runs/2024-01-02/a/panel_win0930_0935/shards/date=2024-01-02.telemetry.json.gz"
    record=dict(schema=m.SCHEMA,path=path,category="telemetry",original_sha256="a"*64,summary_sha256="b"*64,
                original_bytes=100,summary_bytes=20,release_sha256="c"*64,acceptance_sha256="d"*64)
    m.publish_record(record)
    assert m.matches_identity(path,"a"*64,"b"*64)
    assert not m.matches_identity(path,"e"*64,"b"*64)
    assert not m.matches_identity(path,"a"*64,"e"*64)
    assert m.readback_hash(path,"a"*64)=="b"*64
    changed=json.loads(m.control_path(path).read_text());changed["summary_sha256"]="e"*64
    m.control_path(path).write_text(json.dumps(changed))
    with pytest.raises(ValueError):m.matches_identity(path,"a"*64,"e"*64)


def test_unapproved_artifacts_cannot_be_summarized():
    for path in (m.BANK+"model328/panel.parquet",m.BANK+"old256/runs/2024-01-02/a/../panel_win0930_0935/shards/date=2024-01-02.telemetry.json.gz",
                 m.BANK.replace("full-601d-20261012T1420Z","other")+"old256/runs/2024-01-02/a/panel_win0930_0935/shards/date=2024-01-02.telemetry.json.gz"):
        with pytest.raises(ValueError):m.category(path)


@pytest.mark.parametrize('suffix', ['20260230T103000Z/factor-bank/', '20261026T256000Z/factor-bank/',
    '20261026T103000Z/factor-bank/other/', '20261026T103000Z/../factor-bank/', '20261026T1030Z/factor-bank/'])
def test_v3_namespace_requires_an_exact_valid_utc_root(suffix):
    root=m.CURRENT_PRODUCTION_PREFIX+suffix
    assert not m.approved_bank(root)
    with pytest.raises(ValueError):
        m.category(root+'old256/runs/2024-01-02/a/panel_win0930_0935/shards/date=2024-01-02.telemetry.json.gz')


def test_put_request_signs_body_and_conditional_identity(monkeypatch):
    import cleanup_wangly_s3 as client
    value=object.__new__(client.Objects)
    value.endpoint="http://example.invalid";value.access="test";value.secret="test";value.timeout=1
    observed=[]
    def opened(request,timeout):observed.append(request);return BytesIO(b"")
    monkeypatch.setattr(client.urllib.request,"urlopen",opened)
    with value.request("PUT","/wangly/task/control",data=b"summary",headers={"If-Match":"old-etag"}) as response:response.read()
    assert observed[0].data==b"summary"
    assert observed[0].get_header("If-match")=="old-etag"
    assert observed[0].get_header("X-amz-content-sha256")==hashlib.sha256(b"summary").hexdigest()


@pytest.mark.parametrize("audit_mode", ["full", "summary", "both"])
@pytest.mark.parametrize("bank",[m.BANK,m.PRODUCTION_BANK,m.CURRENT_PRODUCTION_PREFIX+'20261026T103000Z/factor-bank/'])
@pytest.mark.parametrize("crash_after_put",[False,True])
@pytest.mark.parametrize("storage",["s3","ext4"])
def test_complete_day_replacement_preserves_values_and_resumes_after_put(tmp_path,monkeypatch,crash_after_put,storage,bank,audit_mode):
    monkeypatch.setattr(m,"BANK",bank)
    monkeypatch.setattr(os,"getgid",lambda:1007,raising=False)
    monkeypatch.setattr(Path,"home",classmethod(lambda cls:tmp_path))
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from test_release_model328_order_audits import certificate
    import release_model328_order_audits as release_module
    from algobench import formal_order_audit_retention as old_policy
    release=certificate()
    oldbase=release["factor_bank_root"]
    release=json.loads(json.dumps(release).replace(oldbase,m.BANK.rstrip("/")))
    for target in release["targets"]:
        target["identity"]["key"]=target["identity"]["key"].replace(oldbase.removeprefix(operation.MOUNT),m.BANK.rstrip("/").removeprefix(operation.MOUNT))
    raw=release["raw_root"];day=release["date"]
    manifest_path=release["bucket_root"]+"/manifest.json"
    telemetry_path=raw+f"/panel_win0930_0935/shards/date={day}.telemetry.json.gz"
    contents={manifest_path:json.dumps(dict(metadata=dict(entries={kind:{"000001":dict(row_count=2,details="x"*20000)}
        for kind in old_policy.AUDIT_KINDS}),components=[])).encode(),
        telemetry_path:gzip.compress(json.dumps(dict(date=day,status="success",expected_codes=["000001"],
            stock_proxy_bank_telemetry=[dict(code="000001",details=os.urandom(20000).hex())])).encode()),
        m.BANK+"accepted.parquet":b"frozen-factor-values"}
    original=copy.deepcopy(contents)
    release["retained"]=[dict(path=path,sha256=hashlib.sha256(body).hexdigest()) for path,body in contents.items()]
    release["original_acceptance"]=dict(path=m.BANK+"acceptance.json",sha256="d"*64)
    release["content_sha256"]=m.content_hash({k:v for k,v in release.items() if k!="content_sha256"})
    progress=dict(complete=True,prepared=None,certificate_sha256=release["content_sha256"],
        removed=[r["identity"]["key"] for r in release["targets"]],removed_bytes=12)
    state=tmp_path/"state";state.mkdir();(state/"progress.json").write_text(json.dumps(progress))
    monkeypatch.setenv("SIRUI_ACCEPTED_DETAIL_REGISTRY",str(tmp_path/"registry"))
    monkeypatch.setattr(release_module,"local_release_root",lambda root:state)
    monkeypatch.setattr(old_policy,"release_record",lambda root:release)
    class Client:
        crashed=False
        def head(self,key):
            body=contents[operation.MOUNT+key]
            return dict(key=key,bytes=len(body),uid="1007",mode="33152",etag=hashlib.sha256(body).hexdigest())
        def hash(self,identity):
            assert self.head(identity["key"])==identity
            return hashlib.sha256(contents[operation.MOUNT+identity["key"]]).hexdigest()
        def absent(self,key):return operation.MOUNT+key not in contents
        def delete(self,identity):
            assert self.head(identity["key"])==identity
            name=operation.MOUNT+identity["key"]
            assert hashlib.sha256(m.summary_payload(name)).hexdigest()==m.record(name)["summary_sha256"]
            del contents[name]
            if crash_after_put and not self.crashed:self.crashed=True;raise RuntimeError("crash after conditional DELETE")
        def request(self,method,path,headers,data=None):
            name=operation.MOUNT+path.removeprefix("/wangly/")
            assert headers["If-Match"]==self.head(path.removeprefix("/wangly/"))["etag"]
            if method=="PUT":
                assert m.record(name)["summary_sha256"]==hashlib.sha256(data).hexdigest()
                contents[name]=data
                if crash_after_put and not self.crashed:self.crashed=True;raise RuntimeError("crash after durable PUT")
                return BytesIO(b"")
            return BytesIO(contents[name])
    if audit_mode in ('summary', 'both'):
        from types import SimpleNamespace
        from algobench import formal_order_audit_storage as summary_policy
        monkeypatch.setattr(release_module, 'CleanupPublication', lambda *a: SimpleNamespace())
        bucket=json.loads(contents[manifest_path])
        entries = {} if audit_mode == 'summary' else bucket['metadata']['entries']
        entries['order_audit_summary']={'000001':dict(row_count=1,details='x'*20000)}
        bucket['metadata']['entries']=entries
        contents[manifest_path]=json.dumps(bucket).encode()
        original=copy.deepcopy(contents)
        release['retained']=[dict(path=path,sha256=hashlib.sha256(body).hexdigest()) for path,body in contents.items()]
        if audit_mode == 'summary':
            release.update(schema_version='accepted-order-audit-summary-completion-v1',status='verified_summary_retained',
                original_order_validation={'order_audit_storage':'summary'})
        else:
            release['original_full_order_validation']['order_audit_storage']='both'
        progress['certificate_sha256']=m.content_hash({k:v for k,v in release.items() if k!='content_sha256'})
        (state/'progress.json').write_text(json.dumps(progress))
        release['content_sha256']=m.content_hash({k:v for k,v in release.items() if k!='content_sha256'})
        monkeypatch.setattr(summary_policy,'summary_completion',lambda *a,**k:release)
        def checked_summary(bucket, audit, *, mode):
            assert mode == audit_mode
            return {'000001':{}}
        monkeypatch.setattr(summary_policy,'accepted_summary_inventory',checked_summary)
    client=Client()
    if crash_after_put:
        with pytest.raises(RuntimeError):operation.compact_day(release,client,tmp_path/"scratch",check_references=False,storage=storage)
    receipt=operation.compact_day(release,client,tmp_path/"scratch",check_references=False,storage=storage)
    assert receipt["complete"] and receipt["preserved_verified"]==3
    assert contents[m.BANK+"accepted.parquet"]==original[m.BANK+"accepted.parquet"]
    for row in receipt["artifacts"]:
        assert row["original_sha256"]==hashlib.sha256(original[row["path"]]).hexdigest()
        payload=m.summary_payload(row["path"]) if storage=="ext4" else contents[row["path"]]
        assert len(payload)<len(original[row["path"]])
        if storage=="ext4":assert row["path"] not in contents
    from algobench.formal_panel import resolve_day_manifest
    class Publisher:
        def readback_sha256(self,path):return hashlib.sha256(contents[str(path).replace("\\","/")]).hexdigest()
        def stage_verified(self,path,destination,expected_sha256,maximum_bytes):
            body=contents[str(path).replace("\\","/")]
            assert hashlib.sha256(body).hexdigest()==expected_sha256 and len(body)<=maximum_bytes
            destination.write_bytes(body)
    reference=dict(date=day,manifest_reference=dict(path=telemetry_path,
        sha256=hashlib.sha256(original[telemetry_path]).hexdigest(),compression="gzip"))
    resolved=resolve_day_manifest(reference,object_publication=Publisher(),staging_root=tmp_path/"reader")
    assert resolved["expected_codes"]==["000001"] and resolved["detail_retention"]["schema"]==m.SCHEMA
    if storage=="ext4":m.payload_path(telemetry_path).write_bytes(m.summary_payload(telemetry_path)+b"tampering")
    else:contents[telemetry_path]+=b"tampering"
    with pytest.raises(ValueError):resolve_day_manifest(reference,object_publication=Publisher(),staging_root=tmp_path/"reader")
