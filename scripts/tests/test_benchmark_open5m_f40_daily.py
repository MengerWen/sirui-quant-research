import json

import numpy as np
import pytest

from benchmark_open5m_f40_daily import verify_day_output, load_reference, compare_reference, persistent_output_bytes, STAGES
from calibrate_open5m_f40_stages import file_sha256
from algobench.formal_calibration_quantiles import WeightedSupportRun


def published_day(tmp_path):
    directory = tmp_path / "f40_stages/cost/date=2025-04-02"
    directory.mkdir(parents=True)
    support = WeightedSupportRun(np.array([0.5]), np.array([1.]), 1)
    np.savez(directory / "supports.npz", lambda40_values=support.values, lambda40_weights=support.weights)
    (directory / "stock_audit.jsonl").write_text('{"code":"000001"}\n')
    receipt = dict(support_sha256=file_sha256(directory / "supports.npz"),
                   audit_sha256=file_sha256(directory / "stock_audit.jsonl"),
                   eligible={"lambda40": 1}, completed_stocks=1)
    (directory / "receipt.json").write_text(json.dumps(receipt))
    return directory, support, receipt


def test_persistent_support_must_equal_returned_calculation(tmp_path):
    _, support, receipt = published_day(tmp_path)
    assert verify_day_output(tmp_path, "cost", "2025-04-02", {"lambda40": support}, receipt)[0]["code"] == "000001"
    other = WeightedSupportRun(np.array([0.6]), np.array([1.]), 1)
    with pytest.raises(ValueError, match="support values differ"):
        verify_day_output(tmp_path, "cost", "2025-04-02", {"lambda40": other}, receipt)


def test_persistent_support_corruption_is_rejected(tmp_path):
    directory, support, receipt = published_day(tmp_path)
    (directory / "supports.npz").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="hash differs"):
        verify_day_output(tmp_path, "cost", "2025-04-02", {"lambda40": support}, receipt)


def test_native_receipt_readback_does_not_depend_on_mount_negative_cache(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace
    import calibrate_open5m_f40_stages as calibration
    directory, support, receipt = published_day(tmp_path)
    original = Path.read_text

    def mounted(path, *args, **kwargs):
        if path == directory / "receipt.json":
            raise FileNotFoundError("挂载端仍保留发布前的负缓存")
        return original(path, *args, **kwargs)

    calls = []
    def read(path, *, optional=False):
        calls.append((path, optional))
        return receipt
    monkeypatch.setattr(Path, "read_text", mounted)
    monkeypatch.setattr(calibration.ObjectPublication, "for_path",
                        lambda path: SimpleNamespace(read_json=read))
    assert verify_day_output(tmp_path, "cost", "2025-04-02", {"lambda40": support}, receipt)
    assert calls == [(directory / "receipt.json", False)]


def test_reference_parameters_are_bound_to_complete_dependency_identity(tmp_path):
    import hashlib
    from calibrate_open5m_f40_stages import _canonical
    record = dict(dates=["2025-04-02"], stages=[{"stage": stage} for stage in STAGES])
    record["content_sha256"] = hashlib.sha256(_canonical(record)).hexdigest()
    path = tmp_path / "f40_stages.json"
    path.write_text(json.dumps(record))
    assert load_reference(tmp_path, ["2025-04-02"]) == record
    with pytest.raises(ValueError, match="outside the reference"):
        load_reference(tmp_path, ["2024-10-30"])
    record["stages"][0]["stage"] = "cost"
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="identity differs"):
        load_reference(tmp_path, ["2025-04-02"])


def test_reference_comparison_rejects_different_support_bits(tmp_path):
    _, support, receipt = published_day(tmp_path)
    receipt.update(parameters={}, facts_sha256="x", identity_sha256="y", counts={})
    (tmp_path / "f40_stages/cost/date=2025-04-02/receipt.json").write_text(json.dumps(receipt))
    assert compare_reference(tmp_path, "cost", "2025-04-02", {"lambda40": support}, receipt, tmp_path)["passed"]
    other = WeightedSupportRun(np.array([np.nextafter(.5, 1.)]), np.array([1.]), 1)
    with pytest.raises(ValueError, match="support arrays differ"):
        compare_reference(tmp_path, "cost", "2025-04-02", {"lambda40": other}, receipt, tmp_path)


@pytest.mark.parametrize("fault", [None, "prefix", "token"])
def test_output_budget_uses_complete_bounded_object_pages(tmp_path, monkeypatch, fault):
    from types import SimpleNamespace
    import benchmark_open5m_f40_daily as benchmark
    calls = []
    def page(prefix, token, limit):
        calls.append(token)
        assert limit == 1000
        row = {"key": "other/item" if fault == "prefix" else prefix + str(token), "bytes": 11}
        return dict(rows=[row], complete=token is not None and fault != "token", next_token="next")
    reader = SimpleNamespace(key=lambda path: "owned/run/identity.json", objects=SimpleNamespace(page=page))
    publication = SimpleNamespace(native_control_reads=True, _native_reader=lambda: reader)
    monkeypatch.setattr(benchmark.ObjectPublication, "for_path", lambda path: publication)
    if fault:
        with pytest.raises(ValueError, match="escaped|advance"):
            persistent_output_bytes(tmp_path)
    else:
        assert persistent_output_bytes(tmp_path) == 22
        assert calls == [None, "next"]


def test_publication_budget_tracks_verified_bytes_replacements_and_ownership(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    from types import SimpleNamespace
    import benchmark_open5m_f40_daily as benchmark
    sizes, rejected = {}, set()
    def readback(path):
        if path in rejected:
            raise ValueError('readback failed')
        return 'digest'
    reader = SimpleNamespace(key=str, objects=SimpleNamespace(head=lambda key: {'bytes': sizes[key]}))
    backend = SimpleNamespace(native_control_reads=True, readback_sha256=readback,
        _native_reader=lambda: reader)
    monkeypatch.setattr(benchmark.ObjectPublication, 'for_path', lambda path: backend)
    root = tmp_path / 'run'
    with benchmark.publication_budget(root, 50) as total:
        paths = [root / f'{i}.json' for i in range(4)]
        sizes.update({str(path): 8 for path in paths})
        def verify(path):
            publication = benchmark.ObjectPublication.for_path(path)
            assert publication.readback_sha256(path) == 'digest'
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(verify, paths))
        assert total() == 32
        sizes[str(paths[0])] = 2
        verify(paths[0])
        assert total() == 26
        outside = tmp_path / 'original.json'
        sizes[str(outside)] = 100
        verify(outside)
        assert total() == 26
        rejected.add(paths[1])
        sizes[str(paths[1])] = 100
        with pytest.raises(ValueError, match='readback failed'):
            verify(paths[1])
        assert total() == 26
        sizes[str(paths[2])] = 40
        with pytest.raises(ValueError, match='output budget exceeded'):
            verify(paths[2])
        assert total() == 58
