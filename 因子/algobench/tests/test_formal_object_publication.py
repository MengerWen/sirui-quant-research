import hashlib
from pathlib import Path
import shutil
import subprocess
import io

import pytest

from algobench.prescreen_runtime import ObjectPublication, publish_file


@pytest.mark.parametrize('native',[False,True])
def test_gzip_json_keeps_numbers_and_hashes_stored_bytes(tmp_path,monkeypatch,native):
    import gzip,json,math
    from types import SimpleNamespace
    value={'id':2**54+1,'value':-0.,'missing':None,'text':'沪市'}
    encoded=gzip.compress(json.dumps(value,ensure_ascii=False).encode(),mtime=0)
    from algobench.artifact_io import _ObjectControlReader
    publication=ObjectPublication(str(tmp_path),'quota/wenjie',native_control_reads=native)
    class Objects:
        def head(self,key):return dict(key=key,bytes=len(encoded),etag='fixed')
        def request(self,method,path,*,headers):
            assert (method,path,headers)==('GET','/wenjie/day.json.gz',{'If-Match':'fixed'})
            return io.BytesIO(encoded)
    reader=_ObjectControlReader(publication,Objects())
    monkeypatch.setattr(ObjectPublication,'_native_reader',lambda self:reader)
    def run(command,**kwargs):
        assert command[-1]=='quota/wenjie/day.json.gz'
        return SimpleNamespace(returncode=0,stdout=encoded)
    monkeypatch.setattr(subprocess,'run',run)
    observed,digest=publication.read_json(tmp_path/'day.json.gz',with_sha256=True)
    assert observed==value and math.copysign(1.,observed['value'])==-1.
    assert digest==hashlib.sha256(encoded).hexdigest()


@pytest.mark.parametrize('bucket',['wenjie','wangly'])
def test_verified_control_reads_check_remote_identity_and_keep_return_values_independent(tmp_path,bucket):
    import json
    from algobench.artifact_io import _ObjectControlReader
    class Objects:
        data = b'{"nested":{"value":1}}'
        reads = 0
        def head(self, key):
            return dict(key=key, bytes=len(self.data), etag=hashlib.sha256(self.data).hexdigest())
        def request(self, method, path, *, headers):
            assert method == 'GET' and headers['If-Match'] == self.head(path.split('/'+bucket+'/')[1])['etag']
            self.reads += 1
            return io.BytesIO(self.data)
    objects = Objects()
    publication = ObjectPublication(str(tmp_path), 'alias/'+bucket)
    reader = _ObjectControlReader(publication, objects)
    path = tmp_path/'owned/control.json'
    digest = reader.readback_sha256(path)
    first = reader.read_json(path)
    first['nested']['value'] = 99
    assert reader.read_json(path) == json.loads(objects.data)
    assert digest == hashlib.sha256(objects.data).hexdigest() and objects.reads == 1
    assert reader.readback_sha256(path) == digest
    assert objects.reads == 2
    objects.data = b'{"nested":{"value":2}}'
    assert reader.read_json(path)['nested']['value'] == 2
    assert objects.reads == 3


def test_verified_reference_hash_reuses_only_the_current_object_identity(tmp_path):
    from algobench.artifact_io import _ObjectControlReader

    class Publication(ObjectPublication):
        native_readback_max_bytes = 4096

    class Objects:
        data = b"first"
        reads = 0

        def head(self, key):
            return dict(key=key, bytes=len(self.data), etag=hashlib.sha256(self.data).hexdigest(),
                        modified="today", uid="44", mode="33152")

        def request(self, method, path):
            assert (method, path) == ("GET", "/bucket/owned/panel.parquet")
            self.reads += 1
            response = io.BytesIO(self.data)
            response.status = 200
            response.headers = {"Content-Length": str(len(self.data)), "ETag": self.head("owned/panel.parquet")["etag"],
                                "Last-Modified": "today", "x-amz-meta-uid": "44", "x-amz-meta-mode": "33152"}
            return response

    path = tmp_path / "owned" / "panel.parquet"
    objects = Objects()
    reader = _ObjectControlReader(Publication(str(tmp_path), "alias/bucket"), objects)
    assert reader.readback_sha256(path) == reader.verified_reference_sha256(path)
    assert objects.reads == 1
    objects.data = b"later"
    expected = hashlib.sha256(objects.data).hexdigest()
    assert reader.verified_reference_sha256(path) == expected
    assert objects.reads == 2
    assert reader.readback_sha256(path) == expected
    assert objects.reads == 3


