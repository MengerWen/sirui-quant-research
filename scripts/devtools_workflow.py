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
PYTHON_EXE_RE = re.compile(r"^python(?:3(?:\.\d+)?)?(?:\.exe)?$", re.IGNORECASE)
_PYTHON_STRIP_FLAGS = frozenset({"-B", "-I", "-u", "-s", "-S", "-E", "-O", "-OO"})


def split_python_launcher_prefix(target: list[str]) -> tuple[str | None, list[str]]:
    """Strip leading Python executable and interpreter-only flags for memray/viztracer wrappers."""
    if not target:
        return None, target
    base = re.split(r"[/\\]", target[0])[-1]
    if not PYTHON_EXE_RE.match(base):
        return None, target
    idx = 1
    while idx < len(target) and target[idx] in _PYTHON_STRIP_FLAGS:
        idx += 1
    rest = target[idx:]
    if not rest:
        return None, target
    return target[0], rest


def is_cmake_target(path: Path) -> Path | None:
    """Return the CMake source directory if path points to a CMake project dir or CMakeLists.txt."""
    if path.is_dir() and (path / "CMakeLists.txt").is_file():
        return path
    if path.is_file() and path.name == "CMakeLists.txt":
        return path.parent
    return None


def _load_linux_sysroot_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    if not sys.platform.startswith("linux"):
        return env
    env_sh = Path.home() / "src" / "sirui-cpp-sysroot" / "env.sh"
    if not env_sh.is_file():
        return env
    proc = subprocess.run(
        ["bash", "-c", 'source "$1" >/dev/null 2>&1 && env -0', "_", str(env_sh)],
        env=env,
        capture_output=True,
    )
    if proc.returncode != 0:
        return env
    loaded = dict(env)
    for item in proc.stdout.split(b"\0"):
        if not item or b"=" not in item:
            continue
        raw_k, raw_v = item.split(b"=", 1)
        loaded[raw_k.decode("utf-8", errors="surrogateescape")] = raw_v.decode(
            "utf-8", errors="surrogateescape"
        )
    return loaded


def build_cmake_sanitize_steps(
    src_dir: Path,
    build_dir: Path,
    *,
    tsan: bool = False,
    extra_cmake_args: list[str] | None = None,
    ctest_args: list[str] | None = None,
    cmake_bin: str = "cmake",
    ctest_bin: str = "ctest",
    sysroot_env: dict[str, str] | None = None,
) -> tuple[list[str], list[str], list[str]]:
    extra = list(extra_cmake_args or [])
    existing_keys = {
        arg.split("=", 1)[0][2:].split(":", 1)[0]
        for arg in extra
        if arg.startswith("-D") and "=" in arg
    }
    sysroot_defs: list[str] = []
    if sysroot_env:
        for key in ("DORIS_ARROW_SDK", "SIRUI_ARROW_ROOT"):
            val = sysroot_env.get(key)
            if val and key not in existing_keys:
                sysroot_defs.append(f"-D{key}={val}")
        rpath = sysroot_env.get("SIRUI_CPP_BUILD_RPATH")
        if rpath and "CMAKE_BUILD_RPATH" not in existing_keys:
            sysroot_defs.append(f"-DCMAKE_BUILD_RPATH={rpath}")
    preset = "tsan" if tsan else "asan"
    san_flags = (
        "-O1 -g -fno-omit-frame-pointer -fsanitize=thread"
        if tsan
        else "-O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined"
    )
    universal_flags: list[str] = []
    for key in (
        "CMAKE_CXX_FLAGS",
        "CMAKE_C_FLAGS",
        "CMAKE_EXE_LINKER_FLAGS",
        "CMAKE_SHARED_LINKER_FLAGS",
    ):
        if key not in existing_keys:
            universal_flags.append(f"-D{key}={san_flags}")
    configure_cmd = [
        cmake_bin,
        "-S",
        str(src_dir),
        "-B",
        str(build_dir),
        "-DCMAKE_BUILD_TYPE=RelWithDebInfo",
        f"-DSIRUI_BUILD_POLISH_SANITIZE={preset}",
        "-DBUILD_TESTING=ON",
        *universal_flags,
        *sysroot_defs,
        *extra,
    ]
    build_cmd = [cmake_bin, "--build", str(build_dir), "-j", "4"]
    ctest_cmd = [
        ctest_bin,
        "--test-dir",
        str(build_dir),
        "--output-on-failure",
        *list(ctest_args or []),
    ]
    return configure_cmd, build_cmd, ctest_cmd


