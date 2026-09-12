"""仅供指定单股诊断：保存最多 128 MiB 的真实 BBO 输入数组用于精确回放。"""
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path

import numpy as np
import algobench.formal_raw_bank_worker_startup
from algobench.formal_bbo_matching import BboResponseCollector

_original = BboResponseCollector._consume_grouped
_seen = 0
_written_bytes = 0
_limit = 128 * 1024**2


def _capture(self, prepared):
    global _seen, _written_bytes
    root_text = os.environ.get("SIRUI_BBO_CAPTURE_ROOT")
    if root_text and self.own and len(prepared["positions"]) >= 16384:
        number = _seen
        _seen += 1
        if number in (0, 16, 64, 128):
            root = Path(root_text).resolve()
            if root.parent != Path('/home/wenjie/.cache/sirui-f40/optimization-20260912'):
                raise ValueError("BBO diagnostic capture must use its owned cache directory")
            arrays = {"prepared__" + name: value for name, value in prepared.items()}
            for name in ("ts", "seq", "bid", "ask", "bid_changed", "delta", "strength"):
                arrays["input__" + name] = getattr(self.inputs, name)
            arrays["order_ids"] = self.orders.index.to_numpy(dtype=np.int64)
            arrays["order_submit_ts"] = self.orders.submit_ts.to_numpy(dtype="datetime64[ns]").view(np.int64)
            if any(not isinstance(value, np.ndarray) or value.dtype.kind not in "biuf" for value in arrays.values()):
                raise TypeError("BBO capture accepts numeric arrays only")
            estimated = sum(value.nbytes for value in arrays.values()) + 1024**2
            if _written_bytes + estimated <= _limit:
                root.mkdir(mode=0o700, parents=False, exist_ok=True)
                path = root / ("batch-" + str(number) + ".npz")
                with path.open("xb") as stream:
                    np.savez(stream, **arrays)
                size = path.stat().st_size
                _written_bytes += size
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                metadata = dict(schema="bbo-complete-prepared-batch-v1", file=path.name, bytes=size,
                    sha256=digest, parameters=asdict(self.params), event_count=int(self.event_count),
                    seq_monotonic=bool(self.seq_monotonic), captured_batch=number,
                    arrays={name:dict(shape=value.shape,dtype=str(value.dtype)) for name,value in arrays.items()},
                    scope="diagnostic input only; full business acceptance is independent")
                path.with_suffix(".json").write_text(json.dumps(metadata, indent=2)+"\n")
    return _original(self, prepared)


if os.environ.get("SIRUI_BBO_CAPTURE_ROOT"):
    BboResponseCollector._consume_grouped = _capture
