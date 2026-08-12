#!/usr/bin/env python3
"""历史解析后端对比实验：pandas 分块 vs pyarrow 流式 vs pyarrow 一次性。

该脚本只用于复现 2026-07-15 已完成的测量，不是生产数据入口。未经用户重新批准精确
日期、cancel 表和运行窗口，不得再次执行；新的流式补测统一使用带显式审批门禁的
``benchmark_doris_streaming.py``。

用法（在服务器 sirui 环境中）:
  python3 bench_parse_backends.py                      # 依次跑三个后端，各用一个冷日期
  python3 bench_parse_backends.py pandas 2024-01-23    # 单独跑某个后端

依赖: pandas、pyarrow；服务器缺失时运行统一环境安装器
`bash scripts/install-server-environment.sh`，禁止脚本内临时安装。

红线合规: 只读 Doris、单日精确 `date =` 查询、原始行只驻留内存、不落盘任何原始数据，
输出仅为统计指标。cancel 表为三表中最小者，总负载约等于 3 次整日查询。
"""

import io
import re
import resource
import subprocess
import sys
import threading
import time

COLS = ("seq", "channel_no", "code", "qty", "data_time", "received_time", "order_id")

# 每个后端一个此前实验未抽取过的冷日期，避免服务端缓存让后跑的后端虚快
DEFAULT_RUNS = [
    ("pandas", "2024-01-23"),
    ("arrow-stream", "2024-01-24"),
    ("arrow-oneshot", "2024-01-25"),
]

BLOCK_SIZE = 32 << 20  # pyarrow 流式解析块大小（可调）
CHUNK_ROWS = 4_000_000  # pandas 分块行数
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def build_sql(date: str) -> str:
    if not DATE_RE.fullmatch(date):
        raise ValueError(f"date must be YYYY-MM-DD, got {date!r}")
    cols = ", ".join(COLS)
    return (
        f"SELECT {cols}\n"
        "FROM cancel\n"
        f"WHERE date = '{date}'\n"
        "ORDER BY code, channel_no, seq;"
    )


class CountingRaw(io.RawIOBase):
    """包住 mysql stdout，统计字节数并记录首字节时刻。"""

    def __init__(self, raw):
        self.raw = raw
        self.nbytes = 0
        self.t_first = None

    def readable(self):
        return True

    def readinto(self, buf):
        n = self.raw.readinto(buf)
        if n:
            if self.t_first is None:
                self.t_first = time.perf_counter()
            self.nbytes += n
        return n


def open_stream(date: str):
    cmd = [
        "mysql", "--login-path=l2", "--database=l2",
        "--batch", "--raw", "--quick", "-N",
        "--default-character-set=utf8mb4",
    ]
    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, bufsize=0,
    )
    proc.stdin.write(build_sql(date).encode())
    proc.stdin.close()
    err_chunks = []
    # 独立线程排空 stderr，防止缓冲写满导致 mysql 静默卡死
    drainer = threading.Thread(target=lambda: err_chunks.append(proc.stderr.read()), daemon=True)
    drainer.start()
    counting = CountingRaw(proc.stdout)
    buffered = io.BufferedReader(counting, 1 << 20)
    return proc, drainer, err_chunks, counting, buffered


def finish_stream(proc, drainer, err_chunks):
    rc = proc.wait()
    drainer.join(timeout=10)
    if rc != 0:
        detail = (err_chunks[0].decode("utf-8", "replace").strip() if err_chunks else "")
        raise RuntimeError(f"mysql exited with {rc}: {detail}")


def run_pandas(date: str):
    import pandas as pd

    proc, drainer, err, counting, buffered = open_stream(date)
    t0 = time.perf_counter()
    rows = 0
    frames = []
    reader = pd.read_csv(
        buffered, sep="\t", names=list(COLS),
        dtype={"seq": "int64", "channel_no": "int32", "code": "int32",
               "qty": "int64", "order_id": "int64"},
        parse_dates=["data_time", "received_time"],
        chunksize=CHUNK_ROWS,
    )
    for chunk in reader:
        rows += len(chunk)
        frames.append(chunk)
        print(f"  ... {rows:>12,} 行  {time.perf_counter() - t0:6.1f}s", flush=True)
    t1 = time.perf_counter()
    finish_stream(proc, drainer, err)
    return dict(rows=rows, parse_s=t1 - t0, nbytes=counting.nbytes,
                first_s=(counting.t_first or t0) - t0, convert_s=0.0,
                schema="pandas: " + ", ".join(f"{c}={frames[0][c].dtype}" for c in COLS))