_NON_BINARY_SUFFIXES = frozenset({".o", ".a", ".obj", ".lib", ".lo", ".la"})


def verify_sanitizer_linked(
    build_dir: Path,
    *,
    tsan: bool = False,
    readelf_bin: str = "readelf",
) -> tuple[bool, list[str]]:
    """校验 CMake 构建产物中至少有一个 ELF 二进制实际链接了 ASan/TSan 运行库。"""
    lib_needle = "libtsan" if tsan else "libasan"
    sym_needle = "__tsan_init" if tsan else "__asan_init"
    matched: list[str] = []
    for cand in build_dir.rglob("*"):
        if "CMakeFiles" in cand.parts or cand.is_symlink() or not cand.is_file():
            continue
        if cand.suffix.lower() in _NON_BINARY_SUFFIXES:
            continue
        try:
            with cand.open("rb") as fh:
                magic = fh.read(4)
        except OSError:
            continue
        if magic != b"\x7fELF":
            continue
        linked = False
        try:
            dyn = subprocess.run(
                [readelf_bin, "-d", str(cand)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if dyn.returncode == 0 and lib_needle in dyn.stdout:
                linked = True
            else:
                syms = subprocess.run(
                    [readelf_bin, "-s", str(cand)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                if syms.returncode == 0 and sym_needle in syms.stdout:
                    linked = True
        except OSError:
            return False, []
        if linked:
            matched.append(str(cand.relative_to(build_dir)))
    matched.sort()
    return len(matched) > 0, matched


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
    py_override, rest = split_python_launcher_prefix(target)
    env = os.environ.copy()
    if py_override:
        env["SIRUI_MEMRAY_PYTHON"] = py_override
    out_dir = args.out_dir or Path(f"/tmp/{_default_user()}-diag-mem-{_ts_tag()}")
    out_dir.mkdir(parents=True, exist_ok=True)
    bin_path = out_dir / "mem.bin"
    html_path = out_dir / "flamegraph.html"
    run_cmd = [memray_bin, "run"]
    if not args.no_native:
        run_cmd.append("--native")
    if args.follow_fork:
        run_cmd.append("--follow-fork")
    run_cmd.extend(["-o", str(bin_path), *rest])
    rc = subprocess.run(run_cmd, env=env).returncode
    if rc != 0:
        print(f"WARN: target exited with rc={rc}", file=sys.stderr)
    if bin_path.is_file():
        print("=== MEMRAY STATS ===")
        subprocess.run([memray_bin, "stats", str(bin_path)], env=env)
        subprocess.run([memray_bin, "flamegraph", "-f", "-o", str(html_path), str(bin_path)], env=env)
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
    py_override, rest = split_python_launcher_prefix(target)
    env = os.environ.copy()
    if py_override:
        env["SIRUI_VIZTRACER_PYTHON"] = py_override
    out_path = args.out or Path(f"/tmp/{_default_user()}-diag-trace-{_ts_tag()}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [viz_bin, "--min_duration", args.min_duration]
    if args.max_stack_depth > 0:
        cmd.extend(["--max_stack_depth", str(args.max_stack_depth)])
    cmd.extend(["-o", str(out_path), "--", *rest])
    rc = subprocess.run(cmd, env=env).returncode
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
    try:
        cmake_dir = is_cmake_target(src)
        if cmake_dir is not None:
            env = _load_linux_sysroot_env()
            cmake_bin = shutil.which("cmake", path=env.get("PATH")) or "cmake"
            ctest_bin = shutil.which("ctest", path=env.get("PATH")) or "ctest"
            configure_cmd, build_cmd, ctest_cmd = build_cmake_sanitize_steps(
                cmake_dir,
                out_dir / "build",
                tsan=args.tsan,
                extra_cmake_args=args.cmake_arg,
                ctest_args=run_args,
                cmake_bin=cmake_bin,
                ctest_bin=ctest_bin,
                sysroot_env=env,
            )
            if not args.tsan:
                env.setdefault("ASAN_OPTIONS", "detect_leaks=0")
            for step_cmd in (configure_cmd, build_cmd):
                step_rc = subprocess.run(step_cmd, env=env).returncode
                if step_rc != 0:
                    return step_rc
            if sys.platform.startswith("linux"):
                readelf_bin = shutil.which("readelf", path=env.get("PATH")) or "readelf"
                ok, verified_bins = verify_sanitizer_linked(
                    out_dir / "build", tsan=args.tsan, readelf_bin=readelf_bin
                )
                if not ok:
                    san_label = "TSan" if args.tsan else "ASan+UBSan"
                    print(
                        f"ERROR: 构建产物未检测到 {san_label} 链接符号，拒绝执行假绿 ctest",
                        file=sys.stderr,
                    )
                    return 2
                preview = ", ".join(verified_bins[:5])
                print(f"SANITIZE_VERIFIED_BINARIES={len(verified_bins)} ({preview})")
            return subprocess.run(ctest_cmd, env=env).returncode
        out_bin = out_dir / "a.out"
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

    p_sn = sub.add_parser("sanitize", help="用预装 ASan+UBSan（或 TSan）检查 CMake 工程目录或单文件 C++")
    p_sn.add_argument("--tsan", action="store_true")
    p_sn.add_argument("--std", default="c++20")
    p_sn.add_argument("--keep-bin", action="store_true")
    p_sn.add_argument("--cmake-arg", action="append", default=[], help="透传给 CMake 配置的额外参数（可重复）")
    p_sn.add_argument("source", type=Path)
    p_sn.add_argument("run_args", nargs="*")

    p_hg = sub.add_parser("hang", help="免 ptrace 急救：读取线程状态/wchan/io 与 lsof 句柄")
    p_hg.add_argument("pid", type=int)

    sub.add_parser("sccache-stats", help="查看 sccache 缓存命中统计")
    sub.add_parser("sccache-stop", help="停止 sccache 后台服务")

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    # sanitize 支持 `--cmake-arg -DFOO=BAR`（避免 argparse 将 -D 误判为选项）与显式 `--` 后透传 ctest/a.out。
    extra_run_args: list[str] = []
    extra_cmake_args: list[str] = []
    if raw_argv and raw_argv[0] == "sanitize":
        if "--" in raw_argv:
            sep = raw_argv.index("--")
            extra_run_args = raw_argv[sep + 1 :]
            raw_argv = raw_argv[:sep]
        cleaned_argv: list[str] = []
        idx = 0
        while idx < len(raw_argv):
            tok = raw_argv[idx]
            if tok == "--cmake-arg":
                if idx + 1 >= len(raw_argv):
                    parser.error("--cmake-arg 需要一个参数值")
                extra_cmake_args.append(raw_argv[idx + 1])
                idx += 2
                continue
            if tok.startswith("--cmake-arg="):
                extra_cmake_args.append(tok.split("=", 1)[1])
                idx += 1
                continue
            cleaned_argv.append(tok)
            idx += 1
        raw_argv = cleaned_argv
    args = parser.parse_args(raw_argv)
    if args.cmd == "sanitize":
        args.cmake_arg = [*args.cmake_arg, *extra_cmake_args]
        args.run_args = [*args.run_args, *extra_run_args]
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
