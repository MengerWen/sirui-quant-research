"""Family-specific deterministic device execution for predictive autoencoders.

The shared scheduler owns dispatch.  This module owns exactly one scientific
execution unit: all ``ae_ridge`` and ``raw_plus_ae_ridge`` heads for one
``(context, H, K, seed)`` representation.  Keeping that boundary here lets the
integration layer schedule one exclusive GPU task without teaching the public
scheduler anything about autoencoder internals.
"""

from __future__ import annotations

from dataclasses import dataclass
import gc
import math
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from .autoencoders import AEContract, AE_DIMENSIONS, AE_SEEDS, fit_autoencoder
from .contracts import ContractError
from .execution_contracts import ResourceRequest, cohort_resource_policy
from .linear_models import fit_weighted_ridge


AE_PREDICTIVE_FAMILIES = ("ae_ridge", "raw_plus_ae_ridge")
DEFAULT_ENCODING_CHUNK_ROWS = 65_536


@dataclass(frozen=True)
class AEExecutionKey:
    """Exact identity of one shared autoencoder representation fit."""

    context_id: str
    half_life_H: int
    latent_dimension: int
    seed: int

    def __post_init__(self) -> None:
        if not self.context_id:
            raise ContractError("AE execution context must be nonempty")
        if (
            not isinstance(self.half_life_H, int)
            or isinstance(self.half_life_H, bool)
            or self.half_life_H <= 0
            or self.latent_dimension not in AE_DIMENSIONS
            or self.seed not in AE_SEEDS
        ):
            raise ContractError("AE execution key differs from the frozen H/K/seed contract")


@dataclass(frozen=True)
class AEHeadSpec:
    """One deterministic weighted-Ridge head over a shared AE representation."""

    candidate_id: str
    family: str
    normalized_lambda: float
    order: int

    def __post_init__(self) -> None:
        if (
            not self.candidate_id
            or self.family not in AE_PREDICTIVE_FAMILIES
            or not math.isfinite(self.normalized_lambda)
            or self.normalized_lambda <= 0
            or not isinstance(self.order, int)
            or isinstance(self.order, bool)
            or self.order < 0
        ):
            raise ContractError("AE Ridge head differs from the frozen candidate contract")


@dataclass(frozen=True)
class AEResourceMetadata:
    """Family-owned metadata consumed by the existing three-token scheduler."""

    device: str
    exclusive_lock: str | None
    request: ResourceRequest
    max_concurrency: int
    cpu_overlap_safe: bool
    process_isolation_required: bool
    dtype: str
    dataloader_workers: int


def ae_resource_metadata() -> AEResourceMetadata:
    """Return the backend frozen by the active measured resource calibration."""

    policy = cohort_resource_policy(AE_PREDICTIVE_FAMILIES)
    if policy.request.gpu_tokens not in {0, 1}:
        raise ContractError("AE calibrated GPU token request is invalid")
    device = "cuda:0" if policy.request.gpu_tokens == 1 else "cpu"
    return AEResourceMetadata(
        device=device,
        exclusive_lock="gpu0" if device == "cuda:0" else None,
        request=policy.request,
        max_concurrency=policy.max_concurrency,
        cpu_overlap_safe=device == "cuda:0",
        process_isolation_required=True,
        dtype=AEContract.dtype,
        dataloader_workers=AEContract.workers,
    )


class GPUOutOfMemoryTaskError(RuntimeError):
    """Non-recoverable result of an OOM within one complete AE execution unit."""

    task_failed = True
    partial_results_published = False

    def __init__(self, key: AEExecutionKey, phase: str) -> None:
        self.key = key
        self.phase = phase
        super().__init__(
            "CUDA OOM failed the complete AE task "
            f"({key.context_id}, H={key.half_life_H}, K={key.latent_dimension}, "
            f"seed={key.seed}) during {phase}"
        )


def _is_cuda_oom(error: BaseException) -> bool:
    try:
        import torch
    except ImportError:  # pragma: no cover - AE preflight reports the missing dependency.
        return False
    return isinstance(error, torch.cuda.OutOfMemoryError)


def _release_cuda_cache() -> None:
    gc.collect()
    try:
        import torch
    except ImportError:  # pragma: no cover - cache cleanup remains safe without torch.
        return
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


