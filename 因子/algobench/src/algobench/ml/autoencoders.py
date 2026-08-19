"""Frozen X-only autoencoder contracts and lazy CPU/PyTorch implementation."""

from __future__ import annotations

from dataclasses import dataclass
import importlib.util
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from .contracts import ContractError
from .bootstrap import derive_seed


AE_DIMENSIONS = (5, 10, 20, 40)
AE_SEEDS = (20260804, 20260817, 20260831)
AE_MATMUL_PRECISION_ENV = "ALGOBENCH_ML_AE_MATMUL_PRECISION"


@dataclass(frozen=True)
class AEContract:
    input_dimension: int = 127
    hidden_dimension: int = 64
    latent_dimensions: tuple[int, ...] = AE_DIMENSIONS
    activation: str = "SiLU"
    optimizer: str = "AdamW"
    learning_rate: float = 0.001
    weight_decay: float = 0.0001
    betas: tuple[float, float] = (0.9, 0.999)
    epsilon: float = 1e-8
    batch_size: int = 1048576
    max_epochs: int = 100
    patience: int = 10
    relative_min_delta: float = 1e-5
    gradient_clip_l2: float = 5.0
    dtype: str = "float32"
    device: str = "injected_from_runtime_compute"
    workers: int = 0
    drop_last: bool = False


def require_torch() -> None:
    if importlib.util.find_spec("torch") is None:
        raise ContractError("Autoencoder batch dependency preflight failed: torch is unavailable")


def ae_architecture(latent_dimension: int) -> dict[str, Any]:
    if latent_dimension not in AE_DIMENSIONS:
        raise ContractError(f"AE latent dimension must be one of {AE_DIMENSIONS}")
    return {
        "layers": [127, 64, latent_dimension, 64, 127],
        "hidden_activation": "SiLU", "latent_activation": "linear", "output_activation": "linear",
        "bias": True, "dropout": 0.0, "batchnorm": False,
    }


def _configure_torch_backend(device: str, *, seed: int) -> Any:
    import os
    import torch

    if device != "cpu" and device != "cuda:0":
        raise ContractError("AE device must be cpu or cuda:0")
    if device.startswith("cuda") and not torch.cuda.is_available():
        raise ContractError("configured AE CUDA device is unavailable")
    torch.use_deterministic_algorithms(True)
    torch.backends.cudnn.benchmark = False
    torch.backends.cudnn.deterministic = True
    torch.backends.mkldnn.enabled = True
    matmul_precision = os.environ.get(AE_MATMUL_PRECISION_ENV, "highest")
    if matmul_precision not in {"highest", "high"}:
        raise ContractError("AE float32 matmul precision must be highest or high")
    torch.set_float32_matmul_precision(matmul_precision)
    torch.manual_seed(seed)
    if device.startswith("cuda"):
        torch.cuda.manual_seed_all(seed)
    return torch.device(device)


def _dataloader_shuffle_indices(length: int, generator: Any) -> Any:
    """Reproduce DataLoader(RandomSampler) order without per-row Python collation."""

    import torch

    # _BaseDataLoaderIter consumes one random int for its worker base seed even
    # with num_workers=0, then RandomSampler draws the epoch permutation.
    torch.empty((), dtype=torch.int64).random_(generator=generator)
    return torch.randperm(length, generator=generator)


def _restore_x_only_autoencoder(
    latent_dimension: int,
    seed: int,
    device: str,
    training: bool,
    state_dict: Mapping[str, Any],
) -> Any:
    """Rebuild a lazily defined AE from its exact serialized parameter state."""

    model = build_autoencoder(latent_dimension, seed=seed, device=device)
    model.load_state_dict(state_dict)
    model.train(training)
    return model


