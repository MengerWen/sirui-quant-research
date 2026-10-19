"""Zero-query order-number evidence from retained all-channel company pages."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import subprocess
import time

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import OLD, TABLES, load_raw, sha, write
from algobench.sse_order_id_audit import first_appearances, collision_summary, audit_scope, gap_summary


def run(day: str, out: Path) -> dict:
    started = time.perf_counter()
    raw = OLD / f"sse-input-{day}"
    tables, sources, omitted = {}, [], []
    for name in TABLES:
        manifest_path = raw / f"{name}-complete.json"
        manifest = json.loads(manifest_path.read_text())
        if manifest["date"] != day:
            raise ValueError("input date mismatch")
        fields = ["seq", "channel_no", "code", "data_time"] + (
            ["bid_id", "ask_id"] if name == "trade" else ["order_id"])
        if not set(fields).issubset(manifest["fields"]):
            omitted.append(dict(table=name, unavailable_fields=sorted(set(fields)-set(manifest["fields"]))))
            continue
        tables[name] = load_raw(raw, name, columns=fields)
        if tables[name].data_time.ge(day+" 09:35:00").any():
            raise ValueError("input outside exclusive cutoff")
        sources.append(dict(table=name, manifest=str(manifest_path), sha256=sha(manifest_path),
                            pages=len(manifest["files"]), rows=len(tables[name])))
    read_seconds = time.perf_counter()-started
    first = first_appearances(tables)
    del tables
    target = out / day
    target.mkdir(parents=True, exist_ok=True)
    results = {}
    for label, scope in (("channel", ("channel_no",)), ("security", ("code",)),
                         ("channel_security", ("channel_no", "code"))):
        summary, gaps = audit_scope(first, scope)
        summary.to_json(target/f"{label}-summary.json", orient="records", indent=2)
        if not gaps.empty:
            gaps.to_parquet(target/f"{label}-gaps.parquet", index=False)
        results[label] = dict(groups=len(summary), monotone_groups=int(summary.monotone_by_first_bizindex.sum()),
                             arrival_reversals=int(summary.arrival_reversals.sum()),
                             repeated_numbers=int(summary.repeated_numbers.sum()), **gap_summary(gaps))
    first.to_parquet(target/"first-appearance.parquet", index=False)
    coverage_path = Path("/home/wenjie/hdd-store/outputs/sirui/sse-stage1-20261011/integrity") / f"{day}-coverage.json"
    result = dict(date=day, schema="sse-order-number-audit-v1", collisions=collision_summary(first),
                  scopes=results, sources=sources, unavailable=omitted,
                  channel_message_coverage=json.loads(coverage_path.read_text()),
                  unobserved_number_interpretation="numeric gaps; no certification as unpublished orders",
                  new_queries=0, read_seconds=read_seconds, seconds=time.perf_counter()-started,
                  code_sha256=sha(Path(__file__)),
                  revision=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip())
    write(target/"summary.json", result)
    print(json.dumps(dict(date=day, collisions=result["collisions"], seconds=result["seconds"],
                         new_queries=0)), flush=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--dates", nargs="+", default=["2024-01-02", "2026-06-30"])
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    write(args.output/"receipt.json", dict(days=[run(day, args.output) for day in args.dates], new_queries=0))