class AutoencoderTaskCache:
    """Scoped model-only cache keyed by exactly ``(context, H, K, seed)``.

    Row-sized latent arrays intentionally never enter this cache.  They live only
    long enough to fit every head in one task and are then released.
    """

    def __init__(self) -> None:
        self._entries: dict[AEExecutionKey, tuple[Any, Mapping[str, Any]]] = {}
        self.fit_count = 0
        self._closed = False

    @property
    def keys(self) -> tuple[AEExecutionKey, ...]:
        return tuple(self._entries)

    def resolve(
        self,
        key: AEExecutionKey,
        factory: Callable[[], tuple[Any, Mapping[str, Any]]],
    ) -> tuple[Any, Mapping[str, Any]]:
        if self._closed:
            raise ContractError("AE task cache is closed")
        cached = self._entries.get(key)
        if cached is not None:
            return cached
        model, record = factory()
        frozen_record = dict(record)
        self._entries[key] = (model, frozen_record)
        self.fit_count += 1
        return model, frozen_record

    def invalidate(self, key: AEExecutionKey) -> None:
        self._entries.pop(key, None)
        _release_cuda_cache()

    def clear(self) -> None:
        self._entries.clear()
        _release_cuda_cache()

    def close(self) -> None:
        if not self._closed:
            self.clear()
            self._closed = True

    def __enter__(self) -> AutoencoderTaskCache:
        if self._closed:
            raise ContractError("AE task cache is closed")
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()


@dataclass
class SharedAERepresentation:
    """One trained encoder with ordered, chunked host/device transfer."""

    key: AEExecutionKey
    model: Any
    device: str
    encoding_chunk_rows: int = DEFAULT_ENCODING_CHUNK_ROWS
    encode_calls: int = 0

    def __post_init__(self) -> None:
        if self.device not in {"cpu", "cuda:0"}:
            raise ContractError("AE execution device must be cpu or cuda:0")
        if (
            not isinstance(self.encoding_chunk_rows, int)
            or isinstance(self.encoding_chunk_rows, bool)
            or self.encoding_chunk_rows <= 0
        ):
            raise ContractError("AE encoding chunk size must be a positive integer")
        parameter_devices = {str(parameter.device) for parameter in self.model.parameters()}
        if parameter_devices != {self.device}:
            raise ContractError("AE model parameters differ from the execution device")

    def encode(self, x: np.ndarray) -> np.ndarray:
        import torch

        values = np.asarray(x, dtype=np.float32, order="C")
        if (
            values.ndim != 2
            or values.shape[1] != AEContract.input_dimension
            or not np.isfinite(values).all()
        ):
            raise ContractError("AE encoding input must be finite and exactly 127-dimensional")
        encoded: list[np.ndarray] = []
        self.model.eval()
        try:
            with torch.no_grad():
                for start in range(0, len(values), self.encoding_chunk_rows):
                    stop = min(len(values), start + self.encoding_chunk_rows)
                    tensor = torch.from_numpy(values[start:stop]).to(
                        device=self.device, dtype=torch.float32,
                    )
                    latent = self.model.encoder(tensor).to(device="cpu")
                    encoded.append(latent.numpy())
        except BaseException as error:
            if _is_cuda_oom(error):
                _release_cuda_cache()
                raise GPUOutOfMemoryTaskError(self.key, "encoding") from error
            raise
        output = (
            np.concatenate(encoded, axis=0)
            if encoded
            else np.empty((0, self.key.latent_dimension), dtype=np.float32)
        )
        if (
            output.shape != (len(values), self.key.latent_dimension)
            or output.dtype != np.float32
            or not np.isfinite(output).all()
        ):
            raise ContractError("AE encoder output differs from the frozen float32 contract")
        self.encode_calls += 1
        return output.astype(np.float64)


@dataclass(frozen=True)
class AERidgeHead:
    spec: AEHeadSpec
    ridge: Any
    representation: SharedAERepresentation

    def predict_from_latent(self, raw_x: np.ndarray, latent: np.ndarray) -> np.ndarray:
        raw = np.asarray(raw_x, dtype=np.float64)
        encoded = np.asarray(latent, dtype=np.float64)
        if raw.ndim != 2 or encoded.shape[0] != raw.shape[0]:
            raise ContractError("AE Ridge prediction arrays are not aligned")
        features = (
            np.column_stack((raw, encoded))
            if self.spec.family == "raw_plus_ae_ridge"
            else encoded
        )
        return np.asarray(self.ridge.predict(features), dtype=np.float64)


