"""隔离同一 pytest 进程中各入口的 Arrow 资源设置。"""

import pyarrow as pa
import pytest


@pytest.fixture(autouse=True)
def restore_arrow_limits():
    cpu, io = pa.cpu_count(), pa.io_thread_count()
    try:
        yield
    finally:
        pa.set_cpu_count(cpu)
        pa.set_io_thread_count(io)