def build_autoencoder(latent_dimension: int, *, seed: int, device: str = "cpu"):
    require_torch()
    import torch
    from torch import nn

    if seed not in AE_SEEDS:
        raise ContractError(f"AE seed must be one of {AE_SEEDS}")
    ae_architecture(latent_dimension)
    target_device = _configure_torch_backend(device, seed=seed)

    class XOnlyAutoencoder(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.encoder = nn.Sequential(nn.Linear(127, 64), nn.SiLU(), nn.Linear(64, latent_dimension))
            self.decoder = nn.Sequential(nn.Linear(latent_dimension, 64), nn.SiLU(), nn.Linear(64, 127))
            for module in self.modules():
                if isinstance(module, nn.Linear):
                    nn.init.xavier_uniform_(module.weight, gain=1.0)
                    nn.init.zeros_(module.bias)

        def forward(self, values):
            return self.decoder(self.encoder(values))

        def __reduce_ex__(self, protocol: int):
            # The class remains local so importing the broad ML adapter stack
            # does not eagerly import PyTorch in every non-AE worker.  Standard
            # pickle/joblib cannot otherwise resolve a local class when outer
            # refit models are persisted.  Store an exact CPU copy of the small
            # trained state and reconstruct on the frozen execution device.
            del protocol
            parameter = next(self.parameters())
            state = {
                name: value.detach().cpu().clone()
                for name, value in self.state_dict().items()
            }
            return (
                _restore_x_only_autoencoder,
                (
                    latent_dimension,
                    seed,
                    str(parameter.device),
                    bool(self.training),
                    state,
                ),
            )

    return XOnlyAutoencoder().to(device=target_device, dtype=torch.float32)


def monitor_date_split(ordered_dates: Sequence[object]) -> tuple[tuple[object, ...], tuple[object, ...]]:
    dates = tuple(ordered_dates)
    if len(dates) <= 20 or dates != tuple(sorted(dates)) or len(set(dates)) != len(dates):
        raise ContractError("AE train dates must be unique, ordered, and leave history before last-20 monitor")
    return dates[:-20], dates[-20:]


def earliest_best_epoch(monitor_losses: Sequence[float], *, relative_min_delta: float = 1e-5, patience: int = 10) -> int:
    losses = np.asarray(monitor_losses, dtype=np.float64)
    if losses.ndim != 1 or not losses.size or not np.isfinite(losses).all():
        raise ContractError("monitor losses must be a finite sequence")
    best = float("inf")
    best_epoch = 0
    stale = 0
    for epoch, loss in enumerate(losses, start=1):
        improvement = best - float(loss)
        required = relative_min_delta * max(1.0, abs(best)) if np.isfinite(best) else 0.0
        if improvement > required:
            best = float(loss)
            best_epoch = epoch
            stale = 0
        else:
            stale += 1
        if stale >= patience:
            break
    return best_epoch


def weighted_reconstruction_loss(raw_x: np.ndarray, reconstructed_x: np.ndarray, sample_weight: np.ndarray) -> float:
    raw = np.asarray(raw_x, dtype=np.float64)
    reconstructed = np.asarray(reconstructed_x, dtype=np.float64)
    weight = np.asarray(sample_weight, dtype=np.float64)
    if raw.shape != reconstructed.shape or raw.ndim != 2 or weight.shape != (raw.shape[0],) or not np.isfinite(raw).all() or not np.isfinite(reconstructed).all() or not np.isfinite(weight).all() or weight.sum() <= 0:
        raise ContractError("AE reconstruction arrays and weights must be finite and aligned")
    row_loss = np.mean((raw - reconstructed) ** 2, axis=1)
    return float(np.dot(weight, row_loss) / weight.sum())


def select_downstream_dimension(inner_daily_rankic: Mapping[int, Sequence[float]]) -> int:
    if set(inner_daily_rankic) - set(AE_DIMENSIONS) or not inner_daily_rankic:
        raise ContractError("AE downstream selector received an unfrozen K")
    means = {dimension: float(np.mean(values)) for dimension, values in inner_daily_rankic.items()}
    if not all(np.isfinite(value) for value in means.values()):
        raise ContractError("AE downstream RankIC is nonfinite")
    maximum = max(means.values())
    return min(dimension for dimension, value in means.items() if maximum - value <= 1e-12)


def ensemble_stock_predictions(predictions: Mapping[int, np.ndarray]) -> np.ndarray:
    if tuple(sorted(predictions)) != AE_SEEDS:
        raise ContractError("AE ensemble requires all three frozen seeds")
    arrays = [np.asarray(predictions[seed], dtype=np.float64) for seed in AE_SEEDS]
    if len({array.shape for array in arrays}) != 1 or not all(np.isfinite(array).all() for array in arrays):
        raise ContractError("AE seed predictions must be finite and aligned")
    return np.mean(arrays, axis=0)


def ae_artifact(*, role: str, latent: np.ndarray, reconstruction: np.ndarray, jacobian: np.ndarray, alignment: Mapping[str, Any]) -> dict[str, Any]:
    if role not in {"structural_diagnosis", "predictive_x_only"}:
        raise ContractError("AE artifact role must separate structural and predictive outputs")
    return {"role": role, "latent": latent, "reconstruction": reconstruction, "jacobian": jacobian, "alignment": dict(alignment)}


def fit_autoencoder(
    x: np.ndarray,
    row_dates: Sequence[object],
    sample_weight: np.ndarray,
    *,
    latent_dimension: int,
    seed: int,
    device: str = "cpu",
    batch_size: int = AEContract.batch_size,
) -> tuple[Any, dict[str, Any]]:
    """Select an epoch on the train-tail monitor, then refit all train rows from scratch."""
    return _fit_autoencoder_impl(
        x, row_dates, sample_weight, latent_dimension=latent_dimension, seed=seed,
        monitor_early_stopping=True, device=device, batch_size=batch_size,
        canonical_full_batch_order=True,
    )


def fit_autoencoder_with_cuda_training_features(
    x: np.ndarray,
    row_dates: Sequence[object],
    sample_weight: np.ndarray,
    *,
    latent_dimension: int,
    seed: int,
    device: str = "cuda:0",
    batch_size: int = AEContract.batch_size,
) -> tuple[Any, dict[str, Any], Any]:
    """Return the task-local full-fit CUDA tensor for immediate encoding reuse."""
    if device != "cuda:0":
        raise ContractError("CUDA training-feature reuse requires cuda:0")
    result = _fit_autoencoder_impl(
        x, row_dates, sample_weight, latent_dimension=latent_dimension, seed=seed,
        monitor_early_stopping=True, device=device, batch_size=batch_size,
        canonical_full_batch_order=True, return_cuda_training_features=True,
    )
    if len(result) != 3:
        raise ContractError("AE CUDA training-feature reuse result is incomplete")
    return result


def _cuda_epoch_batches(
    tensors: tuple[Any, Any], batch_size: int, generator: Any, *,
    canonical_full_batch_order: bool,
) -> Iterable[tuple[Any, Any]]:
    """Avoid a value-neutral full-row permutation and its two large copies."""

    if canonical_full_batch_order and len(tensors[0]) <= batch_size:
        return ((tensors[0], tensors[1]),)
    order = _dataloader_shuffle_indices(len(tensors[0]), generator).to(
        tensors[0].device,
    )
    shuffled_x = tensors[0].index_select(0, order)
    shuffled_weight = tensors[1].index_select(0, order)
    return zip(
        shuffled_x.split(batch_size),
        shuffled_weight.split(batch_size),
    )


def _fit_autoencoder_impl(
    x: np.ndarray,
    row_dates: Sequence[object],
    sample_weight: np.ndarray,
    *,
    latent_dimension: int,
    seed: int,
    monitor_early_stopping: bool,
    device: str = "cpu",
    batch_size: int = AEContract.batch_size,
    canonical_full_batch_order: bool = True,
    return_cuda_training_features: bool = False,
) -> tuple[Any, dict[str, Any]] | tuple[Any, dict[str, Any], Any]:
    """Implementation seam retaining the full-monitor reference for equivalence tests."""
    require_torch()
    import torch
    from torch.utils.data import DataLoader, TensorDataset
    target_device = _configure_torch_backend(device, seed=seed)
    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size <= 0:
        raise ContractError("AE batch size must be a positive integer")

    features = np.asarray(x, dtype=np.float32)
    weights = np.asarray(sample_weight, dtype=np.float32)
    dates = np.asarray(tuple(row_dates), dtype=object)
    if features.ndim != 2 or features.shape[1] != 127 or weights.shape != (features.shape[0],) or dates.shape != weights.shape or not np.isfinite(features).all() or not np.isfinite(weights).all() or weights.sum() <= 0:
        raise ContractError("AE fit arrays must be finite, aligned, and exactly 127-dimensional")
    ordered_dates = tuple(sorted(set(dates.tolist())))
    fit_dates, monitor_dates = monitor_date_split(ordered_dates)
    fit_mask = np.isin(dates, fit_dates)
    monitor_mask = np.isin(dates, monitor_dates)

    def train_epochs(model, mask: np.ndarray, epochs: int, *, phase: str) -> list[float]:
        optimizer = torch.optim.AdamW(
            model.parameters(), lr=0.001, weight_decay=0.0001,
            betas=(0.9, 0.999), eps=1e-8, amsgrad=False,
            fused=target_device.type == "cuda",
        )
        dataset = TensorDataset(torch.from_numpy(features[mask]), torch.from_numpy(weights[mask]))
        cuda_dataset = (
            (dataset.tensors[0].to(target_device), dataset.tensors[1].to(target_device))
            if target_device.type == "cuda" else None
        )
        monitor_x = torch.from_numpy(features[monitor_mask]).to(target_device)
        monitor_dates_array = dates[monitor_mask]
        losses: list[float] = []
        best = float("inf")
        stale = 0
        for epoch in range(1, epochs + 1):
            identity = derive_seed("ae_dataloader", fold=phase, candidate=f"K{latent_dimension}", replicate=epoch, master_seed=seed)
            generator = torch.Generator(device="cpu")
            generator.manual_seed(identity.seed64)
            model.train()
            if cuda_dataset is None:
                batches = DataLoader(
                    dataset, batch_size=batch_size, shuffle=True, generator=generator,
                    num_workers=0, drop_last=False,
                )
            else:
                batches = _cuda_epoch_batches(
                    cuda_dataset, batch_size, generator,
                    canonical_full_batch_order=canonical_full_batch_order,
                )
            for batch_x, batch_weight in batches:
                if cuda_dataset is None:
                    batch_x = batch_x.to(target_device)
                    batch_weight = batch_weight.to(target_device)
                optimizer.zero_grad(set_to_none=True)
                reconstruction = model(batch_x)
                row_loss = torch.mean((reconstruction - batch_x) ** 2, dim=1)
                loss = torch.sum(batch_weight * row_loss) / torch.sum(batch_weight)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=5.0)
                optimizer.step()
            if monitor_mask.any():
                model.eval()
                with torch.no_grad():
                    row_loss = torch.mean((model(monitor_x) - monitor_x) ** 2, dim=1).cpu().numpy()
                monitor_loss = float(np.mean([
                    row_loss[monitor_dates_array == day].mean() for day in monitor_dates
                ]))
                losses.append(monitor_loss)
                improvement = best - monitor_loss
                required = (
                    AEContract.relative_min_delta * max(1.0, abs(best))
                    if np.isfinite(best) else 0.0
                )
                if improvement > required:
                    best = monitor_loss
                    stale = 0
                else:
                    stale += 1
                if monitor_early_stopping and stale >= AEContract.patience:
                    break
        return losses

    screening = build_autoencoder(latent_dimension, seed=seed, device=device)
    monitor_losses = train_epochs(screening, fit_mask, AEContract.max_epochs, phase="monitor")
    best_epoch = earliest_best_epoch(monitor_losses, relative_min_delta=AEContract.relative_min_delta, patience=AEContract.patience)
    full = build_autoencoder(latent_dimension, seed=seed, device=device)
    # During fixed-epoch refit, monitor rows are part of training; disable monitoring by reusing all rows
    # and a temporary empty monitor path through an explicit local loop.
    optimizer = torch.optim.AdamW(
        full.parameters(), lr=0.001, weight_decay=0.0001,
        betas=(0.9, 0.999), eps=1e-8, amsgrad=False,
        fused=target_device.type == "cuda",
    )
    dataset = TensorDataset(torch.from_numpy(features), torch.from_numpy(weights))
    cuda_dataset = (
        (dataset.tensors[0].to(target_device), dataset.tensors[1].to(target_device))
        if target_device.type == "cuda" else None
    )
    for epoch in range(1, best_epoch + 1):
        identity = derive_seed("ae_dataloader", fold="full_refit", candidate=f"K{latent_dimension}", replicate=epoch, master_seed=seed)
        generator = torch.Generator(device="cpu"); generator.manual_seed(identity.seed64)
        full.train()
        if cuda_dataset is None:
            batches = DataLoader(
                dataset, batch_size=batch_size, shuffle=True, generator=generator,
                num_workers=0, drop_last=False,
            )
        else:
            batches = _cuda_epoch_batches(
                cuda_dataset, batch_size, generator,
                canonical_full_batch_order=canonical_full_batch_order,
            )
        for batch_x, batch_weight in batches:
            if cuda_dataset is None:
                batch_x = batch_x.to(target_device)
                batch_weight = batch_weight.to(target_device)
            optimizer.zero_grad(set_to_none=True)
            reconstruction = full(batch_x)
            row_loss = torch.mean((reconstruction - batch_x) ** 2, dim=1)
            loss = torch.sum(batch_weight * row_loss) / torch.sum(batch_weight)
            loss.backward(); torch.nn.utils.clip_grad_norm_(full.parameters(), 5.0); optimizer.step()
    record = {"selected_epoch": best_epoch, "monitor_dates": tuple(monitor_dates), "monitor_losses": monitor_losses, "full_refit_from_scratch": True, "device": device, "batch_size": batch_size, "canonical_full_batch_order": canonical_full_batch_order, "deterministic_algorithms": torch.are_deterministic_algorithms_enabled(), "float32_matmul_precision": torch.get_float32_matmul_precision()}
    if return_cuda_training_features:
        if cuda_dataset is None:
            raise ContractError("AE CUDA training features are unavailable")
        return full, record, cuda_dataset[0]
    return full, record