def test_native_run_identity_uses_a_conditional_object_create(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace

    from algobench.artifact_io import _ObjectControlReader

    payload = b'{"run":"first"}'
    local = tmp_path / "identity.json"
    local.write_bytes(payload)
    calls = []

    def request(method, path, *, data, headers):
        assert method == "PUT" and path == "/bucket/attempt/run_identity.json"
        assert data == payload and headers["If-None-Match"] == "*"
        calls.append(path)
        return io.BytesIO()

    monkeypatch.setattr(os, "getuid", lambda: 1005, raising=False)
    monkeypatch.setattr(os, "getgid", lambda: 1005, raising=False)
    reader = _ObjectControlReader(ObjectPublication(str(tmp_path), "alias/bucket"),
                                  SimpleNamespace(request=request))
    reader.upload_control_file(local, tmp_path / "attempt/run_identity.json", create_only=True)
    assert calls == ["/bucket/attempt/run_identity.json"]


@pytest.mark.parametrize("suffix,content_type", [
    (".parquet", "application/vnd.apache.parquet"), (".npz", "application/zip")])
def test_shanghai_small_data_publication_returns_verified_payload_hash(
        tmp_path, monkeypatch, suffix, content_type):
    import os
    from algobench.artifact_io import _ObjectControlReader

    class Publication(ObjectPublication):
        native_parquet_uploads = True
        native_npz_uploads = True
        native_readback_max_bytes = 16 * 1024**2

    objects = {}
    uploaded_key = "output/day" + suffix

    def request(method, path, **kwargs):
        assert path == f"/wenjie/{uploaded_key}"
        if method == "PUT":
            assert kwargs["headers"]["Content-Type"] == content_type
            objects[uploaded_key] = kwargs["data"]
            return io.BytesIO()
        assert method == "GET"
        receipt = head(uploaded_key)
        response = io.BytesIO(objects[uploaded_key])
        response.status = 200
        response.headers = {"Content-Length": str(receipt["bytes"]), "ETag": receipt["etag"],
            "Last-Modified": receipt["modified"], "x-amz-meta-uid": receipt["uid"],
            "x-amz-meta-mode": receipt["mode"]}
        return response

    def head(key):
        payload = objects[key]
        return dict(key=key, bytes=len(payload), etag=hashlib.sha256(payload).hexdigest(),
            modified="today", uid="1005", mode="33152")

    from types import SimpleNamespace
    source = tmp_path / ("test" + suffix)
    source.write_bytes(b"known complete payload")
    publication = Publication(str(tmp_path), "quota/wenjie", native_control_reads=True)
    reader = _ObjectControlReader(publication, SimpleNamespace(request=request, head=head))
    monkeypatch.setattr(Publication, "_native_reader", lambda self: reader)
    monkeypatch.setattr(os, "getuid", lambda: 1005, raising=False)
    monkeypatch.setattr(os, "getgid", lambda: 1005, raising=False)
    digest = publish_file(source, tmp_path / uploaded_key, object_publication=publication, prepare_parent=False)
    assert digest == hashlib.sha256(source.read_bytes()).hexdigest()


def test_native_metadata_reads_size_and_direct_json_records_without_mount_probes(tmp_path, monkeypatch):
    from types import SimpleNamespace
    publisher = ObjectPublication(str(tmp_path), 'company/bucket', native_control_reads=True)
    target = tmp_path/'owned/facts.tar'
    requests = []
    class Objects:
        def head(self, key):
            assert key == 'owned/facts.tar'
            return {'bytes': 12345}
        def page(self, prefix, *, token, limit):
            requests.append((prefix, token, limit))
            assert prefix == 'owned/retries/' and limit == 1000
            if token is None:
                return {'rows': [{'key': prefix+'a.json'}, {'key': prefix+'nested/b.json'}],
                    'complete': False, 'next_token': 'next'}
            return {'rows': [{'key': prefix+'c.json'}], 'complete': True}
    reader = SimpleNamespace(objects=Objects(), key=lambda path: publisher.target(path).split('/', 2)[2])
    monkeypatch.setattr(ObjectPublication, '_native_reader', lambda self: reader)
    def reject(*args, **kwargs):
        raise AssertionError('原生元数据不应探测挂载路径')
    monkeypatch.setattr(Path, 'stat', reject)
    assert publisher.object_size(target) == 12345
    assert publisher.json_paths(tmp_path/'owned/retries') == [tmp_path/'owned/retries/a.json', tmp_path/'owned/retries/c.json']
    assert len(requests) == 2


@pytest.mark.parametrize('fault', [None, 'range', 'short', 'long', 'status', 'identity'])
@pytest.mark.parametrize('bucket',['wenjie','wangly'])
def test_parallel_readback_hashes_every_byte_in_order_and_rejects_transport_changes(fault,bucket):
    from algobench.artifact_io import _parallel_object_sha256
    import threading
    data = bytes(range(253)) * 31
    identity = dict(key='outputs/owned/facts.tar', bytes=len(data), etag='immutable')
    requests = []
    lock = threading.Lock()
    class Response(io.BytesIO):
        def __init__(self, start, stop):
            payload = data[start:stop]
            if fault == 'short':payload = payload[:-1]
            if fault == 'long':payload += b'x'
            super().__init__(payload)
            self.status = 200 if fault == 'status' else 206
            self.headers = {'Content-Range': 'wrong' if fault == 'range' else f'bytes {start}-{stop-1}/{len(data)}'}
    class Objects:
        def head(self, key):
            assert key == identity['key']
            return {**identity, 'etag':'changed'} if fault == 'identity' and requests else dict(identity)
        def request(self, method, path, *, headers):
            assert method == 'GET' and path == '/'+bucket+'/' + identity['key']
            assert headers['If-Match'] == identity['etag']
            start, end = map(int, headers['Range'].removeprefix('bytes=').split('-'))
            with lock:requests.append((start, end+1))
            return Response(start, end+1)
    if fault:
        with pytest.raises(ValueError, match='range|identity'):
            _parallel_object_sha256(Objects(), identity, range_bytes=317, workers=4,bucket=bucket)
    else:
        assert _parallel_object_sha256(Objects(), identity, range_bytes=317, workers=4,bucket=bucket) == hashlib.sha256(data).hexdigest()
        assert sorted(requests) == [(start, min(start+317,len(data))) for start in range(0,len(data),317)]


@pytest.mark.parametrize('fault', [None, 'hash', 'limit', 'identity'])
def test_native_stage_reuses_complete_range_readback_and_removes_unverified_bytes(tmp_path, monkeypatch, fault):
    from algobench.artifact_io import _ObjectControlReader
    data = bytes(range(251)) * 73
    identity = dict(key='owned/day_pack.arrow', bytes=len(data), etag='fixed')
    reads = []
    class Response(io.BytesIO):
        def __init__(self, start, end):
            super().__init__(data[start:end+1])
            self.status = 206
            self.headers = {'Content-Range': f'bytes {start}-{end}/{len(data)}'}
    class Objects:
        def head(self, key):
            assert key == identity['key']
            return {**identity, 'etag': 'changed'} if reads and fault == 'identity' else dict(identity)
        def request(self, method, path, *, headers):
            assert method == 'GET' and path == '/wangly/'+identity['key']
            assert headers['If-Match'] == 'fixed'
            start, end = map(int, headers['Range'].removeprefix('bytes=').split('-'))
            reads.append((start, end))
            return Response(start, end)
    publisher = ObjectPublication(str(tmp_path), 'sirui-wangly/wangly', native_control_reads=True)
    reader = _ObjectControlReader(publisher, Objects())
    monkeypatch.setattr(ObjectPublication, '_native_reader', lambda self: reader)
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('原生回读不启动命令行客户端'))
    destination = tmp_path/'hot/day_pack.arrow'
    digest = '0'*64 if fault == 'hash' else hashlib.sha256(data).hexdigest()
    limit = len(data)-1 if fault == 'limit' else len(data)
    if fault:
        with pytest.raises(ValueError):
            publisher.stage_verified(tmp_path/'owned/day_pack.arrow', destination,
                expected_sha256=digest, maximum_bytes=limit)
        assert not destination.exists()
    else:
        assert publisher.stage_verified(tmp_path/'owned/day_pack.arrow', destination,
            expected_sha256=digest, maximum_bytes=limit) == len(data)
        assert destination.read_bytes() == data


