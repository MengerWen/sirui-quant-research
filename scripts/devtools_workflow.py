#!/usr/bin/env python3
"""思瑞服务器诊断与 C++ 工具链统一入口（doctor / mem / trace / tcmalloc / sanitize / hang / sccache）。"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

HEAP_LINE_RE = re.compile(
    r"^\s*(\d+):\s*(\d+)\s*\[\s*(\d+):\s*(\d+)\s*\]\s*@\s*(.*)$"
)
MAP_LINE_RE = re.compile(
    r"^([0-9a-fA-F]+)-([0-9a-fA-F]+)\s+([rwxps-]{4})\s+([0-9a-fA-F]+)\s+\S+\s+\d+\s+(\S.*)$"
)
QUOTA_RE = re.compile(r"^\s*\S+\s+(\d+)M\s+(\d+)M\s+(\d+)M", re.MULTILINE)


@dataclass(frozen=True)
class HeapEntry:
    inuse_objs: int
    inuse_bytes: int
    alloc_objs: int
    alloc_bytes: int
    addrs: tuple[int, ...]


@dataclass(frozen=True)
class MappedSegment:
    start: int
    end: int
    perms: str
    offset: int
    path: str

    def file_offset_for(self, addr: int) -> int:
        return addr - self.start + self.offset


def parse_tcmalloc_heap(text: str) -> tuple[list[HeapEntry], list[MappedSegment]]:
    entries: list[HeapEntry] = []
    mappings: list[MappedSegment] = []
    in_maps = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("MAPPED_LIBRARIES:"):
            in_maps = True
            continue
        if line.startswith("heap profile:"):
            continue
        if in_maps:
            m = MAP_LINE_RE.match(line)
            if m:
                mappings.append(
                    MappedSegment(
                        start=int(m.group(1), 16),
                        end=int(m.group(2), 16),
                        perms=m.group(3),
                        offset=int(m.group(4), 16),
                        path=m.group(5).strip(),
                    )
                )
            continue
        m = HEAP_LINE_RE.match(raw_line)
        if m:
            addr_tokens = [tok for tok in m.group(5).split() if tok.startswith("0x")]
            entries.append(
                HeapEntry(
                    inuse_objs=int(m.group(1)),
                    inuse_bytes=int(m.group(2)),
                    alloc_objs=int(m.group(3)),
                    alloc_bytes=int(m.group(4)),
                    addrs=tuple(int(tok, 16) for tok in addr_tokens),
                )
            )
    return entries, mappings


def find_segment(addr: int, mappings: list[MappedSegment]) -> MappedSegment | None:
    for seg in mappings:
        if seg.start <= addr < seg.end and "x" in seg.perms:
            return seg
    for seg in mappings:
        if seg.start <= addr < seg.end:
            return seg
    return None


def _is_noise_lib(path: str) -> bool:
    return any(tok in path for tok in ("libtcmalloc", "libc.so", "ld-linux", "[vdso]"))


def _symbolize_batch(
    addr2line_bin: str, binary: str, offsets: list[int]
) -> dict[int, str]:
    if not offsets:
        return {}
    cmd = [addr2line_bin, "-e", binary, "-f", "-C", *[hex(x) for x in offsets]]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        return {}
    lines = proc.stdout.splitlines()
    out: dict[int, str] = {}
    for idx, off in enumerate(offsets):
        if 2 * idx + 1 < len(lines):
            fn = lines[2 * idx].strip()
            loc = lines[2 * idx + 1].strip()
            if fn and fn != "??":
                out[off] = f"{fn} ({loc})"
    return out


def symbolize_heap_entries(
    entries: list[HeapEntry],
    mappings: list[MappedSegment],
    *,
    top: int = 15,
    addr2line_bin: str = "/usr/bin/addr2line",
) -> list[dict[str, object]]:
    ranked = sorted(entries, key=lambda e: (e.alloc_bytes, e.inuse_bytes), reverse=True)[:top]
    by_bin_rel: dict[str, set[int]] = {}
    by_bin_abs: dict[str, set[int]] = {}
    frame_info: list[list[tuple[int, MappedSegment | None]]] = []
    for entry in ranked:
        frames: list[tuple[int, MappedSegment | None]] = []
        for addr in entry.addrs:
            seg = find_segment(addr, mappings)
            frames.append((addr, seg))
            if seg and not seg.path.startswith("[") and Path(seg.path).is_file():
                by_bin_rel.setdefault(seg.path, set()).add(seg.file_offset_for(addr))
                by_bin_abs.setdefault(seg.path, set()).add(addr)
        frame_info.append(frames)

    rel_syms: dict[str, dict[int, str]] = {}
    abs_syms: dict[str, dict[int, str]] = {}
    if Path(addr2line_bin).is_file():
        for binary, offs in by_bin_rel.items():
            rel_syms[binary] = _symbolize_batch(addr2line_bin, binary, sorted(offs))
        for binary, addrs in by_bin_abs.items():
            missing = [a for a in sorted(addrs) if not rel_syms.get(binary, {}).get(a)]
            # Only fallback to raw address if needed for non-PIE binaries.
            if missing and any(
                not rel_syms.get(binary, {}).get(seg.file_offset_for(a))
                for frames in frame_info
                for a, seg in frames
                if seg and seg.path == binary
            ):
                abs_syms[binary] = _symbolize_batch(addr2line_bin, binary, missing)

    results: list[dict[str, object]] = []
    for entry, frames in zip(ranked, frame_info):
        resolved: list[str] = []
        for addr, seg in frames:
            if not seg:
                continue
            if _is_noise_lib(seg.path):
                continue
            rel = seg.file_offset_for(addr)
            sym = rel_syms.get(seg.path, {}).get(rel) or abs_syms.get(seg.path, {}).get(addr)
            if sym:
                resolved.append(f"{sym} [{Path(seg.path).name}]")
            else:
                resolved.append(f"{Path(seg.path).name}+{hex(rel)}")
            if len(resolved) >= 6:
                break
        results.append(
            {
                "inuse_objs": entry.inuse_objs,
                "inuse_bytes": entry.inuse_bytes,
                "alloc_objs": entry.alloc_objs,
                "alloc_bytes": entry.alloc_bytes,
                "stack": resolved or [hex(a) for a in entry.addrs[:4]],
            }
        )
    return results


def _default_user() -> str:
    return os.environ.get("USER") or os.environ.get("USERNAME") or "user"


def _ts_tag() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _tool_path(name: str) -> str | None:
    cand = Path.home() / ".local" / "bin" / name
    if cand.is_file():
        return str(cand)
    return shutil.which(name)


def _strip_double_dash(cmd: list[str]) -> list[str]:
    if cmd and cmd[0] == "--":
        return cmd[1:]
    return cmd


def build_sanitize_compile_cmd(
    src: Path,
    out_bin: Path,
    *,
    tsan: bool = False,
    std: str = "c++20",
    compiler: str = "g++",
) -> list[str]:
    san = "thread" if tsan else "address,undefined"
    return [
        compiler,
        "-O1",
        "-g",
        f"-std={std}",
        f"-fsanitize={san}",
        "-fno-omit-frame-pointer",
        str(src),
        "-o",
        str(out_bin),
    ]


def cmd_doctor() -> int:
    tools = [
        "chronon",
        "chronon-aid",
        "duckdb",
        "sirui-duckdb",
        "sccache",
        "memray",
        "viztracer",
        "addr2line",
        "lsof",
        "g++",
        "rg",
        "jq",
    ]
    print("=== TOOLS ===")
    for name in tools:
        p = _tool_path(name)
        print(f"  {'OK     ' if p else 'MISSING'} {name:<14} {p or '-'}")

    libs_wanted = ("libtcmalloc.so.4", "libasan.so.8", "libubsan.so.1", "libtsan.so.2", "libjemalloc.so.2")
    print("=== NATIVE LIBS ===")
    ld_out = ""
    if shutil.which("ldconfig"):
        ld_out = subprocess.run(["ldconfig", "-p"], capture_output=True, text=True).stdout
    for lib in libs_wanted:
        found = lib in ld_out
        print(f"  {'OK     ' if found else 'MISSING'} {lib}")

    duckdbrc = Path.home() / ".duckdbrc"
    print("=== DUCKDBRC ===")
    if duckdbrc.is_file():
        print("  " + " | ".join(ln.strip() for ln in duckdbrc.read_text(encoding="utf-8").splitlines() if ln.strip()))
    else:
        print("  MISSING")

    if shutil.which("quota"):
        print("=== EXT4 QUOTA ===")
        q_out = subprocess.run(["quota", "-s"], capture_output=True, text=True).stdout
        m = QUOTA_RE.search(q_out)
        if m:
            used_m, limit_m = int(m.group(1)), int(m.group(3))
            free_gib = (limit_m - used_m) / 1024.0
            zone = "GREEN" if free_gib >= 1.5 else ("YELLOW" if free_gib >= 1.0 else "RED")
            print(f"  used={used_m}M limit={limit_m}M free={free_gib:.2f}GiB zone={zone}")
        else:
            print("  " + q_out.strip().replace("\n", " / "))
    return 0


def cmd_mem(args: argparse.Namespace) -> int:
    target = _strip_double_dash(args.command)
    if not target:
        raise ValueError("请通过 `-- <命令...>` 指定要剖析的进程")
    memray_bin = _tool_path("memray")
    if not memray_bin:
        raise FileNotFoundError("未找到 memray")
    out_dir = args.out_dir or Path(f"/tmp/{_default_user()}-diag-mem-{_ts_tag()}")
    out_dir.mkdir(parents=True, exist_ok=True)
    bin_path = out_dir / "mem.bin"
    html_path = out_dir / "flamegraph.html"
    run_cmd = [memray_bin, "run"]
    if not args.no_native:
        run_cmd.append("--native")
    if args.follow_fork:
        run_cmd.append("--follow-fork")
    run_cmd.extend(["-o", str(bin_path), *target])
    rc = subprocess.run(run_cmd).returncode
    if bin_path.is_file():
        print("=== MEMRAY STATS ===")
        subprocess.run([memray_bin, "stats", str(bin_path)])
        subprocess.run([memray_bin, "flamegraph", "-f", "-o", str(html_path), str(bin_path)])
        print(f"ARTIFACT_BIN={bin_path}")
        print(f"ARTIFACT_HTML={html_path}")
        print(f"CLEANUP=rm -rf {out_dir}")
    return rc


def cmd_trace(args: argparse.Namespace) -> int:
    target = _strip_double_dash(args.command)
    if not target:
        raise ValueError("请通过 `-- <命令...>` 指定要追踪的程序")
    viz_bin = _tool_path("viztracer")
    if not viz_bin:
        raise FileNotFoundError("未找到 viztracer")
    out_path = args.out or Path(f"/tmp/{_default_user()}-diag-trace-{_ts_tag()}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [viz_bin, "--min_duration", args.min_duration]
    if args.max_stack_depth > 0:
        cmd.extend(["--max_stack_depth", str(args.max_stack_depth)])
    cmd.extend(["-o", str(out_path), "--", *target])
    rc = subprocess.run(cmd).returncode
    if out_path.is_file():
        data = json.loads(out_path.read_text(encoding="utf-8"))
        events = data.get("traceEvents", [])
        pids = sorted({e.get("pid") for e in events if "pid" in e})
        size_kb = out_path.stat().st_size / 1024.0
        print(f"TRACE_OK path={out_path} size_kb={size_kb:.1f} events={len(events)} pids={pids}")
        print(f"CLEANUP=rm -f {out_path}")
    return rc


def cmd_tcmalloc(args: argparse.Namespace) -> int:
    target = _strip_double_dash(args.command)
    if not target:
        raise ValueError("请通过 `-- <cpp_bin> [args...]` 指定要剖析的纯 C++ 程序")
    lib = "/usr/lib/x86_64-linux-gnu/libtcmalloc.so.4"
    if not Path(lib).is_file():
        raise FileNotFoundError(f"未找到 {lib}")
    out_dir = args.out_dir or Path(f"/tmp/{_default_user()}-diag-tcmalloc-{_ts_tag()}")
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = out_dir / "heap"
    env = os.environ.copy()
    prev = env.get("LD_PRELOAD", "")
    env["LD_PRELOAD"] = f"{lib}:{prev}" if prev else lib
    env["HEAPPROFILE"] = str(prefix)
    rc = subprocess.run(target, env=env).returncode
    heaps = sorted(out_dir.glob("heap*.heap"), key=lambda p: p.stat().st_size, reverse=True)
    if not heaps:
        print("WARN: 未生成 .heap 文件", file=sys.stderr)
        return rc or 1
    chosen = heaps[0]
    entries, mappings = parse_tcmalloc_heap(chosen.read_text(encoding="utf-8", errors="replace"))
    rows = symbolize_heap_entries(entries, mappings, top=args.top)
    print(f"=== TCMALLOC TOP ALLOCATIONS ({chosen.name}, {len(entries)} sites) ===")
    for i, row in enumerate(rows, 1):
        alloc_mb = int(row["alloc_bytes"]) / (1024 * 1024)
        inuse_mb = int(row["inuse_bytes"]) / (1024 * 1024)
        stack = " <- ".join(str(x) for x in row["stack"])
        print(f"  {i:>2}. alloc={alloc_mb:8.2f}MiB ({row['alloc_objs']} objs) | inuse={inuse_mb:8.2f}MiB | {stack}")
    print(f"CLEANUP=rm -rf {out_dir}")
    return rc


def cmd_sanitize(args: argparse.Namespace) -> int:
    src = args.source.resolve(strict=True)
    run_args = _strip_double_dash(args.run_args)
    out_dir = Path(f"/tmp/{_default_user()}-diag-san-{_ts_tag()}")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_bin = out_dir / "a.out"
    try:
        comp = build_sanitize_compile_cmd(src, out_bin, tsan=args.tsan, std=args.std)
        comp_rc = subprocess.run(comp).returncode
        if comp_rc != 0:
            return comp_rc
        env = os.environ.copy()
        if not args.tsan:
            env.setdefault("ASAN_OPTIONS", "detect_leaks=0")
        return subprocess.run([str(out_bin), *run_args], env=env).returncode
    finally:
        if not args.keep_bin and out_dir.exists():
            shutil.rmtree(out_dir, ignore_errors=True)


def cmd_hang(args: argparse.Namespace) -> int:
    pid = args.pid
    proc_dir = Path(f"/proc/{pid}")
    if not proc_dir.is_dir():
        print(f"进程不存在或无权读取：{proc_dir}", file=sys.stderr)
        return 1
    states: Counter[str] = Counter()
    wchans: Counter[str] = Counter()
    task_dir = proc_dir / "task"
    if task_dir.is_dir():
        for tid in task_dir.iterdir():
            if not tid.is_dir():
                continue
            try:
                status = (tid / "status").read_text(encoding="utf-8", errors="replace")
                for line in status.splitlines():
                    if line.startswith("State:"):
                        states[line.split(":", 1)[1].strip()] += 1
                        break
            except OSError:
                pass
            try:
                wc = (tid / "wchan").read_text(encoding="utf-8", errors="replace").strip()
                if wc:
                    wchans[wc] += 1
            except OSError:
                pass
    print(f"=== HANG SNAPSHOT PID={pid} (zero-ptrace) ===")
    print(f"THREAD_STATES={dict(states)}")
    print(f"TOP_WCHAN={wchans.most_common(10)}")
    io_path = proc_dir / "io"
    if io_path.is_file():
        try:
            io_lines = io_path.read_text(encoding="utf-8", errors="replace").splitlines()
            print("PROC_IO=" + " ".join(ln.replace(": ", "=") for ln in io_lines[:6]))
        except OSError:
            pass
    lsof_bin = _tool_path("lsof")
    if lsof_bin:
        out = subprocess.run([lsof_bin, "-nP", "-p", str(pid)], capture_output=True, text=True, errors="replace").stdout
        interesting = [
            ln for ln in out.splitlines()
            if any(k in ln for k in ("TCP", "unix", "hdd-store", "s3fs", ":9030", ":9000"))
        ]
        print(f"=== LSOF SUMMARY ({len(interesting)} interesting lines) ===")
        for ln in interesting[:20]:
            print("  " + ln)
    print(f"NEXT_IF_GUARDED=chronon-aid inspect --pid {pid}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="核对工具、预装库、duckdbrc 与 ext4 配额水位")

    p_mem = sub.add_parser("mem", help="用 Memray 从启动起捕获 Python+.so 峰值内存与火焰图")
    p_mem.add_argument("--out-dir", type=Path, default=None)
    p_mem.add_argument("--no-native", action="store_true")
    p_mem.add_argument("--follow-fork", action="store_true")
    p_mem.add_argument("command", nargs=argparse.REMAINDER)

    p_tr = sub.add_parser("trace", help="用 VizTracer 粗粒度录制多进程 Perfetto 时间轴")
    p_tr.add_argument("--min-duration", default="1ms")
    p_tr.add_argument("--max-stack-depth", type=int, default=0)
    p_tr.add_argument("--out", type=Path, default=None)
    p_tr.add_argument("command", nargs=argparse.REMAINDER)

    p_tc = sub.add_parser("tcmalloc", help="用预装 libtcmalloc 剖析纯 C++ 二进制并 addr2line 反混淆")
    p_tc.add_argument("--out-dir", type=Path, default=None)
    p_tc.add_argument("--top", type=int, default=15)
    p_tc.add_argument("command", nargs=argparse.REMAINDER)

    p_sn = sub.add_parser("sanitize", help="用预装 ASan+UBSan（或 TSan）检查单文件 C++")
    p_sn.add_argument("--tsan", action="store_true")
    p_sn.add_argument("--std", default="c++20")
    p_sn.add_argument("--keep-bin", action="store_true")
    p_sn.add_argument("source", type=Path)
    p_sn.add_argument("run_args", nargs=argparse.REMAINDER)

    p_hg = sub.add_parser("hang", help="免 ptrace 急救：读取线程状态/wchan/io 与 lsof 句柄")
    p_hg.add_argument("pid", type=int)

    sub.add_parser("sccache-stats", help="查看 sccache 缓存命中统计")
    sub.add_parser("sccache-stop", help="停止 sccache 后台服务")

    args = parser.parse_args(argv)
    if args.cmd == "doctor":
        return cmd_doctor()
    if args.cmd == "mem":
        return cmd_mem(args)
    if args.cmd == "trace":
        return cmd_trace(args)
    if args.cmd == "tcmalloc":
        return cmd_tcmalloc(args)
    if args.cmd == "sanitize":
        return cmd_sanitize(args)
    if args.cmd == "hang":
        return cmd_hang(args)
    sccache = _tool_path("sccache")
    if not sccache:
        raise FileNotFoundError("未找到 sccache")
    flag = "--show-stats" if args.cmd == "sccache-stats" else "--stop-server"
    return subprocess.run([sccache, flag]).returncode


if __name__ == "__main__":
    raise SystemExit(main())
