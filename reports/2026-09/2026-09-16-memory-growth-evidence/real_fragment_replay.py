"""使用两日隔离诊断的片段重复合并，不计算或验收正式因子结果。"""

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
import pyarrow as pa
import pyarrow.ipc as ipc
from algobench.formal_day_buckets import merge_day_fragments
from algobench.formal_derived_fragments import DerivedFragment
from algobench.formal_worker_memory import reclaim_worker_memory


def load_capture(capture, *, code_limit):
    groups = {}
    rejected = {}
    for stock in sorted(capture.glob("code=*")):
        code = stock.name.removeprefix("code=")
        fragments = []
        try:
            for path in sorted(stock.glob("*.arrow")):
                with pa.OSFile(str(path), "rb") as stream:
                    schema = ipc.open_file(stream).schema
                payload = json.loads(schema.metadata[b"sirui_derived_fragment"])
                fragment = DerivedFragment.from_payload(payload)
                if fragment.code != code or fragment.date != "2026-01-09":
                    raise ValueError("片段身份与捕获目录不符")
                fragments.append(replace(fragment, path=str(path)))
            if fragments:
                groups[code] = fragments
        except Exception as exc:
            rejected[code] = f"{type(exc).__name__}: {exc}"
    selected = sorted(groups, key=lambda c: (-sum(f.row_count for f in groups[c]), c))[:code_limit]
    return [f for code in selected for f in groups[code]], rejected


def rss():
    return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")


def run(args):
    if args.root.exists():
        raise ValueError("重复合并诊断必须使用未占用的目录")
    args.root.mkdir(parents=True)
    fragments, rejected = load_capture(args.capture, code_limit=args.code_limit)
    if not fragments:
        raise ValueError("没有可读取的诊断片段")
    (args.root / "input.json").write_text(json.dumps({"diagnostic_only": True,
        "source_copy_not_formally_sealed": True, "capture": str(args.capture),
        "selected_codes": sorted({f.code for f in fragments}), "fragment_count": len(fragments),
        "input_rows": sum(f.row_count for f in fragments), "rejected_codes": rejected}, indent=2))
    rows = []
    started = time.monotonic()
    for index in range(args.cycles):
        run_id = f"replay-{index:02d}"
        owned = []
        for fragment in fragments:
            target = args.root / "scratch" / run_id / f"date={fragment.date}" / f"code={fragment.code}" / Path(fragment.path).name
            target.parent.mkdir(parents=True, exist_ok=True)
            os.link(fragment.path, target)
            owned.append(replace(fragment, path=str(target), run_id=run_id))
        before = rss()
        committed = merge_day_fragments(owned, output_root=args.root / f"output-{index:02d}",
            scratch_root=args.root / "scratch", date="2026-01-09", bucket_count=64, publication_workers=8)
        assert committed.row_count == sum(f.row_count for f in fragments)
        del owned, committed
        after = rss()
        reclaim = reclaim_worker_memory() if args.reclaim else None
        row = {"cycle": index, "rss_before": before, "rss_after": after,
               "rss_end": rss(), "arrow_live_bytes": pa.total_allocated_bytes(), "reclaim": reclaim}
        rows.append(row)
        with (args.root / "memory.jsonl").open("a") as stream:
            stream.write(json.dumps(row) + "\n")
        print(json.dumps(row), flush=True)
        if row["rss_end"] >= 8 * 1024**3 or time.monotonic() - started >= 600:
            raise RuntimeError("重复合并诊断达到内存或时限停止线")
    growth = rows[-1]["rss_end"] - rows[2]["rss_end"]
    result = {"diagnostic_only": True, "cycles": args.cycles, "code_limit": args.code_limit,
              "reclaim_enabled": args.reclaim, "rows": rows, "post_warmup_growth_bytes": growth,
              "growth_within_128_mib": growth <= 128 * 1024**2, "wall_seconds": time.monotonic() - started}
    (args.root / "result.json").write_text(json.dumps(result, indent=2))
    return 0 if result["growth_within_128_mib"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--code-limit", type=int, default=128)
    parser.add_argument("--cycles", type=int, choices=range(4, 13), default=12)
    parser.add_argument("--reclaim", action="store_true")
    raise SystemExit(run(parser.parse_args()))
