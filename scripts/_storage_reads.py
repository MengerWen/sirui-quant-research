"""复用容量检查的有界只读重试，写入和删除不使用此入口。"""
import json
import time

from cleanup_wangly_s3 import StorageError


def storage_read(operation, *args, on_retry=None, pause=None, **kwargs):
    for attempt in range(1, 4):
        try:
            return operation(*args, **kwargs)
        except StorageError as error:
            if error.status not in (0, 408, 429, 500, 502, 503, 504) or attempt == 3:
                raise
            if on_retry is not None:
                on_retry(attempt, error)
            else:
                print(json.dumps(dict(storage_read_retry=attempt,status=error.status,code=error.code)),flush=True)
            (pause or time.sleep)(attempt)
