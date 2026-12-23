"""devtools_workflow.py 的 tcmalloc 堆快照解析与编译参数测试。"""

from __future__ import annotations

from pathlib import Path
import sys

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import devtools_workflow as dw  # noqa: E402

SAMPLE_HEAP = """heap profile:      1:     4096 [     2: 33558528] @ heapprofile
     1:     4096 [     1:     4096] @ 0x7f09ab2b10a8 0x63ddf42e1191 0x63ddf42e11f5
     0:        0 [     1: 33554432] @ 0x7f09ab2b10a8 0x63ddf42e1141 0x63ddf42e11f5

MAPPED_LIBRARIES:
63ddf42e0000-63ddf42e1000 r--p 00000000 00:00 126739006 /tmp/wenjie-toolkit-smoke/tcm_test
63ddf42e1000-63ddf42e2000 r-xp 00001000 00:00 126739006 /tmp/wenjie-toolkit-smoke/tcm_test
7f09ab2a0000-7f09ab2c0000 r-xp 00000000 00:00 12345 /usr/lib/x86_64-linux-gnu/libtcmalloc.so.4
"""


def test_parse_tcmalloc_heap_and_pie_offset() -> None:
    entries, mappings = dw.parse_tcmalloc_heap(SAMPLE_HEAP)
    assert len(entries) == 2
    assert entries[1].alloc_bytes == 33554432
    assert entries[1].inuse_bytes == 0
    assert len(mappings) == 3

    seg = dw.find_segment(0x63ddf42e1141, mappings)
    assert seg is not None
    assert seg.path == "/tmp/wenjie-toolkit-smoke/tcm_test"
    assert seg.file_offset_for(0x63ddf42e1141) == 0x1141

    tcm_seg = dw.find_segment(0x7f09ab2b10a8, mappings)
    assert tcm_seg is not None and dw._is_noise_lib(tcm_seg.path)


def test_build_sanitize_compile_cmd() -> None:
    asan_cmd = dw.build_sanitize_compile_cmd(Path("a.cpp"), Path("a.out"), tsan=False)
    assert "-fsanitize=address,undefined" in asan_cmd
    assert "-fno-omit-frame-pointer" in asan_cmd
    tsan_cmd = dw.build_sanitize_compile_cmd(Path("a.cpp"), Path("a.out"), tsan=True)
    assert "-fsanitize=thread" in tsan_cmd


def test_doctor_runs_cleanly(capsys) -> None:
    assert dw.cmd_doctor() == 0
    out = capsys.readouterr().out
    assert "=== TOOLS ===" in out
    assert "=== NATIVE LIBS ===" in out


def test_split_python_launcher_prefix() -> None:
    assert dw.split_python_launcher_prefix(
        ["/tmp/venv/bin/python", "-B", "script.py", "--a", "1"]
    ) == ("/tmp/venv/bin/python", ["script.py", "--a", "1"])
    assert dw.split_python_launcher_prefix(
        ["/usr/bin/python3.14", "-m", "pkg.mod", "arg"]
    ) == ("/usr/bin/python3.14", ["-m", "pkg.mod", "arg"])
    assert dw.split_python_launcher_prefix(
        [r"D:\DevEnv\Python\python.exe", "-B", "-u", "run.py"]
    ) == (r"D:\DevEnv\Python\python.exe", ["run.py"])
    assert dw.split_python_launcher_prefix(["script.py", "--x", "1"]) == (
        None,
        ["script.py", "--x", "1"],
    )
    assert dw.split_python_launcher_prefix(["python3"]) == (None, ["python3"])


