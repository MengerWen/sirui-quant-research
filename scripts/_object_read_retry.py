"""不依赖计算代码的有界对象清单读取。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time

from cleanup_wangly_s3 import StorageError
from algobench.durable_control import durable_json


def object_page(objects, prefix, *, token=None, control=None, attempt=None):
    """沿用已实测的 100 条分页、120 秒超时及三次瞬时重试。"""
    request_id = str(time.time_ns())
    started = time.monotonic()
    events = []
    for number in range(1, 4):
        prior_timeout = getattr(objects, "timeout", None)
        try:
            try:
                objects.timeout = 120
                value = objects.page(prefix, token=token, limit=100)
            finally:
                if prior_timeout is None:
                    del objects.timeout
                else:
                    objects.timeout = prior_timeout
        except StorageError as error:
            transient = (error.status in (408, 429, 500, 502, 503, 504) or error.status == 0
                and error.code in ("TimeoutError", "URLError", "ConnectionError", "ConnectionResetError",
                                   "ConnectionAbortedError", "RemoteDisconnected", "IncompleteRead"))
            retry = transient and number < 3
            delay = (1 if number == 1 else 4) if retry else 0
            events.append(dict(number=number, status=error.status, code=error.code,
                               retry=retry, delay_seconds=delay))
            receipt = dict(request_id=request_id, attempt=attempt, operation="ListObjectsV2",
                prefix=prefix, page_size=100, request_timeout_seconds=120,
                token_sha256=hashlib.sha256((token or "").encode()).hexdigest(), events=events,
                raw_elapsed_seconds=time.monotonic()-started, outcome="retrying" if retry else "failed")
            if control is not None:
                durable_json(Path(control)/"storage_reads"/(request_id+".json"), receipt)
            print(json.dumps(dict(event="object_read_retry" if retry else "object_read_failed", **receipt)), flush=True)
            if not retry:
                raise
            time.sleep(delay)
        else:
            if events and control is not None:
                receipt.update(outcome="recovered", raw_elapsed_seconds=time.monotonic()-started)
                durable_json(Path(control)/"storage_reads"/(request_id+".json"), receipt)
            return value