def test_object_json_identity_hashes_the_same_read_bytes(tmp_path, monkeypatch):
    import json
    payload = json.dumps({"generation_id": "owned", "text": "深市"}, ensure_ascii=False).encode() + b"\n"
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=payload)
    monkeypatch.setattr(subprocess, "run", run)
    publisher = ObjectPublication(str(tmp_path / "mount"), "company/bucket")
    target = tmp_path / "mount/manifest.json"
    value, digest = publisher.read_json(target, with_sha256=True)
    assert value == json.loads(payload) and digest == hashlib.sha256(payload).hexdigest()
    assert len(calls) == 1 and calls[0] == ["mc", "cat", "company/bucket/manifest.json"]


@pytest.mark.parametrize("exit_code", [0, 1])
def test_object_upload_passes_closed_file_and_account_attributes(tmp_path, monkeypatch, exit_code):
    import algobench.prescreen_runtime as module
    import stat
    monkeypatch.setattr(module.os, "getuid", lambda: 1007, raising=False)
    monkeypatch.setattr(module.os, "getgid", lambda: 1007, raising=False)
    source = tmp_path / "local file.parquet"
    source.write_bytes(b"immutable object")
    publisher = ObjectPublication(str(tmp_path / "mount"), "company/bucket")
    target = tmp_path / "mount/outputs/object.parquet"
    def run(argv, **kwargs):
        assert argv == ["mc", "cp", "--quiet", "--attr",
                        f"uid=1007;gid=1007;mode={stat.S_IFREG | 0o600}",
                        "--disable-multipart",
                        str(source.absolute()), "company/bucket/outputs/object.parquet"]
        assert kwargs == {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        assert source.read_bytes() == b"immutable object"
        return subprocess.CompletedProcess(argv, exit_code)
    monkeypatch.setattr(subprocess, "run", run)
    if exit_code:
        with pytest.raises(RuntimeError, match="upload failed"):
            publisher.upload(source, target)
    else:
        publisher.upload(source, target)
    assert source.read_bytes() == b"immutable object"


@pytest.mark.parametrize("writer", ["canonical_json", "panel_json", "panel_gzip", "panel_parquet"])
@pytest.mark.parametrize("corrupt", [False, True])
def test_existing_encoders_stage_identical_bytes_and_keep_failed_evidence(tmp_path, monkeypatch, writer, corrupt):
    import os
    import pandas as pd
    from algobench.ml.artifacts import atomic_write_json
    from algobench.formal_panel import _atomic_write_json, _atomic_write_parquet
    suffix = ".parquet" if writer == "panel_parquet" else ".json.gz" if writer == "panel_gzip" else ".json"
    expected = tmp_path / ("expected" + suffix)
    payload = {"large": 2**63+1, "missing": None, "text": "深市", "date": "2025-11-18"}
    frame = pd.DataFrame({"id": [2**63+1, 7], "score": [float("nan"), .25]})
    def encode(path, **kwargs):
        if writer == "canonical_json": return atomic_write_json(path, payload, **kwargs)
        if writer == "panel_parquet": return _atomic_write_parquet(frame, path, **kwargs)
        return _atomic_write_json(payload, path, **kwargs)
    encode(expected)
    data = expected.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    mount, hot = tmp_path / "mount", tmp_path / "hot"
    target = mount / "result" / ("evidence" + suffix)
    uploaded, calls = [], []
    class Publisher(ObjectPublication):
        def upload(self, source, target):
            calls.append("upload")
            uploaded.append(Path(source))
            assert source.read_bytes() == data
        def readback_sha256(self, target):
            calls.append("readback")
            return "0"*64 if corrupt else digest
    publisher = Publisher(str(mount), "company/bucket")
    original_replace = os.replace
    def local_replace(source, destination):
        assert not Path(destination).is_relative_to(mount)
        return original_replace(source, destination)
    monkeypatch.setattr(os, "replace", local_replace)
    if corrupt:
        with pytest.raises(ValueError, match="readback mismatch"):
            encode(target, object_publication=publisher, staging_root=hot)
        assert uploaded[0].read_bytes() == data
    else:
        assert encode(target, object_publication=publisher, staging_root=hot) == digest
        assert not uploaded[0].exists()
        assert not list(hot.iterdir())
    assert calls == ["upload", "readback"]


def test_object_encoding_requires_local_owned_staging(tmp_path):
    from algobench.ml.artifacts import atomic_write_json
    publisher = ObjectPublication(str(tmp_path / "mount"), "company/bucket")
    target = tmp_path / "mount/file.json"
    with pytest.raises(ValueError, match="owned local staging"):
        atomic_write_json(target, {}, object_publication=publisher)
    with pytest.raises(ValueError, match="outside"):
        atomic_write_json(target, {}, object_publication=publisher, staging_root=tmp_path / "mount/hot")


@pytest.mark.parametrize("fault", [None, "hash", "limit", "readback"])
def test_bounded_object_stage_keeps_only_complete_verified_bytes(tmp_path, monkeypatch, fault):
    data = bytes(range(256)) * 5000
    class Process:
        def __init__(self, argv, **kwargs):
            assert argv == ["mc", "cat", "company/bucket/object.parquet"]
            assert kwargs["stderr"] == subprocess.DEVNULL
            self.stdout = io.BytesIO(data)
        def __enter__(self): return self
        def __exit__(self, *args): self.stdout.close()
        def wait(self): return 1 if fault == "readback" else 0
        def kill(self): pass
    monkeypatch.setattr(subprocess, "Popen", Process)
    publisher = ObjectPublication(str(tmp_path), "company/bucket")
    destination = tmp_path / "hot/new.parquet"
    digest = "0"*64 if fault == "hash" else hashlib.sha256(data).hexdigest()
    limit = len(data)-1 if fault == "limit" else len(data)
    if fault:
        with pytest.raises((ValueError, RuntimeError)):
            publisher.stage_verified(tmp_path / "object.parquet", destination,
                                     expected_sha256=digest, maximum_bytes=limit)
        assert not destination.exists()
    else:
        assert publisher.stage_verified(tmp_path / "object.parquet", destination,
                                       expected_sha256=digest, maximum_bytes=limit) == len(data)
        assert destination.read_bytes() == data
        with pytest.raises(ValueError, match="new bounded destination"):
            publisher.stage_verified(tmp_path / "object.parquet", destination,
                                     expected_sha256=digest, maximum_bytes=limit)


@pytest.mark.parametrize("listing_code,listing_output,missing", [
    (0, b"", True), (1, b"", False), (0, b'{"status":"success"}', False),
])
def test_optional_object_read_uses_exact_key_absence_evidence(tmp_path, monkeypatch,
                                                            listing_code, listing_output, missing):
    calls = []
    def run(argv, **kwargs):
        calls.append(argv[1])
        if argv[1] == "cat": return subprocess.CompletedProcess(argv, 1, b"")
        if argv[1] == "stat":
            return subprocess.CompletedProcess(argv, 1, b'{"status":"error","error":{"cause":{"error":{}}}}')
        assert argv == ["mc", "ls", "--json", "company/bucket/missing.json"]
        return subprocess.CompletedProcess(argv, listing_code, listing_output)
    monkeypatch.setattr(subprocess, "run", run)
    publisher = ObjectPublication(str(tmp_path), "company/bucket")
    if missing:
        assert publisher.read_json(tmp_path / "missing.json", optional=True) is None
    else:
        with pytest.raises(RuntimeError, match="readback failed"):
            publisher.read_json(tmp_path / "missing.json", optional=True)
    assert calls == ["cat", "stat", "ls"]


def test_object_publication_maps_only_owned_mount_descendants(tmp_path):
    publisher = ObjectPublication(str(tmp_path), "company/bucket")
    assert publisher.target(tmp_path / "outputs/day.parquet") == "company/bucket/outputs/day.parquet"
    for target in (tmp_path, tmp_path.parent / "outside"):
        with pytest.raises(ValueError):
            publisher.target(target)
    for prefix in ("https://user:password@host", "alias/bucket/../elsewhere", "alias", "/bucket"):
        with pytest.raises(ValueError):
            ObjectPublication(str(tmp_path), prefix)


@pytest.mark.parametrize("corrupt", [False, True])
def test_object_publication_requires_complete_remote_readback_before_release(tmp_path, corrupt):
    source, target = tmp_path / "source", tmp_path / "durable/target"
    source.write_bytes(bytes(range(256))*100)
    calls = []
    class Publisher:
        def upload(self, source, target):
            calls.append("upload")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        def readback_sha256(self, target):
            calls.append("readback")
            data = target.read_bytes()
            return hashlib.sha256(data[:-1] if corrupt else data).hexdigest()
    timings = {}
    if corrupt:
        with pytest.raises(ValueError, match="readback mismatch"):
            publish_file(source, target, object_publication=Publisher(), remove_source=True)
        assert source.is_file()
    else:
        digest = publish_file(source, target, object_publication=Publisher(), remove_source=True, timings=timings)
        assert digest == hashlib.sha256(target.read_bytes()).hexdigest()
        assert not source.exists()
        assert set(timings) == {"source_hash_seconds", "copy_seconds", "readback_hash_seconds"}
    assert calls == ["upload", "readback"]


def test_direct_object_publication_uses_namespace_without_mount_metadata(tmp_path, monkeypatch):
    mount = tmp_path / "mount"
    source = tmp_path / "local.parquet"
    source.write_bytes(b"complete immutable object")
    target = mount / "outputs/new/day.parquet"
    publisher = ObjectPublication(str(mount), "company/bucket")
    objects = {}
    resolve, mkdir = Path.resolve, Path.mkdir

    def owned_namespace(path):
        return path == mount or mount in path.parents

    def resolve_local(path, *args, **kwargs):
        if owned_namespace(path):
            raise AssertionError("object locator must not resolve through the mount")
        return resolve(path, *args, **kwargs)

    def mkdir_local(path, *args, **kwargs):
        if owned_namespace(path):
            raise AssertionError("object upload must not create mount directories")
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_local)
    monkeypatch.setattr(Path, "mkdir", mkdir_local)
    monkeypatch.setattr(ObjectPublication, "upload", lambda self, src, dst:
        objects.__setitem__(self.target(dst), src.read_bytes()))
    monkeypatch.setattr(ObjectPublication, "readback_sha256", lambda self, dst:
        hashlib.sha256(objects[self.target(dst)]).hexdigest())
    digest = publish_file(source, target, object_publication=publisher, remove_source=True, prepare_parent=False)
    assert digest == hashlib.sha256(b"complete immutable object").hexdigest()
    assert objects == {"company/bucket/outputs/new/day.parquet": b"complete immutable object"}
    assert not source.exists()
    with pytest.raises(ValueError):
        publisher.target(mount / ".." / "outside")


