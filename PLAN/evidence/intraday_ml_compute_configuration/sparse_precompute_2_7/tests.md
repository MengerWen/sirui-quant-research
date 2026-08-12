# §2.7 advanced-sparse precompute reuse — server evidence

Server/shared venv: `dataserver-1`, `/home/wenjie/hdd-store/.venvs/sirui`; revision `23f15ba5c95e236bfe2cca82d6fd9811fc5fcfe1`. No study or formal run was created.

Server regression result: `17 passed in 15.22s`. Exact tests compare Adaptive Lasso and Sparse Group Lasso fits with and without precomputed state: coefficients, intercept, lambda_max, objective, and KKT residual are bitwise equal.

The full 144-candidate frozen-table probe (`PERFORMANCE.json`) produced identical outcome/prediction map hash `6942b25957a7d37bab5f8027ee2f816bf7bbd665f9be8c6ca38fd9a637485c53` with all 144 candidates successful. The cache has exactly 28 entries per context: 4 preliminary Ridge `(H)`, 12 Adaptive states `(H,gamma)`, and 12 SGL states `(H,l1_mix)`. Measured small-context wall time is 0.700326475314796 s → 0.49211614904925227 s (1.4230918385177915x).

Versions: Python 3.14.4; numpy 2.4.6; scipy 1.18.0; scikit-learn 1.9.0; lightgbm 4.7.0; xgboost-cpu 3.4.0; torch 2.13.0.
