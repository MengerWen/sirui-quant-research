"""导出 S4c 同进程回归使用的冻结 C++ 源码，不改动检出。"""

import pathlib
import subprocess


BASE = "a1775aa0947f2be23dea61edf311e5b397ee72e3"
OUTPUT = pathlib.Path(".local-build/scratch/baseline")
NATIVE = "因子/algobench/native"
OPENING = "因子/algobench/experiments/szse344_cpp"
SOURCES = (
    f"{NATIVE}/pair_engine.cpp",
    f"{NATIVE}/kernels/f40_assignment/f40_assignment_v1.hpp",
    f"{OPENING}/opening_f40.cpp",
    f"{OPENING}/opening_f40.hpp",
    f"{OPENING}/opening_f40_matching.cpp",
    f"{OPENING}/opening_f40_matching.hpp",
)


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def main() -> None:
    for source in SOURCES:
        oid = git("rev-parse", f"{BASE}:{source}").strip().decode("ascii")
        target = OUTPUT / source
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(git("cat-file", "blob", oid))
        actual = git("hash-object", "--no-filters", str(target)).strip().decode("ascii")
        if actual != oid:
            raise RuntimeError(f"冻结文件哈希差异 {source}: {actual} != {oid}")
        print(oid, source)


if __name__ == "__main__":
    main()