def test_is_cmake_target_and_build_cmake_sanitize_steps(tmp_path: Path) -> None:
    cm_dir = tmp_path / "proj"
    cm_dir.mkdir()
    cm_file = cm_dir / "CMakeLists.txt"
    cm_file.write_text("cmake_minimum_required(VERSION 3.19)\n", encoding="utf-8")
    assert dw.is_cmake_target(cm_dir) == cm_dir
    assert dw.is_cmake_target(cm_file) == cm_dir
    plain = tmp_path / "a.cpp"
    plain.write_text("int main(){}\n", encoding="utf-8")
    assert dw.is_cmake_target(plain) is None

    cfg_a, bld_a, tst_a = dw.build_cmake_sanitize_steps(
        cm_dir,
        tmp_path / "build",
        tsan=False,
        extra_cmake_args=["-DDORIS_STREAM_BUILD_LIVE=OFF"],
        ctest_args=["-R", "contracts"],
        cmake_bin="/sys/cmake",
        ctest_bin="/sys/ctest",
        sysroot_env={
            "DORIS_ARROW_SDK": "/sdk/arrow",
            "SIRUI_ARROW_ROOT": "/sdk/arrow",
            "SIRUI_CPP_BUILD_RPATH": "/sdk/lib;/sdk/arrow/lib",
        },
    )
    assert "-DSIRUI_BUILD_POLISH_SANITIZE=asan" in cfg_a
    assert "-DCMAKE_CXX_FLAGS=-O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined" in cfg_a
    assert "-DCMAKE_C_FLAGS=-O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined" in cfg_a
    assert "-DCMAKE_EXE_LINKER_FLAGS=-O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined" in cfg_a
    assert "-DCMAKE_SHARED_LINKER_FLAGS=-O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined" in cfg_a
    assert "-DDORIS_STREAM_BUILD_LIVE=OFF" in cfg_a
    assert "-DDORIS_ARROW_SDK=/sdk/arrow" in cfg_a
    assert "-DCMAKE_BUILD_RPATH=/sdk/lib;/sdk/arrow/lib" in cfg_a
    assert bld_a == ["/sys/cmake", "--build", str(tmp_path / "build"), "-j", "4"]
    assert tst_a == ["/sys/ctest", "--test-dir", str(tmp_path / "build"), "--output-on-failure", "-R", "contracts"]

    cfg_t, _bld_t, _tst_t = dw.build_cmake_sanitize_steps(
        cm_dir,
        tmp_path / "build_t",
        tsan=True,
        extra_cmake_args=[
            "-DDORIS_ARROW_SDK=/custom",
            "-DCMAKE_CXX_FLAGS=-O2 -fsanitize=thread",
        ],
    )
    assert "-DSIRUI_BUILD_POLISH_SANITIZE=tsan" in cfg_t
    assert "-DDORIS_ARROW_SDK=/custom" in cfg_t
    assert "-DCMAKE_CXX_FLAGS=-O2 -fsanitize=thread" in cfg_t
    assert sum(1 for a in cfg_t if a.startswith("-DCMAKE_CXX_FLAGS=")) == 1
    assert "-DCMAKE_EXE_LINKER_FLAGS=-O1 -g -fno-omit-frame-pointer -fsanitize=thread" in cfg_t


def test_verify_sanitizer_linked(monkeypatch, tmp_path: Path) -> None:
    import types

    build = tmp_path / "build"
    build.mkdir()
    (build / "CMakeFiles").mkdir()
    (build / "CMakeFiles" / "ignored_bin").write_bytes(b"\x7fELFdummy")
    (build / "obj.o").write_bytes(b"\x7fELFdummy")
    (build / "libfoo.a").write_bytes(b"\x7fELFdummy")
    bin_path = build / "unit_test"
    bin_path.write_bytes(b"\x7fELFdummy")

    mode = {"case": "asan_dt_needed"}

    def _fake_run(cmd, **_kw):
        flag = cmd[1]
        if mode["case"] == "asan_dt_needed" and flag == "-d":
            return types.SimpleNamespace(returncode=0, stdout="NEEDED [libasan.so.8]")
        if mode["case"] == "tsan_static_sym" and flag == "-s":
            return types.SimpleNamespace(returncode=0, stdout="FUNC GLOBAL __tsan_init")
        return types.SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr(dw.subprocess, "run", _fake_run)
    ok, bins = dw.verify_sanitizer_linked(build, tsan=False)
    assert ok is True and bins == ["unit_test"]

    mode["case"] = "tsan_static_sym"
    ok_t, bins_t = dw.verify_sanitizer_linked(build, tsan=True)
    assert ok_t is True and bins_t == ["unit_test"]

    mode["case"] = "missing"
    ok_m, bins_m = dw.verify_sanitizer_linked(build, tsan=False)
    assert ok_m is False and bins_m == []


def test_sanitize_cli_splits_cmake_arg_after_source_and_double_dash(monkeypatch, tmp_path: Path) -> None:
    captured: dict[str, object] = {}

    def _fake_sanitize(args) -> int:
        captured["source"] = args.source
        captured["cmake_arg"] = args.cmake_arg
        captured["run_args"] = args.run_args
        return 0

    monkeypatch.setattr(dw, "cmd_sanitize", _fake_sanitize)
    rc = dw.main([
        "sanitize",
        str(tmp_path),
        "--cmake-arg",
        "-DDORIS_STREAM_BUILD_LIVE=OFF",
        "--",
        "-R",
        "contracts",
    ])
    assert rc == 0
    assert captured == {
        "source": tmp_path,
        "cmake_arg": ["-DDORIS_STREAM_BUILD_LIVE=OFF"],
        "run_args": ["-R", "contracts"],
    }
