"""重放已捕获明细，对比指定 Git 版本与工作树的单桶校验内存和耗时。"""

import argparse
import gc
import hashlib
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import types

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))


def prepare(directory, copies, row_limit=None):
    import pyarrow as pa
    import pyarrow.ipc as ipc
    import pyarrow.parquet as pq
    from algobench.formal_response_audit import response_winner_summary
    from algobench.formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
    source = directory / "response.arrow"
    with pa.OSFile(str(source), "rb") as stream:
        table = ipc.open_file(stream).read_all()
    if row_limit is not None:
        table = table.slice(0, row_limit)
    parameters = json.loads((directory / "runtime_parameters.json").read_text())["parameters"]
    frame = table.drop(["date", "code"]).to_pandas()
    summary = response_winner_summary(frame, parameters["theta_wall_seconds"], parameters["theta_events"])
    codes = [f"{index:06d}" for index in range(copies)]
    parts = [table.set_column(table.column_names.index("code"), "code", pa.array([code] * len(table)))
             for code in codes]
    path = directory / "bucket.parquet"
    pq.write_table(pa.concat_tables(parts), path)
    entries = {kind: {} for kind in RAW_BANK_AUDIT_SCHEMAS}
    entries["response_template_winners"] = {code: dict(row_count=len(table)) for code in codes}
    manifest = dict(date=table["date"][0].as_py(), stock_proxy_bank_telemetry=[
        dict(code=code, response_template_winners=summary) for code in codes])
    payload = dict(manifest=manifest, entries=entries, copies=copies, source_rows=len(table), row_limit=row_limit,
        source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        bucket_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    (directory / "fixture.json").write_text(json.dumps(payload))
    print(json.dumps({key: value for key, value in payload.items() if key not in {"manifest", "entries"}}))


def worker(directory, revision):
    import numpy as np
    import psutil
    import pyarrow as pa
    import algobench
    if revision != "working":
        for leaf in ("formal_mechanism_distributions", "formal_raw_bank_diagnostics"):
            name = "algobench." + leaf
            source = subprocess.check_output(["git", "show", f"{revision}:因子/algobench/src/algobench/{leaf}.py"], cwd=ROOT).decode("utf-8")
            module = types.ModuleType(name)
            module.__package__ = "algobench"
            module.__file__ = str(ROOT / "因子/algobench/src/algobench" / (leaf + ".py"))
            sys.modules[name] = module
            setattr(algobench, leaf, module)
            exec(compile(source, module.__file__, "exec"), module.__dict__)
    from algobench.formal_raw_bank_diagnostics import _verify_audit_bucket
    from algobench.formal_response_audit import _any_triggered
    from algobench import formal_raw_consensus_audit, formal_f63_scale_audit
    _any_triggered(np.array([], dtype=np.int64), np.array([], dtype=np.int64),
                   np.array([0], dtype=np.int32), np.array([], dtype=np.int64))
    fixture = json.loads((directory / "fixture.json").read_text())
    path = directory / "bucket.parquet"
    job = (fixture["manifest"], fixture["entries"], {"response_template_winners__0": path},
           {"response_template_winners__0": fixture["bucket_sha256"]}, (), True)
    gc.collect()
    pa.default_memory_pool().release_unused()
    process = psutil.Process()
    start_rss = process.memory_info().rss
    peak = [start_rss]
    stopped = threading.Event()
    def sample():
        while not stopped.wait(.005):
            peak[0] = max(peak[0], process.memory_info().rss)
    observer = threading.Thread(target=sample, daemon=True)
    observer.start()
    started = time.perf_counter()
    try:
        counts, distribution = _verify_audit_bucket(job)
    finally:
        elapsed = time.perf_counter() - started
        peak[0] = max(peak[0], process.memory_info().rss)
        stopped.set()
        observer.join()
    digest = hashlib.sha256(distribution.sort_index().to_csv().encode()).hexdigest()
    return dict(revision=revision, seconds=elapsed, peak_rss_bytes=peak[0], start_rss_bytes=start_rss,
        incremental_peak_bytes=peak[0]-start_rss, counts=counts, distribution_sha256=digest,
        python=sys.version, arrow=pa.__version__)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--copies", type=int, default=4)
    parser.add_argument("--row-limit", type=int)
    parser.add_argument("--worker")
    parser.add_argument("--baseline", default="a42fe8c56be224048f05cf8085b95120260b71fc")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.copies < 1 or (args.row_limit is not None and args.row_limit < 1):
        parser.error("copies and row-limit must be positive")
    if args.prepare:
        prepare(args.input, args.copies, args.row_limit)
    elif args.worker:
        print(json.dumps(worker(args.input, args.worker)))
    else:
        if args.output is None:
            parser.error("--output is required for a comparison")
        env = os.environ.copy()
        for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
            env[key] = "1"
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        results = []
        for revision in (args.baseline, "working", "working", args.baseline, args.baseline, "working"):
            result = subprocess.run([sys.executable, __file__, "--input", str(args.input), "--worker", revision],
                env=env, creationflags=flags, check=True, capture_output=True, text=True, timeout=180)
            record = json.loads(result.stdout.strip().splitlines()[-1])
            results.append(record)
            print(json.dumps(record), flush=True)
            args.output.write_text(json.dumps(results, indent=2))
        assert len({row["distribution_sha256"] for row in results}) == 1
        assert all(row["counts"] == results[0]["counts"] for row in results)


if __name__ == "__main__":
    main()
