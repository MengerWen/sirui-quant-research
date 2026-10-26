"""结构采集进度的无损保存与凭证校验。"""
from contextlib import contextmanager, ExitStack
import gzip
import hashlib
import json
from pathlib import Path
import tempfile

from algobench.artifact_io import ObjectPublication, publish_file
from compact_visible_g1_logs import digest

SCHEMA = "structural-progress-gzip-v1"
MAXIMUM_BYTES = 1024**3


def receipt_path(trace):
    return Path(str(trace) + ".archive.json")


def _receipt(trace):
    path = receipt_path(trace)
    publication = ObjectPublication.for_path(path)
    if publication is not None:
        return publication.read_json(path, optional=True)
    return json.loads(path.read_bytes()) if path.is_file() else None


def _validate_receipt(trace, value, maximum_bytes):
    if (value.get("schema_version") != SCHEMA or value.get("codec") != "gzip"
            or value.get("original_name") != trace.name
            or value.get("compressed_name") != trace.name + ".gz"
            or type(value.get("original_bytes")) is not int
            or not 0 <= value["original_bytes"] <= maximum_bytes
            or type(value.get("compressed_bytes")) is not int
            or not 0 < value["compressed_bytes"] <= maximum_bytes + 1024**2):
        raise ValueError("结构进度压缩凭证的路径或大小非法")
    for name in ("original_sha256", "compressed_sha256"):
        sha = value.get(name)
        if not isinstance(sha, str) or len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            raise ValueError("结构进度压缩凭证的SHA非法")


@contextmanager
def open_progress_trace(trace, *, maximum_bytes=MAXIMUM_BYTES, proof=None):
    """读原日志或有完整凭证的压缩件；先验完原字节再交给调用方。"""
    trace = Path(trace)
    proof = _receipt(trace) if proof is None else proof
    with ExitStack() as readers:
        path = trace
        if proof is not None:
            _validate_receipt(trace, proof, maximum_bytes)
            path = trace.with_name(proof["compressed_name"])
        publication = ObjectPublication.for_path(path)
        local = path
        if publication is not None:
            staging = readers.enter_context(tempfile.TemporaryDirectory(prefix="structural-trace-read-"))
            local = Path(staging) / path.name
            expected = proof["compressed_sha256"] if proof else publication.readback_sha256(path)
            publication.stage_verified(path, local, expected_sha256=expected,
                maximum_bytes=maximum_bytes + (1024**2 if proof else 0))
        if proof is not None:
            with local.open("rb") as source:
                compressed = digest(source)
            if compressed != (proof["compressed_sha256"], proof["compressed_bytes"]):
                raise ValueError("结构进度压缩件SHA或大小不同")
            h, size = hashlib.sha256(), 0
            with gzip.open(local, "rb") as source:
                for block in iter(lambda: source.read(1024**2), b""):
                    size += len(block)
                    if size > proof["original_bytes"]:
                        raise ValueError("结构进度解压超出已签收大小")
                    h.update(block)
            if (h.hexdigest(), size) != (proof["original_sha256"], proof["original_bytes"]):
                raise ValueError("结构进度解压后的原字节SHA不同")
            handle = readers.enter_context(gzip.open(local, "rt", encoding="utf-8"))
        else:
            if local.stat().st_size > maximum_bytes:
                raise ValueError("结构进度超出读取预算")
            handle = readers.enter_context(local.open(encoding="utf-8"))
        yield handle


def publish_progress_archive(source, trace):
    """发布完整压缩件及恢复凭证；原文件由原日级生命周期负责。"""
    from algobench.ml.artifacts import atomic_write_json
    source, trace = Path(source), Path(trace)
    if source.name != "scheduler_progress.jsonl" or trace.name != source.name:
        raise ValueError("只压缩结构采集的完整调度进度")
    before = source.stat()
    if source.is_symlink() or before.st_size > MAXIMUM_BYTES:
        raise ValueError("结构进度源不是有界普通文件")
    with tempfile.TemporaryDirectory(prefix="progress-gzip-", dir=source.parent) as work:
        encoded = Path(work) / (trace.name + ".gz")
        h, size = hashlib.sha256(), 0
        with source.open("rb") as incoming, encoded.open("xb") as outgoing:
            with gzip.GzipFile(filename="", fileobj=outgoing, mode="wb", compresslevel=6, mtime=0) as compressed:
                for block in iter(lambda: incoming.read(1024**2), b""):
                    size += len(block)
                    if size > MAXIMUM_BYTES:
                        raise ValueError("结构进度源超出压缩预算")
                    h.update(block)
                    compressed.write(block)
        after = source.stat()
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) or size != before.st_size:
            raise ValueError("压缩期间结构进度源改变")
        with encoded.open("rb") as stream:
            encoded_sha, encoded_size = digest(stream)
        proof = dict(schema_version=SCHEMA, original_name=trace.name, original_sha256=h.hexdigest(),
            original_bytes=size, compressed_name=encoded.name, compressed_sha256=encoded_sha,
            compressed_bytes=encoded_size, codec="gzip", level=6)
        target = trace.with_name(encoded.name)
        publish_file(encoded, target, expected_sha256=encoded_sha,
            object_publication=ObjectPublication.for_path(target))
        with open_progress_trace(trace, proof=proof):
            pass
        local_receipt = Path(work) / receipt_path(trace).name
        atomic_write_json(local_receipt, proof)
        publish_file(local_receipt, receipt_path(trace),
            object_publication=ObjectPublication.for_path(receipt_path(trace)))
        if _receipt(trace) != proof:
            raise ValueError("结构进度恢复凭证回读不同")
        return proof
