# Task 1 verification

- Local data fixtures: `5 passed in 9.11s`.
- Full source proposal: 354 factor manifests, 8 blocks/date, exact 495 order; 292 Development label shards opened and 837,908 rows checked; 2 Bridge + 60 Final label manifests hashed without opening their Parquet values.
- Initial unqualified PyPI resolution failed because standard `xgboost` and `torch` pulled NVIDIA/CUDA dependencies. The direct requirements were repaired to official `xgboost-cpu` plus the official PyTorch CPU wheel index.
- Corrected full `--dry-run --ignore-installed --only-binary=:all:` resolved 39 packages. Direct versions were LightGBM 4.7.0, xgboost-cpu 3.4.0, torch 2.13.0+cpu, SHAP 0.52.0; zero package names began with `cuda` or `nvidia`.
- No package was installed and the shared venv remained unchanged.