def _arrow_options():
    import pyarrow as pa
    from pyarrow import csv as pacsv

    return (
        pacsv.ReadOptions(column_names=list(COLS), block_size=BLOCK_SIZE),
        pacsv.ParseOptions(delimiter="\t"),
        pacsv.ConvertOptions(
            column_types={"seq": pa.int64(), "channel_no": pa.int32(),
                          "code": pa.int32(), "qty": pa.int64(),
                          "order_id": pa.int64()},
            null_values=["NULL", "\\N", ""],
            strings_can_be_null=True,
        ),
    )


def run_arrow_stream(date: str):
    import pyarrow as pa
    from pyarrow import csv as pacsv

    read_opts, parse_opts, conv_opts = _arrow_options()
    proc, drainer, err, counting, buffered = open_stream(date)
    t0 = time.perf_counter()
    reader = pacsv.open_csv(buffered, read_options=read_opts,
                            parse_options=parse_opts, convert_options=conv_opts)
    batches = []
    rows = 0
    for batch in reader:
        rows += batch.num_rows
        batches.append(batch)
        if len(batches) % 16 == 0:
            print(f"  ... {rows:>12,} 行  {time.perf_counter() - t0:6.1f}s", flush=True)
    t1 = time.perf_counter()
    table = pa.Table.from_batches(batches)
    df = table.to_pandas()  # 下游是 pandas，转换成本也要计入
    t2 = time.perf_counter()
    finish_stream(proc, drainer, err)
    assert len(df) == rows
    return dict(rows=rows, parse_s=t1 - t0, nbytes=counting.nbytes,
                first_s=(counting.t_first or t0) - t0, convert_s=t2 - t1,
                schema="arrow: " + str(table.schema).replace("\n", ", "))


def run_arrow_oneshot(date: str):
    from pyarrow import csv as pacsv

    read_opts, parse_opts, conv_opts = _arrow_options()
    proc, drainer, err, counting, buffered = open_stream(date)
    t0 = time.perf_counter()
    table = pacsv.read_csv(buffered, read_options=read_opts,
                           parse_options=parse_opts, convert_options=conv_opts)
    t1 = time.perf_counter()
    df = table.to_pandas()
    t2 = time.perf_counter()
    finish_stream(proc, drainer, err)
    return dict(rows=len(df), parse_s=t1 - t0, nbytes=counting.nbytes,
                first_s=(counting.t_first or t0) - t0, convert_s=t2 - t1,
                schema="arrow: " + str(table.schema).replace("\n", ", "))


BACKENDS = {
    "pandas": run_pandas,
    "arrow-stream": run_arrow_stream,
    "arrow-oneshot": run_arrow_oneshot,
}


def run_one(backend: str, date: str):
    print(f"== 后端 {backend} | 日期 {date} ==", flush=True)
    result = BACKENDS[backend](date)
    gib = result["nbytes"] / (1 << 30)
    mbps = result["nbytes"] / max(result["parse_s"], 1e-9) / (1 << 20)
    mrps = result["rows"] / max(result["parse_s"], 1e-9) / 1e6
    rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"  行数        : {result['rows']:,}")
    print(f"  字节数      : {gib:.3f} GiB")
    print(f"  首字节延迟  : {result['first_s']:.2f} s")
    print(f"  解析墙钟    : {result['parse_s']:.1f} s  ({mbps:.0f} MB/s, {mrps:.2f} M行/s)")
    if result["convert_s"]:
        print(f"  to_pandas   : {result['convert_s']:.1f} s")
    print(f"  峰值 RSS    : {rss_mb:,.0f} MB")
    print(f"  类型        : {result['schema']}")
    print(flush=True)


def main(argv):
    if len(argv) == 3:
        backend, date = argv[1], argv[2]
        if backend not in BACKENDS:
            sys.exit(f"backend must be one of {sorted(BACKENDS)}")
        run_one(backend, date)
        return
    if len(argv) != 1:
        sys.exit(__doc__)
    try:
        import pyarrow  # noqa: F401
    except ImportError:
        sys.exit("缺少 pyarrow：请在服务器运行 bash scripts/install-server-environment.sh")
    # 每个后端在独立子进程中运行，RSS 互不污染；顺序执行，不并发占用数据库
    for backend, date in DEFAULT_RUNS:
        subprocess.run([sys.executable, __file__, backend, date], check=True)


if __name__ == "__main__":
    main(sys.argv)
