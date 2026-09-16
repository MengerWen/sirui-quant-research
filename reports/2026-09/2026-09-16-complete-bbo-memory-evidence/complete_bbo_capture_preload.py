"""最多保存 512 MiB 的完整数值批次；不改变诊断计算。"""
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path

import numpy as np
import algobench.formal_raw_bank_worker_startup
from algobench.formal_bbo_matching import BboResponseCollector

_original = BboResponseCollector._consume_grouped
_seen = _written = 0

def capture(self, prepared):
    global _seen, _written
    root_text = os.environ.get("SIRUI_BBO_CAPTURE_ROOT")
    if root_text and self.own and len(prepared["positions"]) >= 16384:
        number = _seen
        _seen += 1
        if number in (0, 16):
            root = Path(root_text).resolve()
            if root.parent != Path('/home/wenjie/.cache/sirui-f40/audit-memory-20260916'):
                raise ValueError("完整批次必须写入诊断专用目录")
            arrays = {"prepared__" + name: value for name, value in prepared.items()}
            for name in ("ts", "seq", "bid", "ask", "bid_changed", "delta", "strength"):
                arrays["input__" + name] = getattr(self.inputs, name)
            arrays["order_ids"] = self.orders.index.to_numpy(dtype=np.int64)
            arrays["order_submit_ts"] = self.orders.submit_ts.to_numpy(dtype="datetime64[ns]").view(np.int64)
            if any(not isinstance(value, np.ndarray) or value.dtype.kind not in "biuf" for value in arrays.values()):
                raise TypeError("完整批次只接受数值数组")
            if _written + sum(value.nbytes for value in arrays.values()) + 1024**2 <= 512 * 1024**2:
                root.mkdir(mode=0o700, parents=False, exist_ok=True)
                path = root / f"batch-{number}.npz"
                with path.open("xb") as stream:
                    np.savez(stream, **arrays)
                _written += path.stat().st_size
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                metadata = dict(schema="bbo-complete-prepared-batch-v1", file=path.name,
                    bytes=path.stat().st_size, sha256=digest, parameters=asdict(self.params),
                    event_count=int(self.event_count), seq_monotonic=bool(self.seq_monotonic),
                    captured_batch=number, arrays={name: dict(shape=value.shape, dtype=str(value.dtype)) for name,value in arrays.items()},
                    scope="完整单股诊断输入；全市场业务验收独立进行")
                path.with_suffix(".json").write_text(json.dumps(metadata, indent=2)+"\n")
    return _original(self, prepared)

if os.environ.get("SIRUI_BBO_CAPTURE_ROOT"):
    BboResponseCollector._consume_grouped = capture
