"""共享 IO 入口的输出、失败与调用方并行合同。"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib
import os
import pickle
from pathlib import Path

import pandas as pd
import pytest

@pytest.fixture(params=["artifact_io", "prescreen_runtime"])
def io(request):
    return importlib.import_module("algobench." + request.param)


@pytest.mark.parametrize('content', [b'', bytes(range(256)) * 9000], ids=['empty', 'multi-block'])
def test_streaming_sha256_matches_file_content(tmp_path, content, io):
    path = tmp_path / 'source.bin'
    path.write_bytes(content)
    assert io.sha256(path) == hashlib.sha256(content).hexdigest()
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert set(pool.map(io.sha256, [path] * 8)) == {hashlib.sha256(content).hexdigest()}


def test_hash_read_error_propagates(tmp_path, io):
    with pytest.raises(FileNotFoundError):
        io.sha256(tmp_path / 'absent')


def test_label_json_retains_sorted_unicode_nan_and_no_final_newline(tmp_path, io):
    path = tmp_path / 'nested' / 'manifest.json'
    io.write_label_manifest_json({'z': float('nan'), 'a': '中文\n行'}, path)
    expected = '{\n  "a": "中文\\n行",\n  "z": NaN\n}'.replace('\n', os.linesep).encode('utf-8')
    assert path.read_bytes() == expected
    assert not path.with_name('manifest.json.tmp').exists()


def test_label_json_serialization_error_preserves_old_target(tmp_path, io):
    path = tmp_path / 'manifest.json'
    path.write_bytes(b'old')
    with pytest.raises(TypeError):
        io.write_label_manifest_json({'bad': object()}, path)
    assert path.read_bytes() == b'old'
    assert not path.with_name('manifest.json.tmp').exists()


def test_label_json_replace_error_preserves_target_and_staged_bytes(tmp_path, monkeypatch, io):
    path = tmp_path / 'manifest.json'
    path.write_bytes(b'old')
    def fail(*args):
        raise PermissionError('replace failed')
    monkeypatch.setattr(io.os, 'replace', fail)
    with pytest.raises(PermissionError, match='replace failed'):
        io.write_label_manifest_json({'a': 1}, path)
    assert path.read_bytes() == b'old'
    assert path.with_name('manifest.json.tmp').read_text(encoding='utf-8') == '{\n  "a": 1\n}'


def test_independent_targets_can_be_written_in_parallel(tmp_path, io):
    paths = [tmp_path / f'{i}.json' for i in range(8)]
    def write(path):
        io.write_label_manifest_json({'name': path.name}, path)
        return path.read_text(encoding='utf-8')
    with ThreadPoolExecutor(max_workers=4) as pool:
        values = list(pool.map(write, paths))
    assert all(f'"{path.name}"' in value for path, value in zip(paths, values))
    # 固定临时名不支持同一目标多写者；本测试不扩大这一旧合同。
    assert not list(tmp_path.glob('*.tmp'))


def test_plain_parquet_matches_existing_index_false_bytes(tmp_path, io):
    frame = pd.DataFrame({'code': ['000001', '000002'], 'value': [1., float('nan')]}, index=[4, 9])
    expected = tmp_path / 'expected.parquet'
    frame.to_parquet(expected, index=False)
    actual = tmp_path / 'nested' / 'actual.parquet'
    io.write_plain_parquet(frame, actual)
    assert actual.read_bytes() == expected.read_bytes()
    assert not actual.with_name('.actual.parquet.tmp').exists()


def test_parquet_write_failure_preserves_old_target(tmp_path, io):
    path = tmp_path / 'data.parquet'
    path.write_bytes(b'old')
    class FailingFrame:
        def to_parquet(self, temporary, *, index):
            assert index is False
            temporary.write_bytes(b'partial')
            raise OSError('disk failure')
    with pytest.raises(OSError, match='disk failure'):
        io.write_plain_parquet(FailingFrame(), path)
    assert path.read_bytes() == b'old'
    assert path.with_name('.data.parquet.tmp').read_bytes() == b'partial'


def test_publication_compatibility_preserves_shared_state_and_pickle():
    current = importlib.import_module("algobench.artifact_io")
    historical = importlib.import_module("algobench.prescreen_runtime")
    assert current is historical
    value = current.ObjectPublication(str(Path.cwd()), "company/bucket")
    assert pickle.loads(pickle.dumps(value)) == value
    assert pickle.loads(b'calgobench.prescreen_runtime\nObjectPublication\n.') is current.ObjectPublication
