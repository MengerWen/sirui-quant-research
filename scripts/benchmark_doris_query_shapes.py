#!/usr/bin/env python3
"""对比分组定标 L2 的两种 Doris 取数写法，并核对取回的原始行是否逐行一致。

legacy：01c7e85b 版本的写法（order、trade 按代码交错各拆 2 条，code IN 列表，ORDER BY code），
601 日预检前 577 天按它取数。
code_range：现在生产的 build_calibration_query_plan，按连续 code 区间分页，不用 IN、不排序。

两种写法都一次只发一条查询，记录首字节时间、耗时、返回行数和字节数。取回的行按当天股票池过滤后
排序求 SHA-256，逐表核对两种写法是否一致。每条 SQL 带注释标签，便于在 Doris 审计日志里按标签查
扫描量。北京时间 08:50–09:35 公司策略和实盘交易使用数据库，这段时间脚本拒绝发查询。
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "lv2_snapshot_workspace/src") not in sys.path:
    sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))
from snapshot.io import BEIJING, build_select_sql, seconds_until_doris_allowed  # noqa: E402
from snapshot.query_plan import QueryPlan  # noqa: E402

ENGINE_PATH = ROOT / "scripts/run_open5m_kernel_calibration_szse_history.py"
CONFIG_PATH = ROOT / "因子/algobench/configs/formal_kernel_calibration_open5m_2024_2026q2_v1.yaml"
TABLES = ("order", "trade", "cancel")
VARIANTS = ("legacy", "code_range")
TAG_PREFIX = "sirui-doris-shape-bench"
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TAG_PART_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")
_STDERR_LIMIT = 64 << 10


def require_outside_quiet_window(now: datetime | None = None) -> None:
    if seconds_until_doris_allowed(now) > 0:
        raise RuntimeError("Beijing time is inside 08:50-09:35; Doris queries are not allowed")


def tag_comment(*parts: str) -> str:
    if not parts or any(not _TAG_PART_RE.fullmatch(str(part)) for part in parts):
        raise ValueError("tag parts must be non-empty and use [A-Za-z0-9_.:-]")
    return "/* " + " ".join((TAG_PREFIX, *map(str, parts))) + " */"


def legacy_plan(plan: QueryPlan) -> QueryPlan:
    """同一天、同一股票池和时间窗下，01c7e85b 版本生成的查询计划。"""
    return QueryPlan.create(
        plan.date, plan.codes, tables=plan.tables,
        data_time_intervals_by_table=dict(plan.data_time_intervals_by_table),
        columns_by_table=dict(plan.columns_by_table), table_parallelism=3, order_by_code_only=True,
        stream_query_shards_by_table={"order": 2, "trade": 2}, shared_stream_parser_budget=True,
        prestart_compute_pool=True)


def variant_queries(variant: str, plan: QueryPlan, run_id: str) -> list[tuple[str, str, tuple[str, ...], str]]:
    """按生产的发出顺序列出 (表, 标签, 本条负责的股票, SQL)。"""
    if variant == "legacy":
        queries = [(table, f"shard{index}", spec) for table, index, spec in legacy_plan(plan).streaming_specs()]
    elif variant == "code_range":
        queries = [(table, f"page{index}", plan.code_range_spec(table, page))
                   for index, page in enumerate(plan.code_range_pages()) for table in TABLES]
    else:
        raise ValueError(f"unknown variant: {variant}")
    return [(table, label, spec.codes, tag_comment(run_id, plan.date, table, variant, label) + " " + build_select_sql(spec))
            for table, label, spec in queries]


@dataclass
class QueryResult:
    data: bytes
    first_byte_seconds: float | None
    elapsed_seconds: float
    returncode: int
    stderr: str


def run_query(command, sql: str, timeout_seconds: float, chunk_bytes: int = 4 << 20) -> QueryResult:
    """发出一条查询并尽快读完输出；只记录客户端看到的首字节时间和总耗时。"""
    started = time.perf_counter()
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, bufsize=0)
    timed_out = threading.Event()

    def kill_on_timeout():
        timed_out.set()
        process.kill()

    stderr_kept = bytearray()

    def drain_stderr():
        for chunk in iter(lambda: process.stderr.read(8192), b""):
            stderr_kept.extend(chunk[:max(0, _STDERR_LIMIT - len(stderr_kept))])

    watchdog = threading.Timer(timeout_seconds, kill_on_timeout)
    stderr_thread = threading.Thread(target=drain_stderr, daemon=True)
    watchdog.start()
    stderr_thread.start()
    chunks, first = [], None
    try:
        process.stdin.write(sql.encode("utf-8") + b"\n")
        process.stdin.close()
        for chunk in iter(lambda: process.stdout.read(chunk_bytes), b""):
            if first is None:
                first = time.perf_counter() - started
            chunks.append(chunk)
        returncode = process.wait()
    except BaseException:
        process.kill()
        process.wait()
        raise
    finally:
        watchdog.cancel()
    elapsed = time.perf_counter() - started
    stderr_thread.join(timeout=5)
    if timed_out.is_set():
        raise TimeoutError(f"query exceeded {timeout_seconds} seconds")
    return QueryResult(b"".join(chunks), first, elapsed, returncode,
                       bytes(stderr_kept).decode("utf-8", errors="replace"))


class RowDigest:
    """按当天股票池过滤取回的行；结束时给出行数、整体排序后的 SHA-256 和逐股行数。"""

    def __init__(self, universe, code_index: int):
        self.universe = frozenset(code.encode("ascii") for code in universe)
        self.code_index = code_index
        self.lines: list[bytes] = []
        self.discarded = 0

    def _code(self, line: bytes) -> bytes:
        return line.split(b"\t", self.code_index + 1)[self.code_index]

    def add(self, data: bytes) -> tuple[int, int]:
        lines = data.split(b"\n")
        if lines and lines[-1] == b"":
            lines.pop()
        kept = [line for line in lines if self._code(line) in self.universe]
        self.lines.extend(kept)
        self.discarded += len(lines) - len(kept)
        return len(lines), len(kept)

    def finish(self) -> tuple[dict, Counter]:
        self.lines.sort()
        digest = hashlib.sha256()
        for line in self.lines:
            digest.update(line)
            digest.update(b"\n")
        counts = Counter(self._code(line).decode("ascii") for line in self.lines)
        summary = {"rows": len(self.lines), "discarded_rows": self.discarded, "sha256": digest.hexdigest()}
        self.lines = []
        return summary, counts


def count_differences(left: Counter, right: Counter, limit: int = 50) -> list[dict]:
    codes = sorted(code for code in set(left) | set(right) if left[code] != right[code])
    return [{"code": code, "legacy": left[code], "code_range": right[code]} for code in codes[:limit]]


def production_reference(run_root: Path, day: str) -> dict:
    receipt = json.loads((run_root / "l2/completed_dates" / f"date={day}.json").read_text(encoding="utf-8"))
    tables = {}
    for line in (run_root / "l2/performance/query_telemetry.jsonl").read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("date") == day:
            tables[row["table"]] = {key: row.get(key) for key in (
                "query_count", "code_count", "rows", "bytes_read", "first_row_seconds", "elapsed_seconds")}
    return {"source_universe_sha256": receipt["source_universe_sha256"], "tables": tables}


def load_engine():
    spec = importlib.util.spec_from_file_location("doris_shape_bench_engine", ENGINE_PATH)
    engine = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = engine
    spec.loader.exec_module(engine)
    return engine


def daily_universes(engine, reference_root: Path, days) -> dict[str, tuple[str, ...]]:
    """与生产 L2 相同：accepted L1 缓存的时点股票池，取深市并按配置的代码规则过滤。"""
    config = engine.load_full_period_calibration_config(CONFIG_PATH)
    universe = engine.load_cancel_lag_universe(reference_root, list(days))
    universe = universe.loc[universe["market"].astype(str).eq("szse")
                            & universe["code"].astype(str).str.fullmatch(config.code_pattern)]
    result = {day: tuple(sorted(universe.loc[universe["date"].astype(str).eq(day), "code"].astype(str)))
              for day in days}
    empty = [day for day, codes in result.items() if not codes]
    if empty:
        raise ValueError(f"empty source universe on {empty}")
    return result


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--date", action="append", required=True, help="交易日，可重复")
    parser.add_argument("--output-root", type=Path, required=True, help="新的运行目录，不能已存在")
    parser.add_argument("--reference-root", type=Path, required=True, help="accepted L1 缓存所在的 algobench 输出根目录")
    parser.add_argument("--production-run-root", type=Path,
                        help="生产运行目录；提供时核对股票池哈希，并附上生产当天的取数记录")
    parser.add_argument("--variants", default=",".join(VARIANTS))
    parser.add_argument("--pause-seconds", type=float, default=1.0, help="两条查询之间的间隔")
    parser.add_argument("--query-timeout", type=float, default=600.0)
    args = parser.parse_args(argv)
    args.variants = tuple(item for item in args.variants.split(",") if item)
    if not args.variants or any(item not in VARIANTS for item in args.variants):
        parser.error(f"--variants must be drawn from {VARIANTS}")
    if any(not _DATE_RE.fullmatch(day) for day in args.date) or len(set(args.date)) != len(args.date):
        parser.error("--date values must be unique YYYY-MM-DD")
    return args


def atomic_json(path: Path, value) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def git_identity() -> dict:
    def git(*arguments):
        return subprocess.run(["git", *arguments], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    return {"head": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain=v1", "--untracked-files=no"))}


def peak_rss_bytes() -> int | None:
    try:
        import resource
    except ImportError:
        return None
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024


def write_summary(path: Path, result: dict) -> None:
    lines = [f"# Doris 取数写法对比 {result['run_id']}", "",
             "两种写法都一次只发一条查询。legacy 在生产中是五条同时发出，生产当天的记录附在最后。", "",
             "| 日期 | 写法 | 表 | 查询数 | 首条首字节（秒） | 各条耗时合计（秒） | 单条最多行 | 读回 MB | 本地丢弃行 |",
             "|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for day, day_result in result["dates"].items():
        for variant in day_result["variant_order"]:
            for table, item in day_result["variants"][variant].items():
                lines.append(f"| {day} | {variant} | {table} | {item['queries']} | {item['first_query_first_byte_seconds']:.2f} "
                             f"| {item['elapsed_seconds_sum']:.2f} | {item['max_lines_per_query']:,} "
                             f"| {item['bytes'] / 1e6:,.0f} | {item['discarded_rows']:,} |")
    lines += ["", "## 数据核对", "", "| 日期 | 表 | 行数 legacy | 行数 code_range | 逐行一致 |", "|---|---|---:|---:|---|"]
    for day, day_result in result["dates"].items():
        for table, item in day_result.get("comparison", {}).items():
            lines.append(f"| {day} | {table} | {item['rows_legacy']:,} | {item['rows_code_range']:,} "
                         f"| {'是' if item['identical'] else '否'} |")
    lines += ["", "## 生产记录", "", "| 日期 | 表 | 查询数 | 首行（秒） | 耗时（秒） | 行数 |", "|---|---|---:|---:|---:|---:|"]
    for day, day_result in result["dates"].items():
        for table, item in day_result.get("production", {}).get("tables", {}).items():
            lines.append(f"| {day} | {table} | {item['query_count']} | {item['first_row_seconds']:.2f} "
                         f"| {item['elapsed_seconds']:.2f} | {item['rows']:,} |")
    lines += ["", f"每条 SQL 开头带 `/* {TAG_PREFIX} {result['run_id']} … */` 标签，可在 Doris 审计日志里按标签查扫描行数和字节。", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def main(argv=None) -> int:
    args = parse_args(argv)
    require_outside_quiet_window()
    engine = load_engine()
    from snapshot.io import _mysql_command
    from snapshot.paths import DB_LOGIN_PATH, DB_NAME

    command = _mysql_command(login_path=DB_LOGIN_PATH, database=DB_NAME) + ["--comments"]
    universes = daily_universes(engine, args.reference_root, args.date)
    production = {day: production_reference(args.production_run_root, day) for day in args.date} \
        if args.production_run_root else {}
    for day, codes in universes.items():
        actual = engine.sequence_hash([f"{day}|{code}" for code in codes])
        expected = production.get(day, {}).get("source_universe_sha256")
        if expected is not None and expected != actual:
            raise ValueError(f"{day} universe differs from the production receipt: {actual} != {expected}")

    args.output_root.mkdir(parents=True, exist_ok=False)
    (args.output_root / "sql").mkdir()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    result = {"run_id": run_id, "started_at": datetime.now(BEIJING).isoformat(), "git": git_identity(),
              "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "settings": {"dates": args.date, "variants": args.variants, "pause_seconds": args.pause_seconds,
                           "query_timeout": args.query_timeout, "mysql_command": command},
              "dates": {}}
    with (args.output_root / "queries.jsonl").open("x", encoding="utf-8") as log:
        for day_index, day in enumerate(args.date):
            universe = universes[day]
            plan = engine.build_calibration_query_plan(day, universe)
            # 隔天交换先后顺序，减少数据库缓存对后跑写法的偏向。
            order = args.variants if day_index % 2 == 0 else tuple(reversed(args.variants))
            day_result = {"universe_count": len(universe), "code_range_pages": len(plan.code_range_pages()),
                          "variant_order": list(order), "production": production.get(day, {}), "variants": {}}
            result["dates"][day] = day_result
            counts: dict[tuple[str, str], Counter] = {}
            digests: dict[tuple[str, str], dict] = {}
            for variant in order:
                rows = {table: RowDigest(universe, plan.columns_by_table[table].index("code")) for table in TABLES}
                records: dict[str, list[dict]] = {table: [] for table in TABLES}
                for table, label, codes, sql in variant_queries(variant, plan, run_id):
                    require_outside_quiet_window()
                    sql_path = args.output_root / "sql" / f"{day}-{variant}-{table}-{label}.sql"
                    sql_path.write_text(sql + "\n", encoding="utf-8")
                    started_at = datetime.now(BEIJING).isoformat()
                    answer = run_query(command, sql, args.query_timeout)
                    lines, kept = rows[table].add(answer.data) if answer.returncode == 0 else (0, 0)
                    record = {"date": day, "variant": variant, "table": table, "label": label,
                              "code_count": len(codes), "first_code": codes[0], "last_code": codes[-1],
                              "sql_sha256": hashlib.sha256(sql.encode("utf-8")).hexdigest(),
                              "sql_path": str(sql_path.relative_to(args.output_root)), "started_at": started_at,
                              "first_byte_seconds": answer.first_byte_seconds,
                              "elapsed_seconds": answer.elapsed_seconds, "bytes": len(answer.data),
                              "lines": lines, "retained_rows": kept, "returncode": answer.returncode,
                              "stderr": answer.stderr}
                    log.write(json.dumps(record, ensure_ascii=False) + "\n")
                    log.flush()
                    if answer.returncode != 0:
                        raise RuntimeError(f"mysql exited with {answer.returncode} on {sql_path.name}: {answer.stderr}")
                    records[table].append(record)
                    time.sleep(args.pause_seconds)
                day_result["variants"][variant] = {}
                for table in TABLES:
                    summary, counts[(variant, table)] = rows[table].finish()
                    digests[(variant, table)] = summary
                    items = records[table]
                    day_result["variants"][variant][table] = {
                        "queries": len(items), **summary,
                        "bytes": sum(item["bytes"] for item in items),
                        "elapsed_seconds_sum": sum(item["elapsed_seconds"] for item in items),
                        "first_query_first_byte_seconds": items[0]["first_byte_seconds"] or 0.0,
                        "max_lines_per_query": max(item["lines"] for item in items),
                        "max_elapsed_seconds": max(item["elapsed_seconds"] for item in items)}
                atomic_json(args.output_root / "RESULT.json", result)
            if set(VARIANTS) <= set(order):
                day_result["comparison"] = {table: {
                    "rows_legacy": digests[("legacy", table)]["rows"],
                    "rows_code_range": digests[("code_range", table)]["rows"],
                    "identical": digests[("legacy", table)]["sha256"] == digests[("code_range", table)]["sha256"],
                    "per_code_differences": count_differences(counts[("legacy", table)], counts[("code_range", table)])}
                    for table in TABLES}
            atomic_json(args.output_root / "RESULT.json", result)
    result.update(finished_at=datetime.now(BEIJING).isoformat(), peak_rss_bytes=peak_rss_bytes())
    checks = [item["identical"] for day in result["dates"].values() for item in day.get("comparison", {}).values()]
    identical = all(checks) if checks else None
    result["all_tables_identical"] = identical
    atomic_json(args.output_root / "RESULT.json", result)
    write_summary(args.output_root / "SUMMARY.md", result)
    print(json.dumps({"output_root": str(args.output_root), "run_id": run_id, "all_tables_identical": identical},
                     ensure_ascii=False))
    return 1 if identical is False else 0


if __name__ == "__main__":
    sys.exit(main())
