"""Exact, dependency-bound reuse of expensive F40 matching edges."""

from dataclasses import asdict
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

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


def plan_matching_cache_cleanup(
    cache_roots,
    *,
    reference_roots=(),
    max_age_days: float | None = None,
    max_total_bytes: int | None = None,
    now: float | None = None,
):
    """Inventory F40 cache pairs and select only unreferenced valid entries."""
    from .formal_f40_stages import file_sha256

    current = float(time.time() if now is None else now)
    active: set[Path] = set()
    corrupt_references = []
    for reference_root in reference_roots:
        for path in sorted(Path(reference_root).glob("*/*.json")):
            try:
                ref = json.loads(path.read_text(encoding="utf-8"))
                receipt = Path(ref["receipt"]).resolve()
                if ref.get("schema_version") != SCHEMA or file_sha256(receipt) != ref.get("receipt_sha256"):
                    raise ValueError("reference hash mismatch")
                active.add(receipt)
            except (OSError, KeyError, ValueError, json.JSONDecodeError) as exc:
                corrupt_references.append({"path": str(path.resolve()), "error": str(exc)})
    entries = []
    for cache_root in cache_roots:
        root = Path(cache_root).resolve()
        for receipt in sorted(root.glob("*/*.json")):
            data = receipt.with_suffix(".parquet")
            state, error = "valid", None
            try:
                record = json.loads(receipt.read_text(encoding="utf-8"))
                if record.get("key") != receipt.stem or not data.is_file():
                    raise ValueError("cache pair identity is incomplete")
                if file_sha256(data) != record.get("edges_sha256"):
                    raise ValueError("cache edge hash mismatch")
                receipt_sha = file_sha256(receipt)
                data_sha = file_sha256(data)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                state, error = "corrupt", str(exc)
                receipt_sha = file_sha256(receipt) if receipt.is_file() else None
                data_sha = file_sha256(data) if data.is_file() else None
            modified = min(
                [path.stat().st_mtime for path in (receipt, data) if path.exists()],
                default=current,
            )
            entries.append({
                "cache_root": str(root), "receipt": str(receipt.resolve()),
                "data": str(data.resolve()), "receipt_sha256": receipt_sha,
                "data_sha256": data_sha,
                "bytes": sum(path.stat().st_size for path in (receipt, data) if path.exists()),
                "modified_unix": modified,
                "age_days": (current - modified) / 86400,
                "active_reference": receipt.resolve() in active,
                "state": state, "error": error,
            })
    total = sum(item["bytes"] for item in entries if item["state"] == "valid")
    remaining = total
    selected = []
    for item in sorted(entries, key=lambda row: (row["modified_unix"], row["receipt"])):
        expired = max_age_days is not None and item["age_days"] > float(max_age_days)
        over_capacity = max_total_bytes is not None and remaining > int(max_total_bytes)
        if item["state"] == "valid" and not item["active_reference"] and (expired or over_capacity):
            item["action"] = "delete"
            selected.append(item)
            remaining -= item["bytes"]
        else:
            item["action"] = "retain"
    return {
        "schema_version": "f40-cache-cleanup-plan-v1", "created_unix": current,
        "total_bytes": total, "retained_bytes": remaining,
        "delete_bytes": total - remaining, "entries": entries,
        "corrupt_references": corrupt_references,
    }


def execute_matching_cache_cleanup(plan, *, reference_roots=()):
    """Execute one reviewed plan; corruption or newly active references stops deletion."""
    from .formal_f40_stages import file_sha256

    if plan.get("schema_version") != "f40-cache-cleanup-plan-v1":
        raise ValueError("F40 cleanup plan schema differs")
    if plan.get("corrupt_references") or any(
        row.get("state") == "corrupt" for row in plan.get("entries", ())
    ):
        raise ValueError("F40 cleanup refuses corrupt cache or reference evidence")
    active = set()
    for root in reference_roots:
        for path in Path(root).glob("*/*.json"):
            ref = json.loads(path.read_text(encoding="utf-8"))
            active.add(Path(ref["receipt"]).resolve())
    deleted_files, deleted_bytes = 0, 0
    for row in plan.get("entries", ()):
        if row.get("action") != "delete":
            continue
        receipt, data = Path(row["receipt"]), Path(row["data"])
        root = Path(row["cache_root"]).resolve()
        if receipt.resolve() in active:
            raise ValueError("F40 cache became actively referenced after inventory")
        for path, key in ((receipt, "receipt_sha256"), (data, "data_sha256")):
            if not path.resolve().is_relative_to(root) or path.is_symlink():
                raise ValueError("F40 cleanup target escapes cache root")
            if file_sha256(path) != row[key]:
                raise ValueError("F40 cleanup target changed after inventory")
        for path in (data, receipt):
            deleted_bytes += path.stat().st_size
            path.unlink()
            deleted_files += 1
    return {"deleted_files": deleted_files, "deleted_bytes": deleted_bytes}


def cached_f40_matching(episodes, orders, parameters, tick, settings, compute):
    identity = {"schema_version": SCHEMA, "stock": settings.stock,
        "parameters": asdict(parameters), "raw_units_per_tick": float(tick),
        "episodes_sha256": _frame_hash(episodes, EPISODE_COLUMNS),
        "orders_sha256": _frame_hash(orders, ORDER_COLUMNS)}
    key = hashlib.sha256(_canonical(identity)).hexdigest()
    entries = _worker_cache_index(settings.cache_index_path) if settings.cache_index_path else settings.cache_entries
    prior = entries.get(key)
    if prior:
        result = _load(Path(prior), identity)
        _reference(settings, key, Path(prior))
        return result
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