def conditional_ae_architecture(latent_dimension: int) -> dict[str, Any]:
    if latent_dimension not in {1, 2, 3, 5, 8, 10}:
        raise ContractError("Conditional AE latent dimension is outside the frozen table")
    return {
        "beta_encoder": [127, 64, latent_dimension], "factor_encoder": [127, 64, latent_dimension],
        "activation": "SiLU", "bias": True, "dropout": 0.0, "batchnorm": False,
        "role": "historical_structure_reconstruction", "prediction_eligible": False,
        "batch_dates": 8, "max_epochs": 200, "patience": 20,
    }


def conditional_ae_artifact(*, beta: np.ndarray, factors: np.ndarray, reconstruction: np.ndarray) -> dict[str, Any]:
    return {
        "representation": "conditional_autoencoder", "role": "historical_structure_reconstruction",
        "prediction_eligible": False, "beta": beta, "factors": factors, "reconstruction": reconstruction,
    }


@dataclass(frozen=True)
class ConditionalAEData:
    features: Any
    returns: Any
    codes: Any
    date_rows: tuple[Any, ...]
    unique_dates: np.ndarray
    device: str


def prepare_conditional_ae_data(
    x: np.ndarray, raw_return: np.ndarray, date_codes: np.ndarray, *,
    device: str,
) -> ConditionalAEData:
    """Validate and transfer the immutable reconstruction panel exactly once."""

    require_torch()
    import torch

    features = np.asarray(x, dtype=np.float32)
    returns = np.asarray(raw_return, dtype=np.float32)
    codes = np.asarray(date_codes, dtype=np.int64)
    unique = np.unique(codes)
    if (
        features.ndim != 2 or features.shape[1] != 127
        or returns.shape != (features.shape[0],) or codes.shape != returns.shape
        or not np.isfinite(features).all() or not np.isfinite(returns).all()
        or not np.array_equal(unique, np.arange(unique.size))
        or device not in {"cpu", "cuda:0"}
        or (device == "cuda:0" and not torch.cuda.is_available())
    ):
        raise ContractError("Conditional AE arrays/date codes/device are invalid")
    target = torch.device(device)
    code_tensor = torch.from_numpy(codes).to(target)
    date_rows = tuple(
        torch.from_numpy(np.flatnonzero(codes == day)).to(target)
        for day in unique
    )
    return ConditionalAEData(
        torch.from_numpy(features).to(target),
        torch.from_numpy(returns).to(target),
        code_tensor, date_rows, unique, device,
    )


