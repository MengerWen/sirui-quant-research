"""F40的紧凑事实缓存、全局匹配和分阶段定标。"""

from __future__ import annotations

from dataclasses import asdict, replace
from contextlib import contextmanager, ExitStack
import errno
import hashlib
import io
import json
import math
import os
from pathlib import Path
from typing import Mapping
import tarfile
from concurrent.futures import Future, ThreadPoolExecutor
import tempfile
import shutil
import threading
import subprocess
import stat
import time
from collections import OrderedDict, deque

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from .formal_structural_calibration import (
    StructuralCalibrationParameters, _f40_passive_trade_frame,
    _f40_passive_trade_frame_from_lifecycle, build_f40_trade_episodes,
    build_f40_candidates, best_positive_per_anchor, _global_positive_matching_pairs,
    matching_path_lengths, unique_matching_edge_positions,
)
from .formal_calibration_quantiles import reduce_stock_day


SOURCE_SCHEMA = "open5m-f40-compact-facts-v1"
STAGE_SCHEMA = "open5m-f40-staged-single-match-v2"
ORDER_COLUMNS = ("order_id", "ord_type", "side", "submit_price_tick", "submit_qty", "submit_ts", "submit_seq")
PREPARED_SCHEMA = "open5m-f40-frozen-episodes-v1"
_SIDE_PARALLEL_MIN_PAIRS=4_000_000