@dataclass(frozen=True)
class AEHeadBundle:
    """All Ridge heads sharing one model and one encoding pass per input matrix."""

    representation: SharedAERepresentation
    heads: tuple[AERidgeHead, ...]

    def predict_all(self, x: np.ndarray) -> dict[str, np.ndarray]:
        raw = np.asarray(x, dtype=np.float64)
        latent = self.representation.encode(raw)
        return {
            head.spec.candidate_id: head.predict_from_latent(raw, latent)
            for head in self.heads
        }


@dataclass(frozen=True)
class AETaskResult:
    key: AEExecutionKey
    bundle: AEHeadBundle
    fit_record: Mapping[str, Any]
    training_encode_calls: int


def _validate_fit_record(record: Mapping[str, Any], *, device: str) -> None:
    selected_epoch = record.get("selected_epoch")
    if (
        not isinstance(selected_epoch, int)
        or isinstance(selected_epoch, bool)
        or not 1 <= selected_epoch <= AEContract.max_epochs
        or record.get("device") != device
        or record.get("batch_size") != AEContract.batch_size
        or record.get("deterministic_algorithms") is not True
    ):
        raise ContractError("AE fit record differs from the frozen deterministic contract")


def fit_ae_head_task(
    key: AEExecutionKey,
    head_specs: Sequence[AEHeadSpec],
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    row_dates: Sequence[object],
    *,
    device: str = "cuda:0",
    cache: AutoencoderTaskCache | None = None,
    encoding_chunk_rows: int = DEFAULT_ENCODING_CHUNK_ROWS,
) -> AETaskResult:
    """Fit one shared AE and every frozen Ridge head as one atomic task."""

    if device not in {"cpu", "cuda:0"}:
        raise ContractError("AE execution device must be cpu or cuda:0")
    heads = tuple(sorted(head_specs, key=lambda item: (item.order, item.candidate_id)))
    if (
        not heads
        or len({item.candidate_id for item in heads}) != len(heads)
        or len({item.order for item in heads}) != len(heads)
    ):
        raise ContractError("AE task heads must be nonempty with unique IDs and order")
    features = np.asarray(x, dtype=np.float64)
    target = np.asarray(y, dtype=np.float64)
    weight = np.asarray(sample_weight, dtype=np.float64)
    dates = tuple(row_dates)
    if (
        features.ndim != 2
        or features.shape[1] != AEContract.input_dimension
        or target.shape != (len(features),)
        or weight.shape != target.shape
        or len(dates) != len(features)
        or not np.isfinite(features).all()
        or not np.isfinite(target).all()
        or not np.isfinite(weight).all()
        or weight.sum() <= 0
    ):
        raise ContractError("AE task arrays must be finite, aligned, and 127-dimensional")

    task_cache = cache if cache is not None else AutoencoderTaskCache()

    def factory() -> tuple[Any, Mapping[str, Any]]:
        return fit_autoencoder(
            features,
            dates,
            weight,
            latent_dimension=key.latent_dimension,
            seed=key.seed,
            device=device,
            batch_size=AEContract.batch_size,
        )

    try:
        model, fit_record = task_cache.resolve(key, factory)
        _validate_fit_record(fit_record, device=device)
        representation = SharedAERepresentation(
            key, model, device, encoding_chunk_rows=encoding_chunk_rows,
        )
        latent = representation.encode(features)
        fitted_heads: list[AERidgeHead] = []
        for spec in heads:
            head_features = (
                np.column_stack((features, latent))
                if spec.family == "raw_plus_ae_ridge"
                else latent
            )
            ridge = fit_weighted_ridge(
                head_features,
                target,
                weight,
                normalized_lambda=spec.normalized_lambda,
            )
            fitted_heads.append(AERidgeHead(spec, ridge, representation))
        del latent
        bundle = AEHeadBundle(representation, tuple(fitted_heads))
        return AETaskResult(key, bundle, dict(fit_record), representation.encode_calls)
    except GPUOutOfMemoryTaskError:
        task_cache.invalidate(key)
        raise
    except BaseException as error:
        if _is_cuda_oom(error):
            task_cache.invalidate(key)
            raise GPUOutOfMemoryTaskError(key, "training") from error
        raise
