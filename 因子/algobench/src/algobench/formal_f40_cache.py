"""Exact, dependency-bound reuse of expensive F40 matching edges."""

from dataclasses import asdict
from copy import deepcopy
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import tempfile

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .formal_f40_execution import exclusive_file_lock
from .ml.artifacts import atomic_write_json


SCHEMA = "f40-exact-matching-edges-v1"
MIN_CACHE_EDGES = 5_000_000
EPISODE_COLUMNS = ("episode_id", "order_id", "side", "end_ts", "end_seq", "price_tick", "consumed_qty")
ORDER_COLUMNS = ("order_id", "side", "ord_type", "submit_ts", "submit_seq", "submit_price_tick", "submit_qty")


class F40MatchingMemo:
    """单股多版本之间复用完整匹配结果及候选统计，按字节限制驻留。"""
    def __init__(self, max_bytes=64 * 1024**2):
        if type(max_bytes) is not int or not 0 <= max_bytes <= 64 * 1024**2:
            raise ValueError('F40 matching memo budget must be within 64 MiB')
        self.max_bytes = max_bytes
        self.entries = {}
        self.calls = self.hits = self.misses = self.retained_bytes = 0

    def evaluate(self, identity, compute):
        self.calls += 1
        key = hashlib.sha256(_canonical(identity)).hexdigest()
        if key in self.entries:
            self.hits += 1
            matches, counts = self.entries[key]
            return matches.copy(deep=True), deepcopy(counts)
        self.misses += 1
        matches, counts = compute()
        size = int(matches.memory_usage(index=True, deep=True).sum()) + len(json.dumps(counts, default=str).encode())
        if self.retained_bytes + size <= self.max_bytes:
            self.entries[key] = matches.copy(deep=True), deepcopy(counts)
            self.retained_bytes += size
        return matches, counts

    def telemetry(self):
        return dict(calls=self.calls, hits=self.hits, misses=self.misses,
            retained_bytes=self.retained_bytes, max_bytes=self.max_bytes)


def matching_identity(episodes, orders, parameters, tick, settings):
    return {"schema_version": SCHEMA, "stock": settings.stock,
        "parameters": asdict(parameters), "raw_units_per_tick": float(tick),
        "episodes_sha256": _frame_hash(episodes, EPISODE_COLUMNS),
        "orders_sha256": _frame_hash(orders, ORDER_COLUMNS)}


@lru_cache(maxsize=4)
def _worker_cache_index(path):
    # The scheduler serializes its consumer per stock; only send the local index path.
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _frame_hash(frame, columns):
    # Row order and dtypes are included: tie-sensitive inputs must never alias.
    # Drop unrelated pair-workspace attrs before Pandas can deep-copy them during selection.
    selected = pd.DataFrame(frame, copy=False).loc[:, list(columns)]
    table = pa.Table.from_pandas(selected, preserve_index=False)
    table = table.replace_schema_metadata(None)
    digest = hashlib.sha256(table.schema.serialize())
    for batch in table.to_batches(max_chunksize=65_536):
        digest.update(batch.serialize())
    return digest.hexdigest()


def index_matching_cache(roots):
    """List once before scheduling; avoid a remote filesystem miss per light stock."""
    entries = {}
    for root in roots:
        root = Path(root)
        if not root.is_dir():
            raise ValueError(f"F40 matching cache directory is missing: {root}")
        for receipt in sorted(root.glob("*/*.json")):
            if len(receipt.stem) == 64 and all(c in "0123456789abcdef" for c in receipt.stem):
                entries.setdefault(receipt.stem, str(receipt.resolve()))
    return entries