def fit_conditional_autoencoder(
    x: np.ndarray,
    raw_return: np.ndarray,
    date_codes: np.ndarray,
    *,
    latent_dimension: int,
    seed: int,
    max_epochs: int = 200,
    device: str = "cpu",
    prepared: ConditionalAEData | None = None,
) -> dict[str, Any]:
    """Fit a historical-reconstruction-only beta network and daily latent factors."""
    require_torch()
    import torch
    from torch import nn

    conditional_ae_architecture(latent_dimension)
    if seed not in AE_SEEDS or max_epochs < 1 or max_epochs > 200:
        raise ContractError("Conditional AE seed/epoch contract differs")
    data = (
        prepare_conditional_ae_data(
            x, raw_return, date_codes, device=device,
        )
        if prepared is None else prepared
    )
    if data.device != device:
        raise ContractError("Conditional AE prepared backend differs")
    unique = data.unique_dates
    target_device = torch.device(device)
    torch.manual_seed(seed)
    if target_device.type == "cuda":
        torch.cuda.manual_seed_all(seed)
        torch.use_deterministic_algorithms(True)
    beta_encoder = nn.Sequential(
        nn.Linear(127, 64), nn.SiLU(), nn.Linear(64, latent_dimension),
    ).to(target_device).float()
    factor_embedding = nn.Embedding(
        unique.size, latent_dimension,
    ).to(target_device).float()
    nn.init.xavier_uniform_(factor_embedding.weight)
    optimizer = torch.optim.AdamW(
        [*beta_encoder.parameters(), *factor_embedding.parameters()],
        lr=0.001, weight_decay=0.0001, betas=(0.9, 0.999), eps=1e-8,
    )
    x_tensor = data.features
    y_tensor = data.returns
    code_tensor = data.codes
    history: list[float] = []
    best, stale = float("inf"), 0
    for epoch in range(1, max_epochs + 1):
        identity = derive_seed("cae_date_batches", fold="historical", candidate=f"K{latent_dimension}", replicate=epoch, master_seed=seed)
        order = np.random.Generator(np.random.PCG64DXSM(identity.seed64)).permutation(unique)
        beta_encoder.train()
        losses: list[float] = []
        for start in range(0, unique.size, 8):
            selected = order[start:start + 8]
            rows = torch.cat(tuple(data.date_rows[int(day)] for day in selected))
            optimizer.zero_grad(set_to_none=True)
            batch_codes = code_tensor.index_select(0, rows)
            beta = beta_encoder(x_tensor.index_select(0, rows))
            factors = factor_embedding(batch_codes)
            prediction = torch.sum(beta * factors, dim=1)
            squared = (
                prediction - y_tensor.index_select(0, rows)
            ).square()
            lengths = [int(data.date_rows[int(day)].numel()) for day in selected]
            offsets = np.cumsum([0, *lengths])
            loss = torch.stack([
                squared[int(offsets[index]):int(offsets[index + 1])].mean()
                for index in range(len(selected))
            ]).mean()
            loss.backward()
            torch.nn.utils.clip_grad_norm_([*beta_encoder.parameters(), *factor_embedding.parameters()], 5.0)
            optimizer.step()
            losses.append(float(loss.detach().cpu()))
        observed = float(np.mean(losses))
        history.append(observed)
        required = 1e-5 * max(1.0, abs(best)) if np.isfinite(best) else 0.0
        if best - observed > required:
            best, stale = observed, 0
        else:
            stale += 1
        if stale >= 20:
            break
    beta_encoder.eval()
    with torch.no_grad():
        beta = beta_encoder(x_tensor).detach().cpu().numpy().astype(np.float64)
        factors_by_date = (
            factor_embedding.weight.detach().cpu().numpy().astype(np.float64)
        )
    codes_cpu = data.codes.detach().cpu().numpy()
    reconstruction = np.sum(beta * factors_by_date[codes_cpu], axis=1)
    if not np.isfinite(reconstruction).all():
        raise ContractError("Conditional AE reconstruction is nonfinite")
    return {
        **conditional_ae_artifact(beta=beta, factors=factors_by_date, reconstruction=reconstruction),
        "objective_history": history, "epochs": len(history), "seed": seed,
        "device": device, "shared_panel_transfer": prepared is not None,
    }
