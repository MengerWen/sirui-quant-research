#!/usr/bin/env python3
"""Compute immutable phase-only daily shards from read-only Doris input."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import tempfile
from contextlib import closing
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
import numpy as np
import pandas as pd
import yaml
from algobench.cancel_phase_panel import compute_cancel_phase_stock_day
from algobench.exchange_observability import require_identified_sse_panel
from algobench.cancel_phase_registry import (
    cancel_phase_columns, cancel_phase_registry_hash, load_cancel_phase_only_registry,
)
from algobench.config import load_config
from algobench.formal_reference import load_formal_dates, load_formal_universe

LABEL = "ret_intraday_vwap_0944_0945_from_d1_0935_last"
CONFIG = ROOT / "因子/algobench/configs/open5m_cancel_phase_2026h1_v1.yaml"
REGISTRY = ROOT / "PLAN/factor_preregister_intraday_open5m_cancel_phase_only_v1.yaml"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def file_hash(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(temp, path)


def validate_dates(dates, *, benchmark=False, full_history=False):
    dates = tuple(dates)
    if benchmark:
        if dates != ("2026-06-30",):
            raise ValueError("benchmark requires exactly 2026-06-30")
    elif full_history:
        if (len(dates) != 601 or dates != tuple(sorted(set(dates)))
                or dates[0] != "2024-01-02" or dates[-1] != "2026-06-30"):
            raise ValueError("full history requires all 601 accepted L1 trading dates from 2024-01-02 through 2026-06-30")
    elif (len(dates) != 116 or dates != tuple(sorted(set(dates)))
          or dates[0] != "2026-01-05" or dates[-1] != "2026-06-30"
          or not set(f"2026-03-{d}" for d in range(23, 28)).issubset(dates)):
        raise ValueError("H1 requires all 116 accepted L1 trading dates including March 23-27")
    return dates


def validate_panel(panel, day, codes):
    if tuple(panel.columns) != ("date", "code", *cancel_phase_columns()):
        raise ValueError("phase panel column contract mismatch")
    if panel.duplicated(["date", "code"]).any() or set(panel["date"]) != {day}:
        raise ValueError("invalid phase stock-day identity")
    if tuple(panel["code"]) != tuple(sorted(codes)):
        raise ValueError("phase panel must cover the entire ordered universe")
    if np.isinf(panel[list(cancel_phase_columns())].to_numpy(dtype=float)).any():
        raise ValueError("phase panel contains infinity")


def day_identity(day, codes, revision, config_hash, input_identity):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("revision must be a full 40-character commit")
    if not codes or tuple(codes) != tuple(sorted(set(codes))):
        raise ValueError("universe must be nonempty, sorted and unique")
    return dict(schema_version="cancel-phase-day-v1", date=day, codes=list(codes),
                universe_hash=digest(list(codes)), revision=revision,
                registry_hash=cancel_phase_registry_hash(), config_hash=config_hash,
                input_identity=input_identity, columns=list(cancel_phase_columns()))


def commit_day(root, identity, panel, diagnostics, telemetry):
    root = Path(root)
    if root.exists():
        raise FileExistsError(f"immutable day already exists: {root}")
    validate_panel(panel, identity["date"], identity["codes"])
    if diagnostics[["date", "code"]].to_dict("records") != panel[["date", "code"]].to_dict("records"):
        raise ValueError("diagnostics must cover the same stock-day keys")
    require_identified_sse_panel(diagnostics)
    temp = root.with_name(f".{root.name}.{uuid4().hex}.pending")
    temp.mkdir(parents=True)
    started = time.perf_counter()
    panel.to_parquet(temp / "factors.parquet", index=False)
    diagnostics.to_parquet(temp / "diagnostics.parquet", index=False)
    telemetry = {**telemetry, "serialization_atomic_commit": time.perf_counter() - started}
    atomic_json(temp / "telemetry.json", telemetry)
    components = [{"path": name, "bytes": (temp / name).stat().st_size,
                   "sha256": file_hash(temp / name)}
                  for name in ("factors.parquet", "diagnostics.parquet", "telemetry.json")]
    manifest = {"identity": identity, "components": components, "rows": len(panel),
                "missing_rates": panel[list(cancel_phase_columns())].isna().mean().to_dict(),
                "status": "complete"}
    atomic_json(temp / "manifest.json", manifest)
    atomic_json(temp / "COMPLETE.json", {"manifest_sha256": file_hash(temp / "manifest.json")})
    os.replace(temp, root)
    return manifest


def validate_day(root, expected_identity=None):
    root = Path(root)
    manifest = json.loads((root / "manifest.json").read_text())
    complete = json.loads((root / "COMPLETE.json").read_text())
    if complete != {"manifest_sha256": file_hash(root / "manifest.json")}:
        raise ValueError("day completion hash mismatch")
    identity = manifest["identity"]
    if expected_identity is not None and identity != expected_identity:
        raise ValueError("day revision/registry/config/input/universe fingerprints differ")
    if identity["registry_hash"] != cancel_phase_registry_hash() or identity["columns"] != list(cancel_phase_columns()):
        raise ValueError("day registry mismatch")
    if manifest["status"] != "complete" or [c["path"] for c in manifest["components"]] != ["factors.parquet", "diagnostics.parquet", "telemetry.json"]:
        raise ValueError("incomplete day component inventory")
    for component in manifest["components"]:
        path = root / component["path"]
        if path.stat().st_size != component["bytes"] or file_hash(path) != component["sha256"]:
            raise ValueError("day output hash/size mismatch")
    panel = pd.read_parquet(root / "factors.parquet")
    validate_panel(panel, identity["date"], identity["codes"])
    if len(panel) != manifest["rows"]:
        raise ValueError("day row count mismatch")
    diagnostics = pd.read_parquet(root / "diagnostics.parquet")
    pd.testing.assert_frame_equal(panel[["date", "code"]], diagnostics[["date", "code"]])
    require_identified_sse_panel(diagnostics)
    return manifest


def build_source_sql(day, codes):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or not codes or any(not re.fullmatch(r"[036]\d{5}", c) for c in codes):
        raise ValueError("invalid source date/universe")
    where = f"date='{day}' AND data_time<'{day} 09:35:00' AND code IN ({','.join(repr(c) for c in codes)})"
    common = "code, channel_no, seq, data_time AS ts, qty"
    return " UNION ALL ".join([
        f"SELECT {common}, 'order' AS etype, side, CAST(price*10000 AS BIGINT) AS price_tick, order_id, 0 AS bid_id, 0 AS ask_id, ord_type FROM `order` WHERE {where}",
        f"SELECT {common}, 'trade' AS etype, side, CAST(price*10000 AS BIGINT) AS price_tick, 0 AS order_id, bid_id, ask_id, '' AS ord_type FROM trade WHERE {where}",
        f"SELECT {common}, 'cancel' AS etype, side, 0 AS price_tick, order_id, 0 AS bid_id, 0 AS ask_id, '' AS ord_type FROM cancel WHERE {where}",
    ]) + " ORDER BY code, channel_no, seq, etype"


def read_source(day, codes):
    sql = build_source_sql(day, codes)
    started = time.perf_counter()
    login, database = os.environ.get("SIRUI_DB_LOGIN_PATH", ""), os.environ.get("SIRUI_DB_NAME", "")
    if not re.fullmatch(r"[\w-]+", login) or not re.fullmatch(r"[\w-]+", database):
        raise ValueError("SIRUI_DB_LOGIN_PATH/SIRUI_DB_NAME are required")
    result = subprocess.run(["mysql", f"--login-path={login}", f"--database={database}",
                             "--batch", "--raw", "--quick", "-e", sql],
                            capture_output=True, check=True, timeout=840)
    read_finished = time.perf_counter()
    frame = parse_source(result.stdout)
    identity = {"source": "Doris", "database": database, "query_sha256": hashlib.sha256(sql.encode()).hexdigest(),
                "bytes": len(result.stdout), "content_sha256": hashlib.sha256(result.stdout).hexdigest(),
                "rows": len(frame), "boundary": "day start <= data_time < 09:35:00"}
    return frame, identity, {"source_discovery_read": read_finished - started,
                             "source_parse": time.perf_counter() - read_finished}


def parse_source(data):
    import pyarrow as pa
    import pyarrow.csv as pc
    types = {name: pa.int64() for name in ("channel_no", "seq", "qty", "price_tick", "order_id", "bid_id", "ask_id")}
    types.update({name: pa.string() for name in ("code", "ts", "etype", "side", "ord_type")})
    table = pc.read_csv(io.BytesIO(data), read_options=pc.ReadOptions(use_threads=False),
                        parse_options=pc.ParseOptions(delimiter="\t"),
                        convert_options=pc.ConvertOptions(column_types=types, null_values=["NULL", "\\N"], strings_can_be_null=True))
    return table.to_pandas(use_threads=False)


class HashingSource(io.RawIOBase):
    def __init__(self, stream):
        self.stream = stream
        self.sha256 = hashlib.sha256()
        self.byte_count = 0
        self.read_seconds=0.;self.hash_seconds=0.

    def readable(self):
        return True

    def readinto(self, target):
        started=time.perf_counter();count = self.stream.readinto(target)
        self.read_seconds+=time.perf_counter()-started
        if count:
            started=time.perf_counter()
            self.sha256.update(memoryview(target)[:count])
            self.hash_seconds+=time.perf_counter()-started
            self.byte_count += count
        return count


def iter_source_frames(stream, timings, *, block_size=8 * 1024 * 1024,arrow_transport=False):
    """Emit complete ordered stocks, retaining only the trailing partial stock."""
    import pyarrow as pa
    import pyarrow.csv as pc
    types = {name: pa.int64() for name in ("channel_no", "seq", "qty", "price_tick", "order_id", "bid_id", "ask_id")}
    types.update({name: pa.string() for name in ("code", "etype", "side", "ord_type")})
    types["ts"] = pa.timestamp("ns")
    started = time.perf_counter()
    reader = pc.open_csv(stream, read_options=pc.ReadOptions(use_threads=False, block_size=block_size),
                         parse_options=pc.ParseOptions(delimiter="\t"),
                         convert_options=pc.ConvertOptions(column_types=types, null_values=["NULL", "\\N"], strings_can_be_null=True))
    timings["source_read_parse_seconds"] = time.perf_counter() - started
    timings["source_frame_conversion_seconds"] = 0.0
    code, parts = None, []
    def convert(items):
        started = time.perf_counter()
        table=pa.concat_tables(items)
        if arrow_transport:
            import pyarrow.compute as compute
            for name in ('code','etype','side','ord_type'):
                column=table.column(name)
                table=table.set_column(table.schema.get_field_index(name),name,compute.dictionary_encode(column))
            result=table
        else:result=table.to_pandas(use_threads=False)
        timings["source_frame_conversion_seconds"] += time.perf_counter() - started
        return result
    with reader:
        while True:
            started = time.perf_counter()
            try:
                batch = next(reader)
            except StopIteration:
                timings["source_read_parse_seconds"] += time.perf_counter() - started
                break
            timings["source_read_parse_seconds"] += time.perf_counter() - started
            table = pa.Table.from_batches([batch])
            names = table["code"].to_numpy()
            if not len(names):
                continue
            cuts = np.r_[0, np.flatnonzero(names[1:] != names[:-1]) + 1, len(names)]
            for left, right in zip(cuts[:-1], cuts[1:]):
                current = str(names[left])
                if code is not None and current < code:
                    raise ValueError("source stocks must be ordered")
                if code is not None and current != code:
                    yield code, convert(parts)
                    parts = []
                code = current
                parts.append(table.slice(int(left), int(right-left)))
        if parts:
            yield code, convert(parts)


def iter_source(day, codes, summary,*,arrow_transport=False):
    sql = build_source_sql(day, codes)
    login, database = os.environ.get("SIRUI_DB_LOGIN_PATH", ""), os.environ.get("SIRUI_DB_NAME", "")
    if not re.fullmatch(r"[\w-]+", login) or not re.fullmatch(r"[\w-]+", database):
        raise ValueError("SIRUI_DB_LOGIN_PATH/SIRUI_DB_NAME are required")
    started = time.perf_counter()
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(["mysql", f"--login-path={login}", f"--database={database}",
                                    "--batch", "--raw", "--quick", "-e", sql],
                                   stdout=subprocess.PIPE, stderr=errors)
        stream = HashingSource(process.stdout)
        rows = 0
        try:
            for code, frame in iter_source_frames(stream, summary,arrow_transport=arrow_transport):
                rows += len(frame)
                yield code, frame
            if process.wait(timeout=840):
                errors.seek(0)
                raise RuntimeError("Doris query failed: " + errors.read(2000).decode(errors="replace"))
            summary["source_stream_wall_seconds"] = time.perf_counter() - started
            summary['source_byte_read_seconds']=stream.read_seconds
            summary['source_byte_hash_seconds']=stream.hash_seconds
            summary["input_identity"] = {"source": "Doris", "database": database,
                "query_sha256": hashlib.sha256(sql.encode()).hexdigest(), "bytes": stream.byte_count,
                "content_sha256": stream.sha256.hexdigest(), "rows": rows,
                "boundary": "day start <= data_time < 09:35:00"}
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()


def run_panel(*, start, end, output, scratch, revision, workers=14, benchmark=False,
              resume=False, full_history=False, config=CONFIG, registry=REGISTRY, progress=None):
    started = time.perf_counter()
    output, scratch = Path(output).resolve(), Path(scratch).resolve()
    if output == scratch or output in scratch.parents or scratch in output.parents:
        raise ValueError("output and scratch must be independent roots")
    if benchmark and (resume or (start, end) != ("2026-06-30", "2026-06-30")):
        raise ValueError("benchmark requires a fresh single day without resume")
    if not benchmark and not full_history and (start, end) != ("2026-01-05", "2026-06-30"):
        raise ValueError("H1 requires the complete frozen range")
    if full_history and (start, end) != ("2024-01-02", "2026-06-30"):
        raise ValueError("full history requires the complete 2024-01-02..2026-06-30 range")
    for root in (output, scratch):
        if root.exists() and any(root.iterdir()) and not resume:
            raise FileExistsError(f"fresh root required: {root}")
        root.mkdir(parents=True, exist_ok=True)
    load_cancel_phase_only_registry(registry)
    config_raw = yaml.safe_load(Path(config).read_text(encoding="utf-8"))
    if workers < 1 or workers > int(os.environ.get("SIRUI_CPU_QUOTA", "16")) - 2:
        raise ValueError("workers must leave two CPUs for source/parser/coordinator")
    reference = load_config(Path(config).with_name(config_raw["reference_config"]))
    calendar_start = "2024-01-02" if full_history else "2026-01-05"
    all_dates = validate_dates(load_formal_dates(reference, start_date=calendar_start, end_date="2026-06-30"), full_history=full_history)
    dates = validate_dates([d for d in all_dates if start <= d <= end], benchmark=benchmark, full_history=full_history)
    universe = load_formal_universe(reference, dates)
    if universe.duplicated(["date", "code"]).any() or set(universe["date"]) != set(dates):
        raise ValueError("accepted L1 universe identity mismatch")
    progress = Path(progress) if progress else output / "progress.json"
    config_hash = digest({"file": file_hash(config), "workers": workers, "worker_internal_threads": 1})
    run = {"schema_version": "cancel-phase-panel-v1", "revision": revision,
           "registry_hash": cancel_phase_registry_hash(), "config_hash": config_hash,
           "dates": list(dates), "dates_hash": digest(list(dates)), "h1_dates": list(all_dates),
           "h1_dates_hash": digest(list(all_dates)), "full_history": full_history, "benchmark": benchmark,
           "workers": workers, "worker_internal_threads": 1, "reused_days": [],
           "performance_limit_seconds": float(config_raw["wall_seconds_limit"]),
           "scratch_root": str(scratch), "started_at": datetime.now(timezone.utc).isoformat(),
           "status": "running", "days": []}
    existing_manifest = output / "run_manifest.json"
    if resume and existing_manifest.exists():
        previous = json.loads(existing_manifest.read_text())
        for key in ("revision", "registry_hash", "config_hash", "dates_hash", "h1_dates_hash", "full_history", "benchmark", "scratch_root"):
            if previous.get(key) != run[key]:
                raise ValueError(f"resume run identity mismatch: {key}")
    atomic_json(output / "run_manifest.json", run)
    completed = 0
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for day in dates:
            day_started = time.perf_counter()
            codes = tuple(sorted(universe.loc[universe["date"].eq(day), "code"].astype(str)))
            shard = output / "days" / day
            if resume and shard.exists():
                frame, source_identity, telemetry = read_source(day, codes)
                identity = day_identity(day, codes, revision, config_hash, source_identity)
                validate_day(shard, identity)
                run["reused_days"].append(day)
                run["days"].append(str(shard))
                continue
            rows, diagnostics, stock_timings = [], [], []
            pending, observed, telemetry = {}, set(), {}
            def consume_one():
                nonlocal completed
                future = next(as_completed(pending))
                pending.pop(future)
                row, diag, timing = future.result()
                rows.append(row); diagnostics.append(diag); stock_timings.append(timing)
                completed += 1
                atomic_json(progress, {"date": day, "completed_stocks": completed,
                                       "day_completed_stocks": len(rows), "day_total_stocks": len(codes)})
            with closing(iter_source(day, codes, telemetry)) as source:
                for code, group in source:
                    if code not in codes or code in observed:
                        raise ValueError("source stock inventory differs from universe")
                    observed.add(code)
                    while len(pending) >= workers * 2:
                        consume_one()
                    pending[pool.submit(compute_cancel_phase_stock_day, group, day=day, code=code)] = code
            empty = pd.DataFrame(columns=["code", "channel_no", "seq", "ts", "qty", "etype", "side", "price_tick", "order_id", "bid_id", "ask_id", "ord_type"])
            for code in sorted(set(codes) - observed):
                while len(pending) >= workers * 2:
                    consume_one()
                pending[pool.submit(compute_cancel_phase_stock_day, empty, day=day, code=code)] = code
            while pending:
                consume_one()
            identity = day_identity(day, codes, revision, config_hash, telemetry.pop("input_identity"))
            panel = pd.DataFrame(rows).sort_values("code").reset_index(drop=True)
            diag_frame = pd.DataFrame(diagnostics).sort_values("code").reset_index(drop=True)
            telemetry["stock_stage_worker_seconds"] = {key: sum(t[key] for t in stock_timings) for key in stock_timings[0]}
            telemetry["total_business_wall_seconds"] = time.perf_counter() - day_started
            telemetry["started_at"] = run["started_at"]
            telemetry["finished_at"] = datetime.now(timezone.utc).isoformat()
            commit_day(shard, identity, panel, diag_frame, telemetry)
            run["days"].append(str(shard))
            atomic_json(output / "run_manifest.json", run)
            print(json.dumps({"date": day, "stocks": len(codes), "seconds": time.perf_counter() - day_started}), flush=True)
    run.update(status="complete", total_business_wall_seconds=time.perf_counter() - started,
               finished_at=datetime.now(timezone.utc).isoformat())
    atomic_json(output / "run_manifest.json", run)
    return run


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("start", "end", "output", "scratch", "revision"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--workers", type=int, default=14)
    p.add_argument("--registry", type=Path, default=REGISTRY)
    p.add_argument("--config", type=Path, default=CONFIG)
    p.add_argument("--progress", type=Path)
    p.add_argument("--benchmark-single-day", action="store_true")
    p.add_argument("--full-history", action="store_true")
    p.add_argument("--resume-compatible-days", action="store_true")
    a = vars(p.parse_args(argv))
    a["benchmark"] = a.pop("benchmark_single_day")
    a["full_history"] = a.pop("full_history")
    a["resume"] = a.pop("resume_compatible_days")
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip() != a["revision"]:
        raise ValueError("business checkout differs from requested revision")
    run_panel(**a)


if __name__ == "__main__":
    main()
