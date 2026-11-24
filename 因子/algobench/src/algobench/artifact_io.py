"""文件协议、版本读取和派生产物发布的公共实现。"""
from pathlib import Path
import hashlib
import gzip
import json
import os
import subprocess
import shutil
import stat
import re
from dataclasses import dataclass
from contextlib import contextmanager
from time import perf_counter
from uuid import uuid4
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
from collections import deque, OrderedDict
from copy import deepcopy
from threading import Lock
from typing import ClassVar
from .object_reference_barrier import publication_operation


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, value: object, *, allow_nan=True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=allow_nan) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def write_label_manifest_json(payload, path: Path) -> None:
    """保留标签清单格式：排序键、无末尾换行、固定同目录临时名。

    调用方须串行写同一目标。保留旧协议的异常传播和失败临时文件，
    不提供 fsync、回读或 S3FS 原子性保证。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    os.replace(temporary, path)


def write_plain_parquet(frame, path: Path) -> None:
    """复用既有无索引 Parquet 写入；同一目标需由调用方串行提交。

    固定临时名、replace 与失败遗留均保持原合同；不增加发布或持久化保证。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    frame.to_parquet(temporary, index=False)
    temporary.replace(path)


def git_revision(repo) -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=repo, text=True
    ).strip()


@dataclass(frozen=True)
class ObjectPublication:
    mount_root: str
    prefix: str
    executable: str = "mc"
    single_put_max_bytes: int = 512 * 1024**2
    native_control_reads: bool = False
    native_parquet_uploads: ClassVar[bool] = False
    native_npz_uploads: ClassVar[bool] = False
    native_readback_max_bytes: ClassVar[int] = 0

    @classmethod
    def for_path(cls, path):
        value = os.path.abspath(os.path.expanduser(os.fspath(path)))
        if os.name == "posix" and value.startswith("/home/wangly/hdd-store/"):
            return cls("/home/wangly/hdd-store", "sirui-wangly/wangly", native_control_reads=True)
        if os.name == "posix" and value.startswith("/home/wenjie/hdd-store/"):
            return cls("/home/wenjie/hdd-store", "quota/wenjie", native_control_reads=True)
        return None

    def __post_init__(self):
        if not Path(self.mount_root).is_absolute() or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", self.prefix):
            raise ValueError("object publication requires an absolute mount and alias/bucket prefix")
        if (type(self.single_put_max_bytes) is not int
                or not 0 <= self.single_put_max_bytes <= 5 * 1024**3):
            raise ValueError("single PUT byte limit must be between zero and five GiB")
        if type(self.native_control_reads) is not bool:
            raise ValueError("native object control reads must be a boolean")
        if (self.native_parquet_uploads or self.native_npz_uploads) and not self.native_control_reads:
            raise ValueError("native data uploads require the native object reader")

    @lru_cache(maxsize=8)
    def _native_reader(self):
        if os.name != "posix":
            raise ValueError("native object reads require a canonical server mount and bucket")
        if (self.mount_root,self.prefix)==("/home/wangly/hdd-store","sirui-wangly/wangly"):
            from cleanup_precheck_prediction_exports import VersioningObjects
            objects=VersioningObjects()
        elif (self.mount_root,self.prefix)==("/home/wenjie/hdd-store","quota/wenjie"):
            from cleanup_s3_retired_trials import client
            objects=client('wenjie')
        else:
            raise ValueError("native object reads require a canonical server mount and bucket")
        return _ObjectControlReader(self,objects)

    def target(self, path):
        # 这里的路径标识对象键；命名空间校验不读取挂载缓存中的目录或符号链接。
        path = Path(os.path.abspath(path))
        relative = path.relative_to(Path(os.path.abspath(self.mount_root)))
        if not relative.parts:
            raise ValueError("object publication requires a file below the mount")
        return self.prefix + "/" + relative.as_posix()

    @publication_operation
    def readback_sha256(self, path):
        from .formal_large_artifact_retention import (ORIGINAL_BYTE_STATES, archived_record, original_stream,
            record, require_full, summary_payload)
        migrated = record(path)
        if migrated is not None and migrated['status'] in ORIGINAL_BYTE_STATES:
            self.target(path)
            archived = archived_record(path)
            if archived is not None:
                with original_stream(path, record_value=archived):
                    return archived['original_sha256']
        if migrated is not None and migrated['category'] == 'telemetry' and migrated['status'] == 'summarized':
            return hashlib.sha256(summary_payload(path)).hexdigest()
        require_full(path)
        suffix = Path(path).suffix
        control = suffix in {'.json', '.gz', '.jsonl', '.log'}
        native_data = (suffix == '.npz' and self.native_npz_uploads
                       or suffix == '.parquet' and self.native_parquet_uploads)
        if self.native_control_reads and (control or native_data or self.prefix != 'quota/wenjie'):
            return self._native_reader().readback_sha256(path)
        digest = hashlib.sha256()
        # stderr is discarded here: a client error can include configured
        # endpoint credentials; callers receive only the exit status and path.
        with subprocess.Popen([self.executable, "cat", self.target(path)],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            for block in iter(lambda: process.stdout.read(1024*1024), b""):
                digest.update(block)
            if process.wait():
                raise RuntimeError(f"object publication readback failed: {path}")
        return digest.hexdigest()

    @publication_operation
    def object_size(self, path):
        from .formal_large_artifact_retention import archived_record
        archived = archived_record(path)
        if archived is not None:
            self.target(path)
            return archived['original_bytes']
        if self.native_control_reads:
            reader = self._native_reader()
            return reader.objects.head(reader.key(path))['bytes']
        result = subprocess.run([self.executable, 'stat', '--json', self.target(path)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if result.returncode:
            raise RuntimeError(f'object metadata read failed: {path}')
        return int(json.loads(result.stdout)['size'])

    def directory_has_entries(self, directory):
        directory = Path(directory)
        if not self.native_control_reads:
            return directory.is_dir() and next(directory.iterdir(), None) is not None
        reader = self._native_reader()
        prefix = reader.key(directory / '__listing__').rsplit('/', 1)[0] + '/'
        page = reader.objects.page(prefix, token=None, limit=1)
        return bool(page['rows'] or page.get('children') or not page['complete'])

    def json_paths(self, directory):
        directory = Path(directory)
        if not self.native_control_reads:
            return sorted(directory.glob('*.json')) if directory.is_dir() else []
        reader = self._native_reader()
        prefix = reader.key(directory/'__listing__').rsplit('/', 1)[0]+'/'
        paths, token, tokens = [], None, set()
        while True:
            page = reader.objects.page(prefix, token=token, limit=1000)
            for row in page['rows']:
                if not row['key'].startswith(prefix):
                    raise ValueError('control metadata listing escaped its directory')
                relative = row['key'][len(prefix):]
                if '/' not in relative and relative.endswith('.json'):
                    paths.append(directory/relative)
            if page['complete']:
                return sorted(paths)
            token = page['next_token']
            if not token or token in tokens:
                raise ValueError('control metadata listing did not advance')
            tokens.add(token)

    @publication_operation
    def stage_verified(self, path, destination, *, expected_sha256, maximum_bytes):
        """Read a bounded immutable object once and verify its local bytes."""
        from .formal_trial_retention import require_full_artifact
        require_full_artifact(path)
        from .formal_large_artifact_retention import require_full
        require_full(path)
        destination = Path(destination)
        if destination.exists() or maximum_bytes <= 0:
            raise ValueError("object staging requires a new bounded destination")
        from .formal_large_artifact_retention import archived_record, original_stream
        archived = archived_record(path)
        if archived is not None:
            self.target(path)
            destination.parent.mkdir(parents=True, exist_ok=True)
            try:
                with original_stream(path, expected_sha256=expected_sha256, maximum_bytes=maximum_bytes,
                        record_value=archived) as source, destination.open('xb') as output:
                    shutil.copyfileobj(source, output, 1024*1024)
                if sha256(destination) != expected_sha256:
                    raise ValueError('restored object differs from its accepted content hash')
                return destination.stat().st_size
            except BaseException:
                destination.unlink(missing_ok=True)
                raise
        destination.parent.mkdir(parents=True, exist_ok=True)
        digest, size = hashlib.sha256(), 0
        try:
            if self.native_control_reads and self.prefix!='quota/wenjie':
                reader = self._native_reader()
                identity = reader.objects.head(reader.key(path))
                size = identity['bytes']
                if not 0 <= size <= maximum_bytes:
                    raise ValueError('object staging exceeds its component byte limit')
                with destination.open('xb') as output:
                    actual = (_parallel_object_sha256(reader.objects, identity, output=output,bucket=reader.bucket)
                        if size else reader.objects.hash(identity))
                if actual != expected_sha256:
                    raise ValueError('staged object differs from its accepted content hash')
                return size
            with destination.open("xb") as output, subprocess.Popen(
                    [self.executable, "cat", self.target(path)], stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL) as process:
                try:
                    for block in iter(lambda: process.stdout.read(1024*1024), b""):
                        size += len(block)
                        if size > maximum_bytes:
                            raise ValueError("object staging exceeds its component byte limit")
                        digest.update(block)
                        output.write(block)
                    if process.wait():
                        raise RuntimeError(f"object staging readback failed: {path}")
                except BaseException:
                    process.kill()
                    process.wait()
                    raise
            if digest.hexdigest() != expected_sha256:
                raise ValueError("staged object differs from its accepted content hash")
        except BaseException:
            destination.unlink(missing_ok=True)
            raise
        return size

    @publication_operation
    def read_json(self, path, *, optional=False, with_sha256=False):
        """Read small control records directly, independent of mount caching."""
        from .formal_trial_retention import summary_payload
        from .formal_large_artifact_retention import (ORIGINAL_BYTE_STATES, archived_record, original_stream,
            record as large_record, require_full, summary_payload as large_summary)
        migrated = large_record(path)
        if migrated is not None and migrated['status'] in ORIGINAL_BYTE_STATES:
            self.target(path)
            archived = archived_record(path)
            if archived is not None:
                with original_stream(path, record_value=archived) as source:
                    value = json.load(source)
                return (value, archived['original_sha256']) if with_sha256 else value
        if migrated is not None and migrated['category'] == 'telemetry' and migrated['status'] == 'summarized':
            raw = large_summary(path)
            value = json.loads(gzip.decompress(raw))
            return (value, hashlib.sha256(raw).hexdigest()) if with_sha256 else value
        require_full(path)
        summary = summary_payload(path)
        if summary is not None:
            value = json.loads(gzip.decompress(summary))
            return (value, hashlib.sha256(summary).hexdigest()) if with_sha256 else value
        compressed=Path(path).suffix=='.gz'
        if self.native_control_reads:
            return self._native_reader().read_json(path, optional=optional, with_sha256=with_sha256)
        result = subprocess.run([self.executable, "cat", self.target(path)], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
        if result.returncode:
            if optional:
                probe = subprocess.run([self.executable, "stat", "--json", self.target(path)],
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                try:
                    error = json.loads(probe.stdout).get("error", {})
                except (ValueError, AttributeError):
                    error = {}
                code = error.get("cause", {}).get("error", {}).get("Code")
                if code in {"NoSuchKey", "NoSuchObject", "NotFound"}:
                    return None
                # Some mc releases omit the S3 error code. A successful,
                # empty exact-key listing proves absence without interpreting
                # human-readable errors or swallowing connection failures.
                listing = subprocess.run([self.executable, "ls", "--json", self.target(path)],
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                if listing.returncode == 0 and not listing.stdout.strip():
                    return None
            raise RuntimeError(f"object control-record readback failed: {path}")
        value = json.loads(gzip.decompress(result.stdout) if compressed else result.stdout)
        return (value, hashlib.sha256(result.stdout).hexdigest()) if with_sha256 else value

    @publication_operation
    def upload(self, source, target):
        source = Path(source)
        binary_limit = min(16 * 1024**2, self.single_put_max_bytes)
        if self.native_control_reads and Path(target).suffix == source.suffix:
            if source.suffix in {'.json', '.jsonl', '.log'} and source.stat().st_size <= 4 * 1024**2:
                self._native_reader().upload_control_file(source, target)
                return
            if (self.native_parquet_uploads and binary_limit and source.suffix == '.parquet'
                    and source.stat().st_size <= binary_limit):
                self._native_reader().upload_parquet_file(source, target)
                return
            if (self.native_npz_uploads and binary_limit and source.suffix == '.npz'
                    and source.stat().st_size <= binary_limit):
                self._native_reader().upload_npz_file(source, target)
                return
        attributes = f"uid={os.getuid()};gid={os.getgid()};mode={stat.S_IFREG | 0o600}"
        arguments = [self.executable, "cp", "--quiet", "--attr", attributes]
        # 单日组件已有独立的大小准入及完整 GET/SHA；小对象不需要分片会话。
        if self.single_put_max_bytes and source.stat().st_size <= self.single_put_max_bytes:
            arguments.append("--disable-multipart")
        result = subprocess.run([*arguments, str(source.absolute()), self.target(target)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode:
            raise RuntimeError(f"object publication upload failed: {target}")


class _ObjectControlReader:
    """按发布器的桶映射读取，清理器的删除命名空间仍由清理器负责。"""
    def __init__(self, publication, objects):
        self.publication, self.objects = publication, objects
        self.bucket=publication.prefix.split('/')[1]
        self._verified_documents = OrderedDict()
        self._verified_digests = OrderedDict()
        self._documents_lock = Lock()

    def key(self, path):
        return self.publication.target(path).split("/", 2)[2]

    def upload_control_file(self, source, target, *, create_only=False):
        content_types = {'.json': 'application/json', '.jsonl': 'application/x-ndjson', '.log': 'text/plain'}
        suffix = Path(source).suffix
        if suffix not in content_types or Path(target).suffix != suffix:
            raise ValueError("native control publication requires matching JSON, JSONL or log paths")
        self._upload_file(source, target, content_types[suffix], 4 * 1024**2,
                          "native control publication exceeds four MiB", create_only=create_only)

    def upload_parquet_file(self, source, target):
        if Path(source).suffix != '.parquet' or Path(target).suffix != '.parquet':
            raise ValueError("native Parquet publication requires matching Parquet paths")
        self._upload_file(source, target, "application/vnd.apache.parquet",
                          min(16 * 1024**2, self.publication.single_put_max_bytes),
                          "native Parquet publication exceeds the configured single PUT limit")

    def upload_npz_file(self, source, target):
        if Path(source).suffix != '.npz' or Path(target).suffix != '.npz':
            raise ValueError("native NPZ publication requires matching archive paths")
        self._upload_file(source, target, "application/zip",
                          min(16 * 1024**2, self.publication.single_put_max_bytes),
                          "native NPZ publication exceeds the configured single PUT limit")

    def _upload_file(self, source, target, content_type, max_bytes, oversize_message, *, create_only=False):
        key = self.key(target)
        with Path(source).open("rb") as handle:
            data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError(oversize_message)
        headers = {"Content-Type": content_type, "x-amz-meta-uid": str(os.getuid()),
                   "x-amz-meta-gid": str(os.getgid()), "x-amz-meta-mode": str(stat.S_IFREG | 0o600)}
        if create_only:
            headers["If-None-Match"] = "*"
        with self.objects.request("PUT", "/"+self.bucket+"/" + key, data=data, headers=headers) as response:
            response.read()

    def readback_sha256(self, path):
        limit = self.publication.native_readback_max_bytes
        if limit:
            digest = self._bounded_readback(path, limit)
            if digest is not None:
                return digest
        identity = self.objects.head(self.key(path))
        if Path(path).suffix == '.json':
            return self._verified_document(identity, refresh=True)[1]
        if identity['bytes'] < 64 * 1024**2:
            return self.objects.hash(identity)
        return _parallel_object_sha256(self.objects, identity,bucket=self.bucket)

    def verified_reference_sha256(self, path):
        identity = tuple(sorted(self.objects.head(self.key(path)).items()))
        with self._documents_lock:
            digest = self._verified_digests.get(identity)
            if digest is not None:
                self._verified_digests.move_to_end(identity)
                return digest
        return self.readback_sha256(path)

    def _bounded_readback(self, path, limit):
        """Validate the entire GET against the current identity of the same key."""
        key = self.key(path)
        with self.objects.request("GET", f"/{self.bucket}/{key}") as response:
            headers = response.headers
            size = int(headers["Content-Length"])
            if response.status != 200 or headers.get("Content-Range") is not None or size < 0 or not headers["ETag"]:
                raise ValueError("readback requires a complete object response")
            if size > limit:
                return None
            identity = dict(key=key, bytes=size, etag=headers["ETag"], modified=headers.get("Last-Modified"),
                            uid=headers.get("x-amz-meta-uid"), mode=headers.get("x-amz-meta-mode"))
            raw = response.read(size + 1)
        if len(raw) != size or self.objects.head(key) != identity:
            raise ValueError("complete readback size or object identity changed")
        digest = hashlib.sha256(raw).hexdigest()
        identity_key = tuple(sorted(identity.items()))
        with self._documents_lock:
            self._verified_digests[identity_key] = digest
            self._verified_digests.move_to_end(identity_key)
            while len(self._verified_digests) > 128:
                self._verified_digests.popitem(last=False)
        if Path(path).suffix == ".json":
            self._remember_document(identity, (json.loads(raw), digest))
        return digest

    def read_json(self, path, *, optional=False, with_sha256=False):
        from cleanup_precheck_prediction_exports import read_document
        from cleanup_wangly_s3 import StorageError
        try:
            identity = self.objects.head(self.key(path))
        except StorageError as error:
            if optional and error.status == 404:
                return None
            raise
        if identity['bytes'] <= 256 * 1024:
            document, digest = self._verified_document(identity)
            document = deepcopy(document)
        else:
            document, digest = read_document(self.objects, identity,bucket=self.bucket,
                compressed=Path(path).suffix=='.gz')
        return (document, digest) if with_sha256 else document

    def _verified_document(self, identity, *, refresh=False):
        # 仅缓存完整回读且首尾身份相等的小记录；每次复用前仍重新HEAD。
        from cleanup_precheck_prediction_exports import read_document
        key = tuple(sorted(identity.items()))
        if not refresh:
            with self._documents_lock:
                if key in self._verified_documents:
                    self._verified_documents.move_to_end(key)
                    return self._verified_documents[key]
        value = read_document(self.objects, identity,bucket=self.bucket,
            compressed=Path(identity['key']).suffix=='.gz')
        self._remember_document(identity, value)
        return value

    def _remember_document(self, identity, value):
        if identity['bytes'] <= 256 * 1024:
            key = tuple(sorted(identity.items()))
            with self._documents_lock:
                self._verified_documents[key] = value
                self._verified_documents.move_to_end(key)
                while len(self._verified_documents) > 64:
                    self._verified_documents.popitem(last=False)


def _parallel_object_sha256(objects, identity, *, range_bytes=8 * 1024**2, workers=8, output=None,bucket='wangly'):
    """有界读取全部连续字节区间，依原顺序归约同一个完整SHA-256。"""
    if range_bytes <= 0 or not 1 <= workers <= 16 or identity['bytes'] <= 0 or bucket not in {'wenjie','wangly'}:
        raise ValueError('object range hash requires positive bounded reads and workers')
    if objects.head(identity['key']) != identity:
        raise ValueError('object identity changed before complete range readback')
    total = identity['bytes']
    def read(start):
        stop = min(total, start + range_bytes)
        headers = {'If-Match':identity['etag'], 'Range':f'bytes={start}-{stop-1}'}
        with objects.request('GET', '/'+bucket+'/' + identity['key'], headers=headers) as response:
            if (response.status != 206
                    or response.headers.get('Content-Range') != f'bytes {start}-{stop-1}/{total}'):
                raise ValueError('complete object readback range differs from requested bytes')
            data = response.read(stop - start + 1)
            if len(data) != stop - start:
                raise ValueError('complete object readback range byte count differs')
            return data
    digest = hashlib.sha256()
    positions = iter(range(0, total, range_bytes))
    with ThreadPoolExecutor(max_workers=workers) as readers:
        pending = deque(readers.submit(read, start) for _, start in zip(range(workers), positions))
        while pending:
            data = pending.popleft().result()
            digest.update(data)
            if output is not None:
                output.write(data)
            start = next(positions, None)
            if start is not None:
                pending.append(readers.submit(read, start))
    if objects.head(identity['key']) != identity:
        raise ValueError('object identity changed during complete range readback')
    return digest.hexdigest()


@contextmanager
def publication_staging(target, *, object_publication=None, staging_root=None):
    """为既有文件编码器提供本地暂存；完整持久回读后才释放。"""
    target = Path(target)
    if object_publication is None:
        yield target
        return
    if staging_root is None:
        raise ValueError("object file encoding requires an owned local staging root")
    object_publication.target(target)
    local_root = Path(staging_root).resolve()
    mount = Path(os.path.abspath(object_publication.mount_root))
    if local_root == mount or mount in local_root.parents:
        raise ValueError("object file staging must be outside the publication mount")
    if not str(target).startswith('/home/wenjie/hdd-store/'):
        target.parent.mkdir(parents=True, exist_ok=True)
    owned = local_root / ("object-file-" + uuid4().hex)
    owned.mkdir(parents=True, exist_ok=False)
    local = owned / target.name
    yield local
    publish_file(local, target, object_publication=object_publication,
                 remove_source=True, prepare_parent=False)
    owned.rmdir()


def publish_file(source: Path, target: Path, *, expected_sha256=None, remove_source=False, prepare_parent=True, timings=None, object_publication=None) -> str:
    """复制已关闭的派生文件；校验目标成功后才可释放本地暂存。"""
    source, target = Path(source), Path(target)
    resolved_target = target.resolve() if object_publication is None else Path(os.path.abspath(target))
    if source.resolve() == resolved_target:
        raise ValueError('publication source and target must differ')
    started = perf_counter()
    digest = expected_sha256 if expected_sha256 is not None else sha256(source)
    hashed = perf_counter()
    if prepare_parent:
        target.parent.mkdir(parents=True, exist_ok=True)
    if object_publication is None:
        shutil.copyfile(source, target)
    else:
        object_publication.upload(source, target)
    copied = perf_counter()
    readback = sha256(target) if object_publication is None else object_publication.readback_sha256(target)
    if readback != digest:
        raise ValueError(f'publication readback mismatch: {target}')
    if timings is not None:
        timings.update(source_hash_seconds=hashed-started, copy_seconds=copied-hashed,
            readback_hash_seconds=perf_counter()-copied)
    if remove_source:
        source.unlink()
    return digest
