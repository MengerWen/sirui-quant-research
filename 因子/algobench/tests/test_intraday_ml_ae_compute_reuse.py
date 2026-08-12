from __future__ import annotations

from datetime import date, timedelta
import hashlib

import numpy as np


def _state_logical_hash(state: dict[str, object]) -> str:
    digest = hashlib.sha256()
    for name, tensor in state.items():
        values = tensor.detach().cpu().numpy()
        digest.update(name.encode("utf-8"))
        digest.update(values.dtype.str.encode("ascii"))
        digest.update(str(values.shape).encode("ascii"))
        digest.update(np.ascontiguousarray(values).view(np.uint8))
    return digest.hexdigest()


def test_ae_monitor_early_stop_is_bitwise_equivalent_to_full_monitor_reference() -> None:
    import torch
    from algobench.ml.autoencoders import AEContract, AE_SEEDS, _fit_autoencoder_impl

    torch.set_num_threads(1)
    try:
        torch.set_num_interop_threads(1)
    except RuntimeError:
        pass
    torch.use_deterministic_algorithms(True)
    dates = tuple(date(2025, 1, 2) + timedelta(days=index) for index in range(25))
    x = np.zeros((len(dates), 127), dtype=np.float64)
    weight = np.ones(len(dates), dtype=np.float64)
    reference, reference_record = _fit_autoencoder_impl(
        x, dates, weight, latent_dimension=5, seed=AE_SEEDS[0], monitor_early_stopping=False,
    )
    optimized, optimized_record = _fit_autoencoder_impl(
        x, dates, weight, latent_dimension=5, seed=AE_SEEDS[0], monitor_early_stopping=True,
    )
    assert optimized_record["selected_epoch"] == reference_record["selected_epoch"] == 1
    stop = optimized_record["selected_epoch"] + AEContract.patience
    assert len(optimized_record["monitor_losses"]) == stop
    assert np.array_equal(
        np.asarray(optimized_record["monitor_losses"]),
        np.asarray(reference_record["monitor_losses"][:stop]),
    )
    reference_state = reference.state_dict()
    optimized_state = optimized.state_dict()
    assert reference_state.keys() == optimized_state.keys()
    assert _state_logical_hash(optimized_state) == _state_logical_hash(reference_state)
    for name in reference_state:
        assert torch.equal(optimized_state[name], reference_state[name]), name
    with torch.no_grad():
        reference_output = reference(torch.from_numpy(x.astype(np.float32))).numpy()
        optimized_output = optimized(torch.from_numpy(x.astype(np.float32))).numpy()
    assert np.array_equal(optimized_output, reference_output)
