#!/usr/bin/env python3
"""Fit and predict every frozen intraday-ML model family on deterministic miniature data."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import time
import traceback

import numpy as np
from threadpoolctl import threadpool_limits

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json
from algobench.ml.autoencoders import fit_autoencoder, fit_conditional_autoencoder
from algobench.ml.contracts import load_contract_bundle
from algobench.ml.gam import fit_pspline_gam
from algobench.ml.ipca import fit_ipca
from algobench.ml.linear_models import (
    ELASTIC_FRACTIONS, LASSO_FRACTIONS, fit_adaptive_lasso, fit_coordinate_descent_path,
    fit_sparse_group_lasso, fit_weighted_ridge,
)
from algobench.ml.representations import fit_pcr_ridge, fit_weighted_pls
from algobench.ml.structural import fit_structural_ica, weighted_pca
from algobench.ml.tree_models import (
    fit_adaboost, fit_hist_gbrt_checkpoints, fit_lightgbm, fit_random_forest,
    fit_regression_tree, fit_xgboost, predict_lightgbm, predict_xgboost,
)


def _family(bundle, slug: str) -> dict:
    return next(item for item in bundle.candidates["families"] if item["family_slug"] == slug)


def _assert_prediction(value: np.ndarray, rows: int) -> None:
    prediction = np.asarray(value, dtype=np.float64)
    if prediction.shape != (rows,) or not np.isfinite(prediction).all() or np.ptp(prediction) <= 1e-12:
        raise RuntimeError("smoke prediction must be aligned, finite, and nonconstant")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-dir", type=Path, default=ROOT / "因子/algobench/configs")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rows-per-date", type=int, default=64)
    args = parser.parse_args()
    if args.rows_per_date < 8:
        parser.error("--rows-per-date must be at least 8")
    bundle = load_contract_bundle(args.config_dir)
    rng = np.random.Generator(np.random.PCG64DXSM(20260804))
    dates = 21
    rows = dates * args.rows_per_date
    x = rng.normal(size=(rows, 127))
    beta = np.r_[np.array([0.8, -0.5, 0.3, 0.2, -0.1]), np.zeros(122)]
    y = x @ beta + 0.1 * rng.normal(size=rows)
    weight = np.exp(np.linspace(-0.5, 0.5, rows)); weight /= weight.mean()
    date_codes = np.repeat(np.arange(dates), args.rows_per_date)
    row_dates = np.asarray([f"2025-01-{index + 1:02d}" for index in date_codes], dtype=object)
    validation = rng.normal(size=(max(64, args.rows_per_date), 127))
    records: list[dict[str, object]] = []

    def check(name: str, callback) -> None:
        started = time.perf_counter()
        try:
            prediction = callback()
            _assert_prediction(prediction, len(validation))
            records.append({"family": name, "status": "pass", "elapsed_seconds": time.perf_counter() - started})
        except Exception as exc:
            records.append({
                "family": name, "status": "fail", "elapsed_seconds": time.perf_counter() - started,
                "error_type": type(exc).__name__, "error": str(exc), "traceback": traceback.format_exc(),
            })

    os.environ.update({
        "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1", "VECLIB_MAXIMUM_THREADS": "1",
    })
    with threadpool_limits(limits=1):
        check("raw_ridge", lambda: fit_weighted_ridge(x, y, weight, normalized_lambda=1.0).predict(validation))
        check("raw_lasso", lambda: fit_coordinate_descent_path(
            x, y, weight, family="raw_lasso", fractions=LASSO_FRACTIONS,
        )[-1].predict(validation))
        check("raw_elastic_net", lambda: fit_coordinate_descent_path(
            x, y, weight, family="raw_elastic_net", fractions=ELASTIC_FRACTIONS, l1_ratio=0.5,
        )[-1].predict(validation))
        check("adaptive_lasso", lambda: fit_adaptive_lasso(
            x, y, weight, gamma=1.0, lambda_max_fraction=0.03,
        )[0].predict(validation))
        groups = tuple(np.asarray(item, dtype=int) for item in np.array_split(np.arange(127), [47, 51, 79, 91]))
        check("sparse_group_lasso", lambda: validation @ fit_sparse_group_lasso(
            x, y, weight, groups=groups, normalized_lambda=0.03, l1_mix=0.5,
        ).coefficient)
        check("pcr_ridge", lambda: fit_pcr_ridge(
            x, y, weight, dimension=5, normalized_lambda=1.0,
        ).predict(validation))
        check("weighted_pls", lambda: fit_weighted_pls(x, y, weight, dimension=3).predict(validation))
        check("regression_tree", lambda: fit_regression_tree(
            x, y, weight, max_depth=3, min_weight_fraction_leaf=0.003, seed32=20260804,
        ).predict(validation))
        check("random_forest", lambda: fit_random_forest(
            x, y, weight, max_depth=6, min_weight_fraction_leaf=0.003,
            max_features="sqrt", seed32=20260804,
        ).predict(validation))
        check("adaboost", lambda: fit_adaboost(
            x, y, weight, base_depth=1, learning_rate=0.03, seed32=20260804,
        ).predict(validation))
        hist_config = _family(bundle, "hist_gbrt")["base_configs"][1]
        check("hist_gbrt", lambda: fit_hist_gbrt_checkpoints(
            x, y, weight, config=hist_config, seed32=20260804, checkpoints=(100,),
        )[0].predict(validation))
        check("pspline_gam", lambda: fit_pspline_gam(
            x[:, :3], y, weight, interior_knots=4, smoothness_lambda=10.0,
        ).predict(validation[:, :3]))
        # Use frozen small-sample rows for smoke data.  L01 requires 2,000
        # observations per leaf, while L02's 0.7 bagging fraction leaves fewer
        # than 2 * 500 rows per round.  L04 retains all rows with 500 per leaf.
        lightgbm_config = _family(bundle, "lightgbm")["base_configs"][3]
        check("lightgbm", lambda: predict_lightgbm(
            fit_lightgbm(x, y, weight, base_config=lightgbm_config, seed=20260804, rounds=200),
            validation, checkpoint=200,
        ))
        xgboost_config = _family(bundle, "xgboost")["base_configs"][1]
        check("xgboost", lambda: predict_xgboost(
            fit_xgboost(x, y, weight, base_config=xgboost_config, seed=20260804, rounds=200),
            validation, checkpoint=200,
        ))
        try:
            import torch
            torch.use_deterministic_algorithms(True)
            torch.set_num_threads(1)
            torch.set_num_interop_threads(1)
        except Exception:
            pass

        def ae_prediction(raw_plus: bool) -> np.ndarray:
            import torch
            model, _ = fit_autoencoder(x, row_dates, weight, latent_dimension=5, seed=20260804)
            model.eval()
            with torch.no_grad():
                train_latent = model.encoder(torch.from_numpy(x.astype(np.float32))).numpy()
                valid_latent = model.encoder(torch.from_numpy(validation.astype(np.float32))).numpy()
            train_features = np.column_stack([x, train_latent]) if raw_plus else train_latent
            valid_features = np.column_stack([validation, valid_latent]) if raw_plus else valid_latent
            return fit_weighted_ridge(train_features, y, weight, normalized_lambda=1.0).predict(valid_features)

        check("ae_ridge", lambda: ae_prediction(False))
        check("raw_plus_ae_ridge", lambda: ae_prediction(True))
        check("structural_pca", lambda: weighted_pca(x, weight).transform(validation, n_components=5)[:, 0])
        def ica_sources() -> np.ndarray:
            sources = rng.laplace(size=(rows, 5))
            mixing = rng.normal(size=(5, 127))
            observed = sources @ mixing
            return np.asarray(
                fit_structural_ica(observed, date_codes, dimension=5, seed=20260804)["sources"]
            )[:len(validation), 0]

        check("structural_ica", ica_sources)

        def ipca_reconstruction() -> np.ndarray:
            ipca_days, per_day, p, dimension = 16, 50, 6, 2
            z = rng.normal(size=(ipca_days * per_day, p))
            codes = np.repeat(np.arange(ipca_days), per_day)
            gamma = rng.normal(size=(p, dimension))
            factors = rng.normal(size=(ipca_days, dimension))
            intercept = rng.normal(scale=0.1, size=ipca_days)
            returns = intercept[codes] + np.sum((z @ gamma) * factors[codes], axis=1)
            returns += rng.normal(scale=0.02, size=len(returns))
            fit = fit_ipca(z, returns, codes, dimension=dimension, max_iter=100)
            return fit.reconstruct(z, codes)[:len(validation)]

        check("ipca_historical_reconstruction", ipca_reconstruction)

        def cae_score() -> np.ndarray:
            result = fit_conditional_autoencoder(
                x, y, date_codes, latent_dimension=1, seed=20260804, max_epochs=5,
            )
            direction = np.asarray(result["beta"]).mean(axis=0)
            return validation[:, :1] @ direction

        check("conditional_ae_historical_reconstruction", cae_score)
    payload = {
        "schema_version": "intraday_ml_all_model_smoke_v1",
        "status": "pass" if records and all(item["status"] == "pass" for item in records) else "failed",
        "model_family_count": len(records), "records": records,
        "rows": rows, "features": 127, "dates": dates, "validation_rows": len(validation),
        "threads_per_library": 1,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0 if payload["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
