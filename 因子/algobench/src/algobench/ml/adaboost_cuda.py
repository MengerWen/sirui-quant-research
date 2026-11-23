"""Deterministic CUDA presorted shallow CART backend for AdaBoost.R2."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, Sequence

import numpy as np

from .contracts import ContractError


FEATURE_THRESHOLD = 1.0e-7


@dataclass(frozen=True)
class PresortedRegressionTree:
    nodes: tuple[dict[str, float | int | None], ...]
    feature_count: int

    def predict(self, x: np.ndarray) -> np.ndarray:
        features = np.asarray(x, dtype=np.float32)
        output = np.empty(features.shape[0], dtype=np.float64)
        stack = [(0, np.arange(features.shape[0], dtype=np.int64))]
        while stack:
            node_id, indices = stack.pop()
            node = self.nodes[node_id]
            if node["feature"] is None:
                output[indices] = float(node["value"])
                continue
            feature = int(node["feature"])
            threshold = float(node["threshold"])
            left_mask = features[indices, feature] <= threshold
            stack.append((int(node["left"]), indices[left_mask]))
            stack.append((int(node["right"]), indices[~left_mask]))
        return output

    @property
    def feature_importances_(self) -> np.ndarray:
        values = np.zeros(self.feature_count, dtype=np.float64)
        for node in self.nodes:
            if node["feature"] is None:
                continue
            decrease = max(
                0.0,
                float(node["sse"])
                - float(self.nodes[int(node["left"])]["sse"])
                - float(self.nodes[int(node["right"])]["sse"]),
            )
            values[int(node["feature"])] += decrease
        total = float(values.sum())
        return values / total if total > 0.0 else values


class CudaPresortedShallowTreeBuilder:
    """Own one immutable sorted real design and fit weighted depth<=2 trees."""

    def __init__(self, features: np.ndarray, target: np.ndarray) -> None:
        import torch

        if not torch.cuda.is_available():
            raise ContractError("CUDA AdaBoost backend has no visible CUDA device")
        torch.use_deterministic_algorithms(True)
        self.torch = torch
        self.x = torch.as_tensor(
            np.ascontiguousarray(features, dtype=np.float32),
            dtype=torch.float32, device="cuda",
        )
        self.y = torch.as_tensor(
            np.array(target, dtype=np.float64, copy=True),
            dtype=torch.float64, device="cuda",
        )
        self.y2 = torch.square(self.y)
        self.order = torch.argsort(self.x, dim=0, stable=True)
        self.sorted_x = torch.gather(self.x, 0, self.order)
        self.sorted_y = self.y[self.order]
        self.sorted_y2 = self.y2[self.order]

    def _best_split(
        self, counts, member, minimum_leaf_weight: float,
    ) -> tuple[int, float] | None:
        torch = self.torch
        node_weight = counts * member
        total_weight = torch.sum(node_weight)
        if float(total_weight.item()) < 2.0 * minimum_leaf_weight:
            return None
        total_y = torch.dot(node_weight, self.y)
        total_y2 = torch.dot(node_weight, self.y2)
        parent_sse = total_y2 - total_y * total_y / total_weight
        sorted_weight = node_weight[self.order]
        cumulative_weight = torch.cumsum(sorted_weight, dim=0)[:-1]
        cumulative_y = torch.cumsum(
            sorted_weight * self.sorted_y, dim=0,
        )[:-1]
        cumulative_y2 = torch.cumsum(
            sorted_weight * self.sorted_y2, dim=0,
        )[:-1]
        right_weight = total_weight - cumulative_weight
        valid = (
            (cumulative_weight >= minimum_leaf_weight)
            & (right_weight >= minimum_leaf_weight)
            & (self.sorted_x[:-1] + FEATURE_THRESHOLD < self.sorted_x[1:])
        )
        loss = (
            cumulative_y2
            - torch.square(cumulative_y) / cumulative_weight
            + (total_y2 - cumulative_y2)
            - torch.square(total_y - cumulative_y) / right_weight
        )
        loss = torch.where(valid, loss, torch.inf)
        flat_position = int(torch.argmin(loss).item())
        position, feature = divmod(flat_position, int(loss.shape[1]))
        best_loss = loss[position, feature]
        if not bool(torch.isfinite(best_loss)) or not bool(best_loss < parent_sse):
            return None
        left_value = self.sorted_x[position, feature]
        right_value = self.sorted_x[position + 1, feature]
        threshold = left_value / 2.0 + right_value / 2.0
        if not bool(torch.isfinite(threshold)) or bool(threshold == right_value):
            threshold = left_value
        return feature, float(threshold.item())

    def fit(
        self, counts_value: np.ndarray, *, max_depth: int,
        min_weight_fraction_leaf: float = 0.001,
    ) -> PresortedRegressionTree:
        torch = self.torch
        if max_depth not in {1, 2}:
            raise ContractError("CUDA Ada weak tree depth is outside 1/2")
        counts = torch.as_tensor(
            np.asarray(counts_value, dtype=np.float64),
            dtype=torch.float64, device="cuda",
        )
        total_weight = float(torch.sum(counts).item())
        minimum_leaf_weight = min_weight_fraction_leaf * total_weight
        nodes: list[dict[str, float | int | None]] = []

        def build(member, depth: int) -> int:
            node_weight = counts * member
            weight = torch.sum(node_weight)
            weighted_y = torch.dot(node_weight, self.y)
            weighted_y2 = torch.dot(node_weight, self.y2)
            value = weighted_y / weight
            sse = weighted_y2 - weighted_y * weighted_y / weight
            node_id = len(nodes)
            nodes.append({
                "feature": None, "threshold": None, "left": None,
                "right": None, "value": float(value.item()),
                "weight": float(weight.item()), "sse": float(sse.item()),
            })
            split = None if depth == max_depth else self._best_split(
                counts, member, minimum_leaf_weight,
            )
            if split is None:
                return node_id
            feature, threshold = split
            left = member & (self.x[:, feature] <= threshold)
            right = member & ~left
            left_id = build(left, depth + 1)
            right_id = build(right, depth + 1)
            nodes[node_id].update({
                "feature": feature, "threshold": threshold,
                "left": left_id, "right": right_id,
            })
            return node_id

        build(torch.ones(self.x.shape[0], dtype=torch.bool, device="cuda"), 0)
        return PresortedRegressionTree(tuple(nodes), int(self.x.shape[1]))


class CudaPresortedAdaBoostRegressor:
    """AdaBoost.R2 with exact bootstrap-count CART and CUDA presorted splits."""

    def __init__(
        self, *, base_depth: int, learning_rate: float, random_state: int,
        n_estimators: int,
    ) -> None:
        self.base_depth = int(base_depth)
        self.learning_rate = float(learning_rate)
        self.random_state = int(random_state)
        self.n_estimators = int(n_estimators)
        self.loss = "linear"
        self.estimators_: list[PresortedRegressionTree] = []
        self.estimator_weights_ = np.zeros(self.n_estimators, dtype=np.float64)
        self.estimator_errors_ = np.ones(self.n_estimators, dtype=np.float64)

    backend_label = "CUDA"

    def _make_builder(
        self, features: np.ndarray, target: np.ndarray,
    ) -> CudaPresortedShallowTreeBuilder:
        return CudaPresortedShallowTreeBuilder(features, target)

    @staticmethod
    def _cleanup_builder(builder: CudaPresortedShallowTreeBuilder) -> None:
        del builder
        import torch

        torch.cuda.synchronize()
        torch.cuda.empty_cache()

    def _predict_training_tree(self, builder, tree, features) -> np.ndarray:
        return tree.predict(features)

    def fit(
        self, x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray,
    ) -> "CudaPresortedAdaBoostRegressor":
        self.estimators_ = []
        self.estimator_weights_.fill(0.0)
        self.estimator_errors_.fill(1.0)
        self.termination_reason_ = "fit_in_progress"
        features = np.ascontiguousarray(x, dtype=np.float32)
        target = np.asarray(y, dtype=np.float64)
        weight = np.asarray(sample_weight, dtype=np.float64).copy()
        if (
            features.ndim != 2 or target.shape != (features.shape[0],)
            or weight.shape != target.shape or not np.isfinite(features).all()
            or not np.isfinite(target).all() or not np.isfinite(weight).all()
            or np.any(weight < 0.0) or float(weight.sum()) <= 0.0
        ):
            raise ContractError(f"{self.backend_label} Ada fit inputs are invalid")
        weight /= weight.sum()
        zero_weight_mask = weight == 0.0
        epsilon = np.finfo(np.float64).eps
        random_state = np.random.RandomState(self.random_state)
        builder = self._make_builder(features, target)
        try:
            for iteration in range(self.n_estimators):
                weight = np.clip(weight, a_min=epsilon, a_max=None)
                weight[zero_weight_mask] = 0.0
                # sklearn consumes one derived weak-tree random_state before
                # drawing the weighted bootstrap.  Preserve that stream even
                # though the exact presorted splitter needs no tie RNG.
                random_state.randint(np.iinfo(np.int32).max)
                bootstrap_idx = random_state.choice(
                    features.shape[0], size=features.shape[0], replace=True,
                    p=weight,
                )
                counts = np.bincount(
                    bootstrap_idx, minlength=features.shape[0],
                ).astype(np.float64, copy=False)
                tree = builder.fit(counts, max_depth=self.base_depth)
                self.estimators_.append(tree)
                prediction = self._predict_training_tree(builder, tree, features)
                error_vector = np.abs(prediction - target)
                sample_mask = weight > 0.0
                masked_weight = weight[sample_mask]
                masked_error = error_vector[sample_mask]
                error_max = float(masked_error.max())
                if error_max != 0.0:
                    masked_error /= error_max
                estimator_error = float(np.sum(masked_weight * masked_error))
                if estimator_error <= 0.0:
                    self.estimator_weights_[iteration] = 1.0
                    self.estimator_errors_[iteration] = 0.0
                    self.termination_reason_ = "perfect_fit_zero_weighted_error"
                    break
                if estimator_error >= 0.5:
                    if len(self.estimators_) > 1:
                        self.estimators_.pop()
                    self.termination_reason_ = (
                        "next_weak_learner_weighted_error_at_least_half"
                    )
                    break
                beta = estimator_error / (1.0 - estimator_error)
                estimator_weight = self.learning_rate * np.log(1.0 / beta)
                self.estimator_weights_[iteration] = estimator_weight
                self.estimator_errors_[iteration] = estimator_error
                if iteration != self.n_estimators - 1:
                    weight[sample_mask] *= np.power(
                        beta,
                        (1.0 - masked_error) * self.learning_rate,
                    )
                weight_sum = float(np.sum(weight))
                if not np.isfinite(weight_sum) or weight_sum <= 0.0:
                    self.termination_reason_ = "nonfinite_or_nonpositive_sample_weight_sum"
                    break
                if iteration < self.n_estimators - 1:
                    weight /= weight_sum
        finally:
            self._cleanup_builder(builder)
        if len(self.estimators_) >= self.n_estimators:
            self.termination_reason_ = "requested_maximum_reached"
        return self

    def predict_checkpoint(self, x: np.ndarray, checkpoint: int) -> np.ndarray:
        limit = int(checkpoint)
        if limit <= 0 or limit > len(self.estimators_):
            raise ContractError("CUDA Ada checkpoint is unreachable")
        predictions = np.asarray([
            estimator.predict(x) for estimator in self.estimators_[:limit]
        ], dtype=np.float64).T
        sorted_idx = np.argsort(predictions, axis=1)
        weights = self.estimator_weights_[:limit]
        weight_cdf = np.cumsum(weights[sorted_idx], axis=1)
        median_idx = (
            weight_cdf >= 0.5 * weight_cdf[:, -1][:, np.newaxis]
        ).argmax(axis=1)
        median_estimators = sorted_idx[np.arange(predictions.shape[0]), median_idx]
        return predictions[np.arange(predictions.shape[0]), median_estimators]

    def predict(self, x: np.ndarray) -> np.ndarray:
        return self.predict_checkpoint(x, len(self.estimators_))

    def staged_predict(self, x: np.ndarray) -> Iterator[np.ndarray]:
        for checkpoint in range(1, len(self.estimators_) + 1):
            yield self.predict_checkpoint(x, checkpoint)

    @property
    def feature_importances_(self) -> np.ndarray:
        if not self.estimators_:
            raise ContractError("CUDA Ada model is not fitted")
        weights = self.estimator_weights_[:len(self.estimators_)]
        importances = np.asarray([
            tree.feature_importances_ for tree in self.estimators_
        ])
        total = float(weights.sum())
        return (
            np.average(importances, axis=0, weights=weights)
            if total > 0.0 else np.zeros(importances.shape[1], dtype=np.float64)
        )
