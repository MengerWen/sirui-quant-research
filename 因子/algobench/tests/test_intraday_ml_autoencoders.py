from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from algobench.ml.autoencoders import (
    AEContract,
    AE_SEEDS,
    _cuda_epoch_batches,
    _dataloader_shuffle_indices,
    ae_architecture,
    build_autoencoder,
    earliest_best_epoch,
    ensemble_stock_predictions,
    monitor_date_split,
    select_downstream_dimension,
    weighted_reconstruction_loss,
)
from algobench.ml.contracts import ContractError


def test_frozen_127_64_k_64_127_contract() -> None:
    contract = AEContract()
    assert contract.batch_size == 1048576 and contract.max_epochs == 100 and contract.patience == 10
    assert contract.device == "injected_from_runtime_compute"
    assert contract.dtype == "float32" and contract.workers == 0
    for dimension in (5, 10, 20, 40):
        spec = ae_architecture(dimension)
        assert spec["layers"] == [127, 64, dimension, 64, 127]
        assert spec["dropout"] == 0 and spec["batchnorm"] is False
    with pytest.raises(ContractError, match="one of"):
        ae_architecture(8)


def test_manual_cuda_batch_order_exactly_matches_frozen_dataloader_shuffle() -> None:
    torch = pytest.importorskip("torch")
    from torch.utils.data import DataLoader, TensorDataset

    left = torch.Generator(device="cpu"); left.manual_seed(20260804)
    right = torch.Generator(device="cpu"); right.manual_seed(20260804)
    loader = DataLoader(
        TensorDataset(torch.arange(101)), batch_size=17, shuffle=True,
        generator=left, num_workers=0, drop_last=False,
    )
    expected = torch.cat([batch[0] for batch in loader]).reshape(-1)
    observed = _dataloader_shuffle_indices(101, right)
    assert torch.equal(observed, expected)


def test_single_complete_cuda_batch_keeps_canonical_order_without_copy() -> None:
    torch = pytest.importorskip("torch")
    features = torch.arange(35).reshape(7, 5)
    weights = torch.arange(7)
    generator = torch.Generator(device="cpu"); generator.manual_seed(20260804)
    batches = tuple(_cuda_epoch_batches(
        (features, weights), 1048576, generator,
        canonical_full_batch_order=True,
    ))
    assert len(batches) == 1
    assert batches[0][0] is features
    assert batches[0][1] is weights


def test_autoencoder_joblib_round_trip_preserves_exact_state(tmp_path) -> None:
    joblib = pytest.importorskip("joblib")
    torch = pytest.importorskip("torch")
    model = build_autoencoder(5, seed=AE_SEEDS[0], device="cpu")
    model.eval()
    values = torch.arange(4 * 127, dtype=torch.float32).reshape(4, 127) / 127.0
    with torch.no_grad():
        expected = model(values).clone()

    path = tmp_path / "autoencoder.joblib"
    joblib.dump({"model": model}, path, compress=0)
    restored = joblib.load(path)["model"]

    assert restored.training is False
    assert type(restored).__module__ == "torch.nn.modules.container"
    assert hasattr(restored, "encoder") and hasattr(restored, "decoder")
    assert tuple(restored.state_dict()) == tuple(model.state_dict())
    for name, parameter in model.state_dict().items():
        assert torch.equal(restored.state_dict()[name], parameter)
    with torch.no_grad():
        assert torch.equal(restored(values), expected)


def test_monitor_is_only_last_20_current_train_dates() -> None:
    dates = [date(2025, 1, 2) + timedelta(days=i) for i in range(100)]
    fit, monitor = monitor_date_split(dates)
    assert fit == tuple(dates[:80]) and monitor == tuple(dates[80:])
    assert max(fit) < min(monitor)


def test_earliest_best_epoch_and_patience() -> None:
    losses = [1.0, 0.8, 0.7, 0.7, 0.700001, 0.700002, 0.700003, 0.700004, 0.700005, 0.700006, 0.700007, 0.700008, 0.700009, 0.1]
    assert earliest_best_epoch(losses, patience=10) == 3


def test_weighted_reconstruction_objective() -> None:
    raw = np.array([[0.0, 0.0], [2.0, 2.0]])
    reconstructed = np.zeros_like(raw)
    assert weighted_reconstruction_loss(raw, reconstructed, np.array([3.0, 1.0])) == pytest.approx(1.0)


def test_k_selected_only_by_downstream_rankic_and_seed_predictions_averaged() -> None:
    selected = select_downstream_dimension({5: [0.01, 0.02], 10: [0.03, 0.04], 20: [0.03, 0.04], 40: [0.0, 0.0]})
    assert selected == 10
    predictions = {seed: np.array([index, index + 1.0]) for index, seed in enumerate(AE_SEEDS)}
    np.testing.assert_allclose(ensemble_stock_predictions(predictions), [1.0, 2.0])
    with pytest.raises(ContractError, match="all three"):
        ensemble_stock_predictions({AE_SEEDS[0]: np.zeros(2)})