class ValidatedF40SourceCache:
    """有字节准入和使用中保护的任务内紧凑输入缓存。"""
    def __init__(self, root, max_bytes=8 * 1024**3):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=False)
        self.max_bytes = max_bytes
        self.entries = OrderedDict()
        self.lock = threading.RLock()
        self.bytes = self.hits = self.misses = 0
        self.adopted = 0

    @staticmethod
    def _key(manifest):
        identity = json.dumps({"archive": manifest["archive"], "sources": manifest["sources"]},
                              sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(identity.encode()).hexdigest()

    def adopt_verified_members(self, directory, manifest, object_identity):
        """Move freshly verified archive members into the task's bounded input cache."""
        size = sum(row['bytes'] for row in manifest['sources'])
        if size > self.max_bytes or object_identity is None:
            return False
        key = self._key(manifest)
        with self.lock:
            if key in self.entries:
                return False
            self.trim_to(self.max_bytes - size)
            if self.bytes + size > self.max_bytes:
                return False
            target = self.root / key
            try:
                Path(directory).rename(target)
            except OSError as error:
                if error.errno == errno.EXDEV:
                    return False
                raise
            ready = Future()
            ready.set_result(target)
            self.entries[key] = {'path': target, 'bytes': size, 'pins': 0, 'ready': ready,
                                 'object_identity': object_identity}
            self.bytes += size
            self.adopted += 1
            return True

    def trim_to(self, budget):
        with self.lock:
            for key in list(self.entries):
                if self.bytes <= budget:
                    break
                entry = self.entries[key]
                if entry["pins"]:
                    continue
                target = entry["path"].resolve()
                if target.parent != self.root:
                    raise ValueError("F40 cache eviction escapes its owned root")
                shutil.rmtree(target)
                self.bytes -= entry["bytes"]
                del self.entries[key]

    @contextmanager
    def acquire(self, manifest_path, manifest, *, verify_archive_on_hit=False):
        archive = manifest.get("archive")
        if archive is None:
            yield manifest_path.parent / "f40_sources"
            return
        size = sum(row["bytes"] for row in manifest["sources"])
        if size > self.max_bytes:
            with local_f40_sources(manifest_path, manifest) as root:
                yield root
            return
        key = self._key(manifest)
        created = False
        with self.lock:
            entry = self.entries.get(key)
            if entry is None:
                self.trim_to(self.max_bytes-size)
                if self.bytes+size > self.max_bytes:
                    entry = None
                else:
                    root = self.root / key
                    root.mkdir()
                    entry = {"path": root, "bytes": size, "pins": 0, "ready": Future()}
                    self.entries[key] = entry
                    self.bytes += size
                    created = True
            else:
                self.entries.move_to_end(key)
                self.hits += 1
            if entry is not None:
                entry["pins"] += 1
        if entry is None:
            with local_f40_sources(manifest_path, manifest) as root:
                yield root
            return
        try:
            if created:
                try:
                    object_identity=_archive_object_identity(manifest_path,manifest)
                    _extract_f40_archive(manifest_path, manifest, entry["path"])
                    if object_identity is not None and _archive_object_identity(manifest_path,manifest)!=object_identity:
                        raise ValueError('F40 source object changed during complete validation')
                    entry['object_identity']=object_identity
                except BaseException as exc:
                    with self.lock:
                        shutil.rmtree(entry["path"])
                        self.bytes -= entry["bytes"]
                        del self.entries[key]
                        entry["ready"].set_exception(exc)
                    raise
                with self.lock:
                    self.misses += 1
                    entry["ready"].set_result(entry["path"])
            else:
                entry["ready"].result()
                if verify_archive_on_hit:
                    identity=entry.get('object_identity')
                    if identity is not None:
                        if _archive_object_identity(manifest_path,manifest)!=identity:
                            raise ValueError('F40 source object identity changed after complete validation')
                        yield entry['path']
                        return
                    archive = manifest["archive"]
                    path = manifest_path.parent / archive["file"]
                    from .artifact_io import ObjectPublication
                    publication=ObjectPublication.for_path(path) if str(path).startswith('/home/wenjie/hdd-store/') else None
                    observed=publication.object_size(path) if publication is not None else path.stat().st_size
                    if observed != archive["bytes"] or file_sha256(path, release_cache=True) != archive["sha256"]:
                        raise ValueError("F40 source archive hash mismatch")
            yield entry["path"]
        finally:
            with self.lock:
                entry["pins"] -= 1

    def telemetry(self):
        return {"max_bytes": self.max_bytes, "retained_bytes": self.bytes, "entries": len(self.entries),
                "hits": self.hits, "misses": self.misses, "adopted": self.adopted}


def _archive_object_identity(manifest_path,manifest):
    path=manifest_path.parent/manifest['archive']['file']
    if not str(path).startswith('/home/wenjie/hdd-store/'):
        return None
    from cleanup_s3_retired_trials import client
    key=path.relative_to('/home/wenjie/hdd-store').as_posix()
    identity=client('wenjie').head(key)
    if (identity['key']!=key or identity['bytes']!=manifest['archive']['bytes']
            or identity.get('uid')!='1005' or not stat.S_ISREG(int(identity.get('mode') or '0'))):
        raise ValueError('F40 source object ownership, type or size differs')
    return identity


@contextmanager
def _archive_reader(path: Path, *, expected_sha256=None, maximum_bytes=8*1024**3):
    """归档读完即释放页缓存，避免多日文件驻留累计触及任务内存上限。"""
    from .formal_artifact_retirement import require_historical_artifact
    require_historical_artifact(path)
    from .formal_large_artifact_retention import record, original_stream
    migrated = record(path)
    if migrated is not None and migrated['status'] == 'compressed':
        with original_stream(path, expected_sha256=expected_sha256, maximum_bytes=maximum_bytes) as handle:
            yield handle
        return
    if str(path).startswith('/home/wenjie/hdd-store/'):
        from .artifact_io import ObjectPublication
        publication = ObjectPublication.for_path(path)
        size=publication.object_size(path)
        if size>maximum_bytes:
            raise ValueError('SSE derived object exceeds bounded staging bytes')
        expected=expected_sha256 or publication.readback_sha256(path)
        with tempfile.TemporaryDirectory(prefix='sse-derived-read-',dir=os.environ.get('SIRUI_F40_TEMP_ROOT')) as directory:
            local=Path(directory)/path.name
            publication.stage_verified(path,local,expected_sha256=expected,maximum_bytes=maximum_bytes)
            with local.open('rb') as handle:
                yield handle
        return
    with path.open("rb") as handle:
        try:
            yield handle
        finally:
            if hasattr(os, "posix_fadvise"):
                # 刚写入的归档先同步，否则DONTNEED可能保留脏页。
                os.fsync(handle.fileno())
                os.posix_fadvise(handle.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def file_sha256(path: Path, *, release_cache: bool = False) -> str:
    from .formal_artifact_retirement import require_historical_artifact
    require_historical_artifact(path)
    from .formal_large_artifact_retention import record, original_stream
    migrated = record(path)
    if migrated is not None and migrated['status'] == 'compressed':
        with original_stream(path) as handle:
            return hashlib.file_digest(handle, 'sha256').hexdigest()
    if str(path).startswith('/home/wenjie/hdd-store/'):
        from .artifact_io import ObjectPublication
        return ObjectPublication.for_path(path).readback_sha256(path)
    if release_cache:
        with _archive_reader(path) as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


@contextmanager
def _archive_payload(handle, archive):
    compression = archive.get("compression")
    if compression is None:
        yield handle
    elif compression == "zstd":
        class Input(io.RawIOBase):
            def readable(self):
                return True

            def read(self, size=-1):
                return handle.read(size)

        with pa.CompressedInputStream(pa.PythonFile(Input(), mode="r"), "zstd") as stream:
            yield stream
    else:
        raise ValueError("unsupported F40 archive compression")


@contextmanager
def _archive_bundle_writer(path, compression, *, mirror=None):
    if compression is None:
        with tarfile.open(path, "w") as archive:
            yield archive
    elif compression == "zstd":
        class Mirror(io.RawIOBase):
            def writable(self):
                return True

            def write(self, data):
                written = raw.write(data)
                if written != len(data) or mirror.write(data) != len(data):
                    raise OSError('F40 archive stream accepted a partial write')
                return written

            def tell(self):
                return raw.tell()

            def flush(self):
                if not raw.closed:
                    raw.flush()
                if not mirror.closed:
                    mirror.flush()

        with pa.OSFile(str(path), "wb") as raw:
            sink = raw if mirror is None else pa.PythonFile(Mirror(), mode='w')
            try:
                with pa.CompressedOutputStream(sink, "zstd") as stream:
                    with tarfile.open(fileobj=stream, mode="w|") as archive:
                        yield archive
            finally:
                if mirror is not None:
                    sink.close()
    else:
        raise ValueError("unsupported F40 archive compression")


def _write_f40_archive_member(archive, path, *, validate_content=False, prepared_source=False):
    info = archive.gettarinfo(str(path), arcname=path.name)
    info.uid = info.gid = info.mtime = 0
    info.uname = info.gname = ''
    if validate_content:
        data = path.read_bytes()
        if len(data) != info.size:
            raise ValueError('F40 source changed before archive encoding')
        parquet = pq.ParquetFile(pa.BufferReader(data))
        if prepared_source:
            table = parquet.read(columns=['kind'], use_threads=False)
            table.validate(full=True)
            identity = json.loads(parquet.schema_arrow.metadata[b'f40_prepared'])
            if identity.get('schema_version') != PREPARED_SCHEMA:
                raise ValueError('F40 prepared archive schema mismatch')
            counts = {kind:int(pc.sum(pc.cast(pc.equal(table['kind'],kind),pa.int64())).as_py() or 0)
                for kind in ('order','episode')}
            if sum(counts.values()) != table.num_rows:
                raise ValueError('F40 prepared archive contains an unknown row kind')
            observed = {**identity, 'orders':counts['order'], 'episodes':counts['episode']}
        else:
            table = parquet.read(use_threads=False)
            identity = json.loads(table.schema.metadata[b'f40_source'])
            counts = {kind:int(pc.sum(pc.cast(pc.equal(table['kind'],kind),pa.int64())).as_py() or 0)
                for kind in ('order','trade')}
            observed = {**identity, 'orders':counts['order'], 'passive_trades':counts['trade']}
            _validate_f40_table(table, observed)
        archive.addfile(info, io.BytesIO(data))
        return {**observed, 'file':path.name, 'bytes':len(data), 'sha256':hashlib.sha256(data).hexdigest()}
    class Reader:
        def __init__(self, handle):
            self.handle, self.digest, self.size = handle, hashlib.sha256(), 0

        def read(self, size=-1):
            data = self.handle.read(size)
            self.digest.update(data)
            self.size += len(data)
            return data
    with path.open('rb') as handle:
        reader = Reader(handle)
        archive.addfile(info, reader)
    if reader.size != info.size:
        raise ValueError('F40 archive member byte count differs')
    return dict(file=path.name, bytes=reader.size, sha256=reader.digest.hexdigest())


class StreamingF40Archive:
    """逐股封口后编码同一事实格式；最终清单与持久回读决定能否签收。"""
    def __init__(self, source_root, archive_path, *, publication=None, target=None, cpu_slots=None, prepared_sources=False):
        self.source_root, self.archive_path = Path(source_root), Path(archive_path)
        self.publication, self.target, self.cpu_slots = publication, target, cpu_slots
        self.prepared_sources = prepared_sources
        self.source_root.mkdir(parents=True, exist_ok=True)
        self.archive_path.parent.mkdir(parents=True, exist_ok=True)
        if self.archive_path.exists():
            raise FileExistsError('streaming F40 archive requires a fresh local destination')
        self._stop = threading.Event()
        self._members = None
        self.telemetry = {}
        self._started = time.perf_counter()
        self._process = None
        if self.publication is not None:
            attributes = f'uid={os.getuid()};gid={os.getgid()};mode={stat.S_IFREG | 0o600}'
            self._process = subprocess.Popen([self.publication.executable, 'pipe', '--quiet',
                '--attr', attributes, '--part-size', '16MiB', '--concurrent', '4',
                self.publication.target(self.target)], stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env={**os.environ, 'GOMAXPROCS':'1'})
        self.telemetry['f40_stream_process_start_seconds'] = time.perf_counter() - self._started
        self._executor = ThreadPoolExecutor(max_workers=1)
        self._future = self._executor.submit(self._capture)

    def stop(self):
        self._stop.set()

    def _capture(self):
        from .formal_parallel_structural_pairs import structural_cpu_slot
        process = self._process
        try:
            members = {}
            self.telemetry['f40_stream_cpu_slot_wait_seconds'] = 0.
            with ExitStack() as writing:
                archive = writing.enter_context(_archive_bundle_writer(self.archive_path, 'zstd',
                    mirror=process.stdin if process is not None else None))
                try:
                    while True:
                        finishing = self._stop.is_set()
                        ready = [path for path in sorted(self.source_root.glob('*.parquet'))
                            if path.name not in members]
                        if ready:
                            waiting = time.perf_counter()
                            with structural_cpu_slot(self.cpu_slots):
                                self.telemetry['f40_stream_cpu_slot_wait_seconds'] += time.perf_counter() - waiting
                                for path in ready:
                                    options = {'prepared_source': True} if self.prepared_sources else {}
                                    members[path.name] = _write_f40_archive_member(archive, path, validate_content=True, **options)
                                    elapsed = time.perf_counter() - self._started
                                    self.telemetry.setdefault('f40_stream_first_member_seconds', elapsed)
                                    self.telemetry['f40_stream_last_member_seconds'] = elapsed
                        if finishing:
                            break
                        self._stop.wait(.05)
                finally:
                    waiting = time.perf_counter()
                    with structural_cpu_slot(self.cpu_slots):
                        self.telemetry['f40_stream_cpu_slot_wait_seconds'] += time.perf_counter() - waiting
                        writing.close()
            if process is not None:
                process.stdin.close()
                if process.wait() != 0:
                    raise RuntimeError('streaming F40 object upload failed')
            self.telemetry['f40_stream_upload_finished_seconds'] = time.perf_counter() - self._started
            return members
        except BaseException:
            if process is not None:
                if process.poll() is None:
                    process.kill()
                process.wait()
            raise
        finally:
            if process is not None and not process.stdin.closed:
                try:
                    process.stdin.close()
                except OSError:
                    pass

    def finish(self, sources):
        self.stop()
        try:
            members = self._future.result()
        finally:
            self._executor.shutdown(wait=True)
        fields = ('file', 'bytes', 'sha256', 'schema_version', 'date', 'code',
            'raw_units_per_tick', 'orders', 'passive_trades')
        expected = {row['file']: dict(row) if self.prepared_sources else {name:row[name] for name in fields}
            for row in sources}
        if len(expected) != len(sources) or members != expected:
            raise ValueError('streamed F40 members differ from complete source receipts')
        self._members = members
        return dict(file=self.archive_path.name, bytes=self.archive_path.stat().st_size,
            sha256=file_sha256(self.archive_path), compression='zstd')

    def cleanup_sources(self):
        if self._members is None:
            raise ValueError('F40 source cleanup requires complete member verification')
        for name in self._members:
            (self.source_root / name).unlink()
        self.source_root.rmdir()


def archive_f40_sources(source_root: Path, destination: Path, sources, *, compression=None, object_publication=None) -> dict[str, object]:
    """将一次回放的已哈希事实按日顺序打包，远程存储只接收一个文件。"""
    names = sorted(row["file"] for row in sources)
    if len(names) != len(set(names)) or any(Path(name).name != name for name in names):
        raise ValueError("F40 source names must be unique basenames")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = source_root.parent / "f40_sources.tar"
    with _archive_bundle_writer(temporary, compression) as archive:
        for name in names:
            _write_f40_archive_member(archive, source_root / name)
    expected_hash = file_sha256(temporary)
    size = temporary.stat().st_size
    if object_publication is None:
        pending = destination.with_suffix(".pending")
        shutil.copyfile(temporary, pending)
        if file_sha256(pending, release_cache=True) != expected_hash:
            raise ValueError("persisted F40 source archive hash mismatch")
        pending.replace(destination)
    else:
        from .artifact_io import publish_file
        publish_file(temporary, destination, expected_sha256=expected_hash,
                     object_publication=object_publication, prepare_parent=False)
    result = {"file": destination.name, "sha256": expected_hash, "bytes": size}
    if compression is not None:
        result["compression"] = compression
    # 只移除本次清单逐项列出的临时文件；意外文件使rmdir失败并保留现场。
    for name in names:
        (source_root / name).unlink()
    source_root.rmdir()
    temporary.unlink()
    return result


@contextmanager
def local_f40_sources(manifest_path: Path, manifest, *, cache=None, verify_archive_on_hit=False):
    if cache is not None:
        with cache.acquire(manifest_path, manifest, verify_archive_on_hit=verify_archive_on_hit) as root:
            yield root
        return
    archive = manifest.get("archive")
    if archive is None:
        yield manifest_path.parent / "f40_sources"
        return
    with tempfile.TemporaryDirectory(prefix="sirui-f40-stage-", dir=os.environ.get("SIRUI_F40_TEMP_ROOT")) as local:
        root = Path(local)
        _extract_f40_archive(manifest_path, manifest, root)
        yield root


def _extract_f40_archive(manifest_path, manifest, root):
    archive = manifest["archive"]
    path = manifest_path.parent / archive["file"]
    from .artifact_io import ObjectPublication
    publication=ObjectPublication.for_path(path) if str(path).startswith('/home/wenjie/hdd-store/') else None
    observed_size=publication.object_size(path) if publication is not None else path.stat().st_size
    if observed_size != archive["bytes"]:
        raise ValueError("F40 source archive hash mismatch")
    expected = {row["file"]: row for row in manifest["sources"]}
    if len(expected) != len(manifest["sources"]):
        raise ValueError("F40 source archive members must be unique")
    found = set()
    class HashingReader:
        def __init__(self, handle):
            self.handle = handle
            self.digest = hashlib.sha256()
            self.bytes = 0

        def read(self, size=-1):
            data = self.handle.read(size)
            self.digest.update(data)
            self.bytes += len(data)
            return data

    with _archive_reader(path,expected_sha256=archive['sha256']) as handle:
        reader = HashingReader(handle)
        with _archive_payload(reader, archive) as contents:
            with tarfile.open(fileobj=contents, mode="r|", bufsize=1024**2) as bundle:
                for entry in bundle:
                    if not entry.isfile() or entry.name not in expected or Path(entry.name).name != entry.name or entry.name in found:
                        raise ValueError("unexpected F40 archive entry")
                    found.add(entry.name)
                    row = expected[entry.name]
                    if entry.size != row["bytes"]:
                        raise ValueError("F40 archive member hash mismatch")
                    digest = hashlib.sha256()
                    size = 0
                    with bundle.extractfile(entry) as source, (root / entry.name).open("wb") as output:
                        while data := source.read(1024**2):
                            digest.update(data)
                            size += len(data)
                            output.write(data)
                    if size != row["bytes"] or digest.hexdigest() != row["sha256"]:
                        raise ValueError("F40 archive member hash mismatch")
            while contents.read(1024**2):
                pass
        # tar 结束标记后的填充也属于完整归档的字节身份。
        while reader.read(1024**2):
            pass
        if reader.bytes != archive["bytes"] or reader.digest.hexdigest() != archive["sha256"]:
            raise ValueError("F40 source archive hash mismatch")
    if found != set(expected):
        raise ValueError("F40 source archive is incomplete")


def write_f40_source(path: Path, replay: object, *, date: str, code: str, gap_supports_out=None, use_dictionary=True) -> dict[str, object]:
    lifecycle = replay.lifecycle
    canonical = getattr(replay, "canonical_events", None)
    trades = (_f40_passive_trade_frame(lifecycle, canonical) if canonical is not None
              else _f40_passive_trade_frame_from_lifecycle(lifecycle))
    orders = lifecycle.loc[lifecycle.ord_type.astype(str).eq("L"), list(ORDER_COLUMNS)].copy()
    if gap_supports_out is not None:
        _, wall, event = build_f40_trade_episodes(orders, passive_trades=trades,
            episode_wall_seconds=0., episode_event_gap=0, emit_episodes=False)
        gap_supports_out.update({"f40.episode_gap_seconds": reduce_stock_day(wall), "f40.episode_gap_events": reduce_stock_day(event)})
    orders.attrs.clear()
    trades.attrs.clear()
    orders = orders.rename(columns=lambda name: "order_" + name)
    trades = trades.rename(columns=lambda name: "trade_" + name)
    orders["kind"], trades["kind"] = "order", "trade"
    tables = [pa.Table.from_pandas(frame, preserve_index=False, nthreads=1) for frame in (orders, trades)]
    table = pa.concat_tables(tables, promote_options="default")
    identity = {"schema_version": SOURCE_SCHEMA, "date": date, "code": code,
                "raw_units_per_tick": float(replay.quote_tick_metadata.raw_units_per_tick)}
    table = table.replace_schema_metadata({b"f40_source": json.dumps(identity, sort_keys=True).encode()})
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_suffix(".pending")
    pq.write_table(table, staging, compression="zstd", use_dictionary=use_dictionary)
    staging.replace(path)
    return {**identity, "file": path.name, "sha256": file_sha256(path), "bytes": path.stat().st_size,
            "orders": len(orders), "passive_trades": len(trades)}


def read_f40_source(path: Path, expected: Mapping[str, object]):
    if path.stat().st_size != expected["bytes"] or file_sha256(path) != expected["sha256"]:
        raise ValueError(f"F40 compact source hash mismatch: {path}")
    table = pq.ParquetFile(path).read()
    _validate_f40_table(table, expected)
    identity = json.loads(table.schema.metadata[b"f40_source"])
    orders, trades = _f40_kind_frames(table, (("order", expected["orders"]),
                                              ("trade", expected["passive_trades"])))
    return orders, trades, float(identity["raw_units_per_tick"])


def _f40_kind_frames(table, counts):
    kind_axis = table["kind"]
    complete_layout = table.num_rows == sum(count for _, count in counts)
    offset = 0
    for kind, count in counts:
        prefix = kind + "_"
        columns = [column for column in table.column_names if column.startswith(prefix)]
        selected = table.select(columns)
        # The writer concatenates complete kind blocks. Historical files can be interleaved.
        if complete_layout and (not count or pc.all(pc.equal(kind_axis.slice(offset, count), kind),
                                                    skip_nulls=False).as_py() is True):
            selected = selected.slice(offset, count)
        else:
            selected = selected.filter(pc.equal(kind_axis, kind))
        yield selected.to_pandas().rename(columns=lambda name: name[len(prefix):]).reset_index(drop=True)
        offset += count


def _validate_f40_table(table, expected):
    table.validate(full=True)
    identity = json.loads(table.schema.metadata[b"f40_source"])
    if identity.get("schema_version") != SOURCE_SCHEMA or any(identity.get(k) != expected[k] for k in ("date", "code", "raw_units_per_tick")):
        raise ValueError("F40 compact source identity mismatch")
    counts = {kind: pc.sum(pc.cast(pc.equal(table["kind"], kind), pa.int64())).as_py() or 0
              for kind in ("order", "trade")}
    if counts["order"] != expected["orders"] or counts["trade"] != expected["passive_trades"]:
        raise ValueError("F40 compact source row count mismatch")


def _validate_f40_source_bytes(data, expected):
    _validate_f40_table(pq.ParquetFile(pa.BufferReader(data)).read(use_threads=False), expected)


def validate_f40_sources(manifest_path, *, read_only=False, validation_workers=1):
    """Decode once at publication; later checks bind the verified file bytes."""
    from .ml.artifacts import atomic_write_json
    if type(validation_workers) is not int or not 1 <= validation_workers <= 16:
        raise ValueError('F40 validation workers must be within the sixteen-core budget')
    from .artifact_io import ObjectPublication
    publication = ObjectPublication.for_path(manifest_path)
    if publication is not None:
        remote_manifest, remote_hash = publication.read_json(manifest_path, with_sha256=True)
        remote_archive = remote_manifest.get('archive')
        if remote_archive:
            if remote_archive.get('compression') not in (None, 'zstd'):
                raise ValueError('unsupported F40 archive compression')
            proof = publication.read_json(manifest_path.with_name('f40_source_validation.json'), optional=True)
            if proof == dict(schema_version=SOURCE_SCHEMA, manifest_sha256=remote_hash, content_validated=True):
                archive_path = manifest_path.parent / remote_archive['file']
                if (publication.object_size(archive_path) != remote_archive['bytes']
                        or publication.readback_sha256(archive_path) != remote_archive['sha256']):
                    raise ValueError('F40 source archive hash mismatch')
                return
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    identity = {"schema_version": SOURCE_SCHEMA, "manifest_sha256": file_sha256(manifest_path)}
    archive = manifest.get("archive")
    if archive:
        if archive.get("compression") not in (None, "zstd"):
            raise ValueError("unsupported F40 archive compression")
        path = manifest_path.parent / archive["file"]
        if path.stat().st_size != archive["bytes"] or file_sha256(path, release_cache=True) != archive["sha256"]:
            raise ValueError("F40 source archive hash mismatch")
    else:
        for row in manifest["sources"]:
            path = manifest_path.parent / "f40_sources" / row["file"]
            if path.stat().st_size != row["bytes"] or file_sha256(path) != row["sha256"]:
                raise ValueError("F40 source file hash mismatch")
    receipt_path = manifest_path.with_name("f40_source_validation.json")
    if receipt_path.is_file() and json.loads(receipt_path.read_text()) == {**identity, "content_validated": True}:
        return
    if archive:
        expected = {row["file"]: row for row in manifest["sources"]}
        found = set()
        with ThreadPoolExecutor(max_workers=validation_workers) as validators, _archive_reader(path) as handle, _archive_payload(handle, archive) as contents, tarfile.open(fileobj=contents, mode="r|") as bundle:
            pending = deque()
            for entry in bundle:
                if not entry.isfile() or entry.name not in expected or Path(entry.name).name != entry.name or entry.name in found:
                    raise ValueError("unexpected F40 archive entry")
                found.add(entry.name)
                row = expected[entry.name]
                with bundle.extractfile(entry) as source:
                    data = source.read()
                if len(data) != row["bytes"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
                    raise ValueError("F40 compact source hash mismatch")
                if validation_workers == 1:
                    _validate_f40_table(pq.ParquetFile(pa.BufferReader(data)).read(), row)
                else:
                    pending.append(validators.submit(_validate_f40_source_bytes, data, row))
                    if len(pending) >= validation_workers:
                        pending.popleft().result()
            for future in pending:
                future.result()
        if found != set(expected):
            raise ValueError("F40 source archive is incomplete")
    else:
        for row in manifest["sources"]:
            _validate_f40_table(pq.ParquetFile(manifest_path.parent / "f40_sources" / row["file"]).read(), row)
    if not read_only:
        atomic_write_json(receipt_path, {**identity, "content_validated": True})


def match_f40_candidates(candidates: pd.DataFrame, episodes: pd.DataFrame, orders: pd.DataFrame, *, penalty: float) -> pd.DataFrame:
    """按时间、序号、ID编码匹配两侧，原ID不承担破同分含义。"""
    if candidates.empty:
        return candidates.copy()
    episode_axis = episodes.sort_values(["end_ts", "end_seq", "order_id", "episode_id"], kind="stable").episode_id.to_numpy(dtype=np.int64)
    order_axis = orders.sort_values(["submit_ts", "submit_seq", "order_id"], kind="stable").order_id.to_numpy(dtype=np.int64)
    left_codes = pd.Index(episode_axis).get_indexer(candidates.episode_id)
    right_codes = pd.Index(order_axis).get_indexer(candidates.replacement_order_id)
    if (left_codes < 0).any() or (right_codes < 0).any():
        raise ValueError("F40 candidate references an absent node")
    payload = {name: candidates[name].to_numpy(copy=False) for name in candidates.columns}
    payload.update(episode_id=left_codes, replacement_order_id=right_codes)
    coded = pd.DataFrame(payload, copy=False)
    coded.attrs = candidates.attrs.copy()
    pairs = _global_positive_matching_pairs(coded, left="episode_id", right="replacement_order_id", value="W", penalty=penalty)
    if pairs.empty:
        return candidates.iloc[:0].copy()
    if candidates.attrs.get("unique_pairs"):
        # 每个左节点最多匹配一个右节点，按块查找原边即可，避免全候选哈希连接。
        positions = unique_matching_edge_positions(left_codes, right_codes,
            pairs.episode_id.to_numpy(dtype=np.int64), pairs.replacement_order_id.to_numpy(dtype=np.int64),
            left_count=len(episode_axis))
        columns = ["episode_id", "replacement_order_id"] + [name for name in candidates.columns if name not in {"episode_id", "replacement_order_id"}]
        matches = candidates.iloc[positions].loc[:, columns]
        matches.attrs.clear()
    else:
        pairs["episode_id"] = episode_axis[pairs.episode_id.to_numpy(dtype=np.int64)]
        pairs["replacement_order_id"] = order_axis[pairs.replacement_order_id.to_numpy(dtype=np.int64)]
        matches = pairs.merge(candidates, on=["episode_id", "replacement_order_id"], validate="one_to_one")
    return matches.sort_values(["episode_end_seq", "replacement_submit_seq", "replacement_order_id"], kind="stable").reset_index(drop=True)


def match_f40_sources(episodes, orders, parameters, *, raw_units_per_tick):
    from .formal_f40_execution import current_f40_execution
    settings = current_f40_execution()
    if settings.matching_memo is not None:
        from .formal_f40_cache import F40MatchingMemo, matching_identity
        if not isinstance(settings.matching_memo, F40MatchingMemo):
            raise TypeError('matching_memo must be F40MatchingMemo')
        identity = matching_identity(episodes, orders, parameters, raw_units_per_tick, settings)
        return settings.matching_memo.evaluate(identity, lambda: _match_f40_sources_with_resources(
            episodes, orders, parameters, raw_units_per_tick=raw_units_per_tick, settings=settings))
    return _match_f40_sources_with_resources(episodes, orders, parameters,
        raw_units_per_tick=raw_units_per_tick, settings=settings)


def _match_f40_sources_with_resources(episodes, orders, parameters, *, raw_units_per_tick, settings):
    compute = lambda: _match_f40_sources(episodes, orders, parameters, raw_units_per_tick=raw_units_per_tick)
    if settings.cache_root or settings.cache_entries or settings.cache_index_path:
        from .formal_f40_cache import cached_f40_matching
        matches, counts = cached_f40_matching(episodes, orders, parameters, raw_units_per_tick, settings, compute)
        if "positive_candidate_margin_by_side" not in counts:
            from .formal_f40_streaming import candidate_margin_arrays, candidate_margin_summary, _top_two_edges
            degrees = []
            margin_records = []
            observed = {"candidates": 0, "retained_candidates": 0}
            for part, order_part in _f40_side_groups(episodes, orders):
                left, right = pd.Index(part.episode_id), pd.Index(order_part.order_id)
                left_degrees, right_degrees = np.zeros(len(left), dtype=np.int64), np.zeros(len(right), dtype=np.int64)
                margins = candidate_margin_arrays(len(left), len(right))
                def count(batch):
                    rows, columns = left.get_indexer(batch["episode_id"]), right.get_indexer(batch["replacement_order_id"])
                    left_degrees[:] += np.bincount(rows, minlength=len(left))
                    right_degrees[:] += np.bincount(columns, minlength=len(right))
                    _top_two_edges(rows, columns, batch["W"], *margins)
                empty, _ = build_f40_candidates(part, order_part, parameters,
                    raw_units_per_tick=raw_units_per_tick, minimum_weight=parameters.lambda40, candidate_sink=count)
                observed["candidates"] += empty.attrs["full_candidate_count"]
                observed["retained_candidates"] += empty.attrs["streamed_candidate_count"]
                degrees.append({"side": str(part.side.iloc[0]) if len(part) else "empty",
                    **candidate_degree_summary(left_degrees, right_degrees)})
                margin_records.append({"side": degrees[-1]["side"],
                    "matched_edges": int(matches.episode_id.isin(left).sum()), **candidate_margin_summary(margins)})
            if any(observed[name] != counts[name] for name in observed):
                raise ValueError("reused F40 matching candidate counts differ from current inputs")
            counts = {**counts, "positive_candidate_degree_by_side": degrees,
                "positive_candidate_margin_by_side": margin_records}
        return matches, counts
    return compute()


def _f40_side_groups(episodes, orders):
    from .formal_f40_cache import ORDER_COLUMNS
    orders = pd.DataFrame(orders, copy=False).loc[:, list(ORDER_COLUMNS)]
    if episodes.empty or not episodes.episode_id.is_unique or not orders.order_id.is_unique:
        return [(episodes, orders)]
    order_sides = orders.side.astype(str)
    return ((part, orders.loc[order_sides.eq(str(side))])
        for side, part in episodes.groupby(episodes.side.astype(str), sort=False))


def candidate_degree_summary(left_degrees, right_degrees):
    """Count every node, including degree zero, after the positive-weight gate."""
    result = {}
    for axis, values in (("episode", left_degrees), ("replacement_order", right_degrees)):
        values = np.asarray(values, dtype=np.int64)
        degrees, counts = np.unique(values, return_counts=True)
        result[axis] = {"node_count": len(values), "edge_count": int(values.sum()),
            "histogram": [{"degree": int(degree), "nodes": int(count)}
                for degree, count in zip(degrees, counts)]}
    if result["episode"]["edge_count"] != result["replacement_order"]["edge_count"]:
        raise ValueError("F40 candidate degrees disagree across node axes")
    return result


def _match_f40_sources(episodes, orders, parameters, *, raw_units_per_tick):
    """同侧候选构成独立二分图，逐侧完成精确匹配后只合并已选边。"""
    from .formal_f40_execution import current_f40_execution,f40_execution
    settings=current_f40_execution()
    if (settings.matching_max_side_workers==2 and settings.matching_component_workers==1
            and settings.matching_compute_ledger is not None and len(episodes)*len(orders)>=_SIDE_PARALLEL_MIN_PAIRS):
        groups=list(_f40_side_groups(episodes,orders))
        if len(groups)==2 and all(len(left)>0 and len(right)>0 for left,right in groups):
            lease=settings.matching_compute_ledger.acquire(1,label='f40-independent-side')
            if lease is not None:
                from contextvars import copy_context
                if settings.matching_cache_telemetry is not None:
                    settings.matching_cache_telemetry['matching_side_workers'] = 2
                def side(group):
                    with f40_execution(replace(settings,matching_max_side_workers=1)):
                        return _match_f40_sources(*group,parameters,raw_units_per_tick=raw_units_per_tick)
                try:
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        futures=[pool.submit(copy_context().run,side,group) for group in groups]
                        results=[future.result() for future in futures]
                finally:
                    lease.release()
                counts={key:sum(row[1][key] for row in results) for key in ('candidates','retained_candidates')}
                for key in ('positive_candidate_degree_by_side','positive_candidate_margin_by_side'):
                    counts[key]=[value for _,row in results for value in row[key]]
                parts=[row[0] for row in results if len(row[0])]
                if not parts:return results[0][0],counts
                matches=pd.concat(parts,ignore_index=True).sort_values(
                    ['episode_end_seq','replacement_submit_seq','replacement_order_id'],kind='stable').reset_index(drop=True)
                return matches,counts
    parts = []
    counts = {"candidates": 0, "retained_candidates": 0}
    degree_records = []
    margin_records = []
    empty = None
    for episode_part, order_part in _f40_side_groups(episodes, orders):
        side = str(episode_part.side.iloc[0]) if len(episode_part) else "empty"
        if parameters.lambda40 > 0 and max(len(episode_part), len(order_part)) > 256 and episode_part.episode_id.is_unique and order_part.order_id.is_unique:
            from .formal_f40_streaming import match_streamed_f40
            matches, part_counts = match_streamed_f40(episode_part, order_part, parameters,
                raw_units_per_tick=raw_units_per_tick, builder=build_f40_candidates)
            for name in counts:
                counts[name] += part_counts[name]
            degree_records.append({"side": side, **part_counts["positive_candidate_degrees"]})
            margin_records.append({"side": side, "matched_edges": len(matches),
                **part_counts["positive_candidate_margins"]})
            if len(matches):
                parts.append(matches)
            elif empty is None:
                empty = matches
            continue
        candidates, _ = build_f40_candidates(episode_part, order_part, parameters,
            raw_units_per_tick=raw_units_per_tick, minimum_weight=parameters.lambda40)
        counts["candidates"] += candidates.attrs["full_candidate_count"]
        counts["retained_candidates"] += len(candidates)
        left_degrees = candidates.groupby("episode_id").size().reindex(episode_part.episode_id, fill_value=0).to_numpy()
        right_degrees = candidates.groupby("replacement_order_id").size().reindex(order_part.order_id, fill_value=0).to_numpy()
        degree_records.append({"side": side, **candidate_degree_summary(left_degrees, right_degrees)})
        from .formal_f40_streaming import candidate_margin_arrays, candidate_margin_summary, _top_two_edges
        margins = candidate_margin_arrays(len(episode_part), len(order_part))
        _top_two_edges(pd.Index(episode_part.episode_id).get_indexer(candidates.episode_id),
            pd.Index(order_part.order_id).get_indexer(candidates.replacement_order_id),
            candidates.W.to_numpy(), *margins)
        matches = match_f40_candidates(candidates, episode_part, order_part, penalty=parameters.lambda40)
        margin_records.append({"side": side, "matched_edges": len(matches), **candidate_margin_summary(margins)})
        del candidates
        if len(matches):
            parts.append(matches)
        elif empty is None:
            empty = matches
    counts["positive_candidate_degree_by_side"] = degree_records
    counts["positive_candidate_margin_by_side"] = margin_records
    if not parts:
        return empty, counts
    matches = pd.concat(parts, ignore_index=True).sort_values(
        ["episode_end_seq", "replacement_submit_seq", "replacement_order_id"], kind="stable").reset_index(drop=True)
    return matches, counts



def prepare_f40_source(task, *, use_dictionary=True):
    return _prepare_f40_source(task,use_dictionary=use_dictionary)


def prepare_f40_source_and_anchor(task, *, use_dictionary=True):
    return _prepare_f40_source(task, collect_anchor=True,use_dictionary=use_dictionary)


def _prepare_f40_source(task, *, collect_anchor=False,use_dictionary=True):
    path, source, parameters, destination = task
    orders, trades, tick = read_f40_source(Path(path), source)
    episodes, _, _ = build_f40_trade_episodes(orders, passive_trades=trades,
        episode_wall_seconds=parameters.f40_episode_wall_seconds, episode_event_gap=parameters.f40_episode_event_gap)
    identity = {"schema_version": PREPARED_SCHEMA, "date": source["date"], "code": source["code"],
        "raw_units_per_tick": tick, "source_sha256": source["sha256"],
        "episode_wall_seconds": parameters.f40_episode_wall_seconds, "episode_event_gap": parameters.f40_episode_event_gap}
    if "kernel_parameters" in source:
        identity.update(kernel_parameters=source["kernel_parameters"], kernel_table_manifest_sha256=source["kernel_table_manifest_sha256"])
    tables = []
    for kind, frame in (("order", orders), ("episode", episodes)):
        frame = frame.rename(columns=lambda name: kind + "_" + name).copy()
        frame.attrs.clear()
        frame["kind"] = kind
        tables.append(pa.Table.from_pandas(frame, preserve_index=False, nthreads=1))
    table = pa.concat_tables(tables, promote_options="default").replace_schema_metadata({b"f40_prepared": json.dumps(identity, sort_keys=True).encode()})
    output = Path(destination)
    temporary = output.with_suffix('.pending')
    pq.write_table(table, temporary, compression="zstd",use_dictionary=use_dictionary)
    temporary.replace(output)
    receipt = {**identity, "file": output.name, "bytes": output.stat().st_size, "sha256": file_sha256(output), "orders": len(orders), "episodes": len(episodes)}
    if collect_anchor:
        return receipt, _collect_f40_frames(receipt, 'anchor', _bind_f40_parameters(receipt, parameters),
                                            1., orders, episodes, tick)
    return receipt


def read_f40_prepared_source(path, expected, parameters):
    if path.stat().st_size != expected["bytes"] or file_sha256(path) != expected["sha256"]:
        raise ValueError("F40 prepared source hash mismatch")
    table = pq.ParquetFile(path).read(use_threads=False)
    identity = json.loads(table.schema.metadata[b"f40_prepared"])
    if any(identity.get(key) != expected[key] for key in identity):
        raise ValueError("F40 prepared source identity mismatch")
    if identity["episode_wall_seconds"] != parameters.f40_episode_wall_seconds or identity["episode_event_gap"] != parameters.f40_episode_event_gap:
        raise ValueError("F40 prepared episode gates differ")
    order_count, episode_count = expected["orders"], expected["episodes"]
    orders, episodes = _f40_kind_frames(table, (("order", order_count), ("episode", episode_count)))
    if len(orders) != order_count or len(episodes) != episode_count:
        raise ValueError("F40 prepared source row count mismatch")
    return orders, episodes, identity["raw_units_per_tick"]


def f40_path_components(matches: pd.DataFrame, episodes: pd.DataFrame):
    """Identify simple paths once, retaining scale-independent sufficient statistics."""
    if matches.empty:
        return []
    source_by_episode = episodes.set_index("episode_id").order_id
    source = source_by_episode.loc[matches.episode_id].to_numpy(dtype=np.int64)
    target = matches.replacement_order_id.to_numpy(dtype=np.int64)
    parent = {}
    def find(node):
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node
    for a, b in zip(source, target):
        parent[find(int(b))] = find(int(a))
    groups = {}
    for i, node in enumerate(source):
        groups.setdefault(find(int(node)), []).append(i)
    paths = []
    all_quality = matches.W.to_numpy(dtype=float)
    for positions in groups.values():
        sources, targets = source[positions], target[positions]
        if len(positions) == 1:
            a, b = sources[0], targets[0]
            if a == b:
                continue
            nodes = np.array([a, b] if a < b else [b, a], dtype=np.int64)
        else:
            nodes = np.unique(np.concatenate((sources, targets)))
            if len(positions) != len(nodes)-1 or len(np.unique(sources)) != len(positions) or len(np.unique(targets)) != len(positions):
                continue
        quality = all_quality[positions]
        paths.append((np.asarray(positions), nodes, sources, targets, float(np.exp(np.mean(np.log(quality))))))
    return paths


def score_f40_paths(matches: pd.DataFrame, episodes: pd.DataFrame, order_ids: np.ndarray, *, theta_length: float):
    if not math.isfinite(theta_length) or theta_length <= 0:
        raise ValueError("F40 path scale must be positive")
    scores = np.zeros(len(order_ids))
    columns = ["path_id", "source_order_id", "replacement_order_id", "W", "path_score"]
    paths = f40_path_components(matches, episodes)
    if not paths:
        return scores, pd.DataFrame(columns=columns)
    index = pd.Index(order_ids)
    all_quality = matches.W.to_numpy(dtype=float)
    node_count = sum(len(path[1]) for path in paths)
    edge_count = sum(len(path[0]) for path in paths)
    path_nodes = np.empty(node_count, dtype=np.int64)
    node_values = np.empty(node_count, dtype=float)
    evidence = {name: np.empty(edge_count, dtype=np.int64 if name in columns[:3] else float)
        for name in columns}
    node_start = edge_start = 0
    for positions, nodes, sources, targets, quality in paths:
        value = float(quality * -np.expm1(-len(positions)/theta_length))
        node_stop, edge_stop = node_start + len(nodes), edge_start + len(positions)
        path_nodes[node_start:node_stop] = nodes
        node_values[node_start:node_stop] = value
        evidence["path_id"][edge_start:edge_stop] = nodes.min()
        evidence["source_order_id"][edge_start:edge_stop] = sources
        evidence["replacement_order_id"][edge_start:edge_stop] = targets
        evidence["W"][edge_start:edge_stop] = all_quality[positions]
        evidence["path_score"][edge_start:edge_stop] = value
        node_start, edge_start = node_stop, edge_stop
    # 共用组件次序和路径内原始边次序，一次查找全部生命周期位置。
    offsets = index.get_indexer(path_nodes)
    if (offsets < 0).any():
        raise ValueError("F40 path references an absent lifecycle order")
    np.maximum.at(scores, offsets, node_values)
    return scores, pd.DataFrame(evidence, columns=columns)


def _bind_f40_parameters(receipt, parameters):
    if "kernel_parameters" in receipt:
        from .formal_structural_binding import KERNEL_FIELDS, _positive
        kernels = receipt["kernel_parameters"]
        if set(kernels) != set(KERNEL_FIELDS) or not receipt.get("kernel_table_manifest_sha256"):
            raise ValueError("F40 stock-day kernel identity is incomplete")
        for name, value in kernels.items():
            _positive(value, name)
        names = ("theta_wall_seconds", "theta_events", "theta_qty", "theta_price_ticks")
        parameters = replace(parameters, **{name: kernels[name] for name in names})
    return parameters


def collect_f40_stage(task):
    path, receipt, stage, parameters_dict, theta_length = task
    parameters = _bind_f40_parameters(receipt, StructuralCalibrationParameters(**parameters_dict))
    if receipt.get("schema_version") == PREPARED_SCHEMA:
        orders, episodes, tick = read_f40_prepared_source(Path(path), receipt, parameters)
    else:
        orders, trades, tick = read_f40_source(Path(path), receipt)
        episodes, wall, event = build_f40_trade_episodes(orders, passive_trades=trades,
            episode_wall_seconds=parameters.f40_episode_wall_seconds, episode_event_gap=parameters.f40_episode_event_gap)
    if stage == "episode":
        return receipt["date"], receipt["code"], {
            name: reduce_stock_day(values) for name, values in
            {"episode_wall_seconds": wall, "episode_event_gate": event}.items()}, {"episodes": len(episodes)}
    return _collect_f40_frames(receipt, stage, parameters, theta_length, orders, episodes, tick)


def _collect_f40_frames(receipt, stage, parameters, theta_length, orders, episodes, tick):
    if stage == "match":
        matches, counts = match_f40_sources(episodes, orders, parameters, raw_units_per_tick=tick)
        paths = f40_path_components(matches, episodes)
        raw = {"theta40_L": np.asarray([len(path[0]) for path in paths], dtype=float)}
        telemetry = {"episodes": len(episodes), **counts, "matches": len(matches),
            "path_count": len(paths),"single_edge_paths": sum(len(path[0])==1 for path in paths),
            "simple_path_edges": sum(len(path[0]) for path in paths),
            "nonzero_orders": sum(len(path[1]) for path in paths),
            "matching_sha256": hashlib.sha256(matches.to_json(orient="split", double_precision=15).encode()).hexdigest()}
    else:
        effective = replace(parameters, f40_search_wall_seconds=0.) if stage == "anchor" else parameters
        candidates, anchors = build_f40_candidates(episodes, orders, effective, raw_units_per_tick=tick,
            best_only=stage == "cost")
        telemetry = {"episodes": len(episodes), "candidates": candidates.attrs["full_candidate_count"], "retained_candidates": len(candidates)}
        if stage == "anchor":
            raw = {"search_wall_seconds": anchors["wall"], "search_event_gate": anchors["event"], "price_upper_ticks": anchors["price"]}
        elif stage == "cost":
            raw = {"lambda40": best_positive_per_anchor(candidates, anchor="episode_id", value="W")}
        else:
            raise ValueError(f"unknown F40 stage: {stage}")
    return receipt["date"], receipt["code"], {name: reduce_stock_day(values) for name, values in raw.items()}, telemetry