def _load(receipt_path, identity):
    from .formal_f40_stages import file_sha256
    record = json.loads(receipt_path.read_text(encoding="utf-8"))
    key = hashlib.sha256(_canonical(identity)).hexdigest()
    if record.get("identity") != identity or record.get("key") != key:
        raise ValueError("F40 matching cache identity mismatch")
    data_path = receipt_path.with_suffix(".parquet")
    from .formal_artifact_retirement import require_historical_artifact
    require_historical_artifact(data_path)
    if not data_path.is_file() or file_sha256(data_path) != record["edges_sha256"]:
        raise ValueError("F40 matching cache edges hash mismatch")
    frame = pq.ParquetFile(data_path).read().to_pandas()
    if len(frame) != record["matches"] or "source_order_id" not in frame:
        raise ValueError("F40 matching cache edge inventory mismatch")
    matches = frame.loc[:, record["columns"]]
    if len(matches) and (not matches.episode_id.is_unique or not matches.replacement_order_id.is_unique
            or not np.isfinite(matches.W).all() or not (matches.W > identity["parameters"]["lambda40"]).all()):
        raise ValueError("F40 matching cache contains invalid selected edges")
    return matches, record["counts"]


def _reference(settings, key, receipt_path):
    if settings.reference_root:
        from .formal_f40_stages import file_sha256
        name = hashlib.sha256(settings.stock.encode()).hexdigest()
        atomic_write_json(Path(settings.reference_root) / name[:2] / f"{name}.json", {
            "schema_version": SCHEMA, "stock": settings.stock, "key": key,
            "receipt": str(receipt_path.resolve()), "receipt_sha256": file_sha256(receipt_path)})


def validate_matching_references(root):
    """Resume must retain and verify the edge evidence referenced by completed scoring."""
    from .formal_f40_stages import file_sha256
    count = 0
    for path in Path(root).glob("*/*.json"):
        ref = json.loads(path.read_text(encoding="utf-8"))
        receipt = Path(ref["receipt"])
        if ref.get("schema_version") != SCHEMA or file_sha256(receipt) != ref["receipt_sha256"]:
            raise ValueError("F40 matching reference hash mismatch")
        record = json.loads(receipt.read_text(encoding="utf-8"))
        if record.get("key") != ref["key"]:
            raise ValueError("F40 matching reference identity mismatch")
        _load(receipt, record["identity"])
        count += 1
    return count


def cached_f40_matching(episodes, orders, parameters, tick, settings, compute):
    identity = matching_identity(episodes, orders, parameters, tick, settings)
    key = hashlib.sha256(_canonical(identity)).hexdigest()
    if settings.matching_cache_telemetry is not None:
        settings.matching_cache_telemetry.setdefault('requested_keys',[]).append(key)
    entries = _worker_cache_index(settings.cache_index_path) if settings.cache_index_path else settings.cache_entries
    prior = entries.get(key)
    if prior:
        result = _load(Path(prior), identity)
        if settings.matching_cache_telemetry is not None:
            settings.matching_cache_telemetry.setdefault('reused_keys',[]).append(key)
        _reference(settings, key, Path(prior))
        return result
    if settings.require_matching_cache:
        raise ValueError('F40 required matching cache does not match the complete current dependency identity')
    matches, counts = compute()
    if not settings.cache_root or counts["retained_candidates"] < MIN_CACHE_EDGES:
        return matches, counts
    if not settings.matching_lock:
        raise ValueError("persistent F40 matching requires a local task lock")
    from .formal_f40_stages import file_sha256
    receipt = Path(settings.cache_root) / key[:2] / f"{key}.json"
    receipt.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(Path(settings.matching_lock).parent / f"cache-{key}.lock"):
        if receipt.exists():
            _load(receipt, identity)
        else:
            edges = matches.copy()
            edges.attrs.clear()
            edges["source_order_id"] = episodes.set_index("episode_id").order_id.reindex(matches.episode_id).to_numpy(dtype=np.int64)
            fd, temporary = tempfile.mkstemp(prefix=f".{key}-", suffix=".parquet", dir=receipt.parent)
            os.close(fd)
            try:
                pq.write_table(pa.Table.from_pandas(edges, preserve_index=False), temporary, compression="zstd")
                os.replace(temporary, receipt.with_suffix(".parquet"))
            finally:
                Path(temporary).unlink(missing_ok=True)
            atomic_write_json(receipt, {"identity": identity, "key": key,
                "business_revision": settings.business_revision,
                "matches": len(matches), "columns": list(matches.columns), "counts": counts,
                "edges_sha256": file_sha256(receipt.with_suffix(".parquet"))})
    entries[key] = str(receipt.resolve())
    _reference(settings, key, receipt)
    return matches, counts