def test_mapping_preflight_binds_client_and_existing_reference(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import algobench.formal_raw_bank_startup as startup
    mount = tmp_path / "mount"
    mount.mkdir()
    reference = mount / "accepted.json"
    reference.write_text('{"source":"accepted"}')
    executable = tmp_path / "mc"
    executable.write_bytes(b"test-client")
    publisher = ObjectPublication(str(mount), "company/bucket", str(executable))
    monkeypatch.setattr(startup, "object_publication_settings", lambda args: publisher)
    monkeypatch.setattr(startup, "rqdata_batch_manifest_path", lambda root: reference)
    monkeypatch.setattr(ObjectPublication, "readback_sha256", lambda self, path: hashlib.sha256(Path(path).read_bytes()).hexdigest())
    cfg = SimpleNamespace(output_root=mount)
    args = SimpleNamespace(output_root=mount / "new")
    result = startup.object_publication_identity(cfg, args)
    assert result["remote_mapping_verified"]
    assert result["mapping_reference"] == startup.file_identity(reference)
    assert result["client"] == startup.file_identity(executable)
    monkeypatch.setattr(ObjectPublication, "readback_sha256", lambda self, path: "0"*64)
    with pytest.raises(ValueError, match="mount mapping"):
        startup.object_publication_identity(cfg, args)
