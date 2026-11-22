from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from sirui_jsonl import append_jsonl_bytes


def test_concurrent_event_records_remain_complete_and_unique(tmp_path):
    path = tmp_path / "events.jsonl"
    def writer(worker):
        for item in range(40):
            raw = (json.dumps(dict(worker=worker, item=item, text="冻结记录")) + "\n").encode()
            append_jsonl_bytes(path, raw, error_message="incomplete event")
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(writer, range(8)))
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 320
    assert {(r["worker"], r["item"]) for r in records} == {(w, i) for w in range(8) for i in range(40)}


def test_partial_os_writes_publish_the_complete_record(tmp_path, monkeypatch):
    import sirui_jsonl
    monkeypatch.setattr(sirui_jsonl, '_native_writer', lambda: None)
    original = sirui_jsonl.os.write
    def partial(descriptor, raw):
        return original(descriptor, raw[:max(1, len(raw) // 2)])
    monkeypatch.setattr(sirui_jsonl.os, "write", partial)
    raw = (json.dumps({"text": "冻结", "value": 2**63 + 1}) + "\n").encode()
    path = tmp_path / "events.jsonl"
    append_jsonl_bytes(path, raw, error_message="incomplete event")
    assert path.read_bytes() == raw


def test_native_cli_shares_scheduler_lock_and_preserves_bytes(tmp_path):
    from sirui_jsonl import _exclusive_jsonl_lock
    name = 'append_jsonl.exe' if os.name == 'nt' else 'append_jsonl'
    cli = Path(__file__).resolve().parents[2] / '.local-output/native/bin' / name
    if not cli.exists():
        pytest.skip('build the native scheduler journal to run process interoperability checks')
    target = tmp_path / '恢复.jsonl'
    record = b'prefix\x00suffix\r\n' * 100000
    source = tmp_path / 'record.bin'
    source.write_bytes(record)
    with source.open('rb') as input_stream:
        with _exclusive_jsonl_lock(target):
            child = subprocess.Popen([str(cli), str(target)], stdin=input_stream,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            try:
                with pytest.raises(subprocess.TimeoutExpired):
                    child.wait(timeout=0.3)
                assert not target.exists()
            except BaseException:
                child.kill()
                child.wait()
                raise
        assert child.wait(timeout=12) == 0
    assert target.read_bytes() == record


def test_freeze_helper_imports_with_the_standard_library_only():
    root = Path(__file__).resolve().parents[2]
    code = f"""
import importlib.util, sys
spec = importlib.util.spec_from_file_location('freeze_helper', {str(root / 'scripts/_trading_window.py')!r})
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
assert not {{'pandas', 'numpy', 'snapshot', 'algobench'}}.intersection(sys.modules)
"""
    subprocess.run([sys.executable, "-I", "-S", "-B", "-c", code], check=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
