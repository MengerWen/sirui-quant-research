from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
import multiprocessing
import pickle
from pathlib import Path

import pytest

from algobench.formal_real_data_calibration import (
    StructuralCalibrationWorker,
    initialize_structural_calibration_worker,
)


@dataclass
class CountingConsumer:
    metadata: dict = field(default_factory=lambda: {str(i): i for i in range(2863)})
    calls: int = 0

    def __call__(self, item):
        self.calls += 1
        return item, self.metadata[str(item)], self.calls


def test_worker_requires_initialized_consumer(monkeypatch):
    import algobench.formal_real_data_calibration as module
    monkeypatch.setattr(module, "_STRUCTURAL_WORKER_CONSUMER", None)
    with pytest.raises(RuntimeError, match="not initialized"):
        StructuralCalibrationWorker()(0)


@pytest.mark.parametrize("method", ["spawn", "fork"])
def test_worker_reuses_initialized_state_for_multiple_stock_tasks(method):
    if method not in multiprocessing.get_all_start_methods():
        pytest.skip("process start method is unavailable")
    consumer = CountingConsumer()
    with ProcessPoolExecutor(
        max_workers=1,
        mp_context=multiprocessing.get_context(method),
        initializer=initialize_structural_calibration_worker,
        initargs=(consumer,),
    ) as pool:
        results = list(pool.map(StructuralCalibrationWorker(), [0, 1, 2]))
    assert results == [(0, 0, 1), (1, 1, 2), (2, 2, 3)]
    assert consumer.calls == 0


def test_each_task_transfers_compact_worker_descriptor():
    consumer = CountingConsumer()
    worker = StructuralCalibrationWorker()
    assert len(pickle.dumps(worker)) < 256
    assert len(pickle.dumps(consumer)) > 20_000
    assert isinstance(pickle.loads(pickle.dumps(worker)), StructuralCalibrationWorker)


def test_structural_consumer_binds_validated_scope_once_for_all_stock_lineages(monkeypatch):
    from algobench.formal_real_data_calibration import StructuralCalibrationConsumer
    from algobench.formal_calibration_scope import CORRECTED344_GROUPS
    import algobench.formal_runtime_corrected344 as runtime
    calls = []
    identity = {"content_sha256": "a" * 64, "feature_manifest_sha256": "b" * 64,
                "dependency_inventory_sha256": "c" * 64}
    monkeypatch.setattr(runtime, "scope_identity", lambda: calls.append(True) or dict(identity))
    consumer = StructuralCalibrationConsumer(cfg=None, window_spec=None, metadata_by_code={},
        active_groups=CORRECTED344_GROUPS)
    assert dict(consumer.scope_identity_items) == identity
    assert dict(pickle.loads(pickle.dumps(consumer)).scope_identity_items) == identity
    assert calls == [True]


def test_structural_worker_prepares_shared_kernels_during_input_and_waits_before_consuming(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    import run_open5m_kernel_calibration_szse_history as kernel
    import algobench.formal_real_data_calibration as module
    calls = []
    monkeypatch.setattr(kernel, "_initialize_calibration_worker", lambda **kwargs:
        calls.append(("start", kwargs["prepare_kernels"])))
    monkeypatch.setattr(kernel, "_wait_calibration_kernels", lambda:
        calls.append(("ready", None)) or {"wall_seconds": 1., "cpu_seconds": .5})
    monkeypatch.setattr(module.StructuralCalibrationConsumer, "_consume", lambda self, item:
        calls.append(("consume", item)) or item)
    consumer = module.StructuralCalibrationConsumer(cfg=None, window_spec=None, metadata_by_code={})
    module.initialize_structural_calibration_worker(consumer)
    assert calls == [("start", module.prepare_structural_calibration_kernels)]
    assert module.StructuralCalibrationWorker()(7) == 7
    assert calls[1:] == [("ready", None), ("consume", 7)]
