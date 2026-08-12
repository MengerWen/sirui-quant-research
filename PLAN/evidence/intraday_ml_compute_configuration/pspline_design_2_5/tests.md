# §2.5 P-spline design reuse and Gram investigation — server evidence

- Server/shared environment: `dataserver-1`, `/home/wenjie/hdd-store/.venvs/sirui`
- Tested revision: `2ac1ee1f9927c02e39b4473fb73f4fccfacf4de1`
- No study or formal research run was created.

Server regression command covered the dedicated old-vs-new reference, nonlinear, PCA/AE cache, Development runner, and final-pipeline tests. Final result after two layout repairs: `14 passed in 15.24s`; the focused cache-residency rerun was `9 passed in 6.13s`.

The first failure was caused by converting the Fortran-contiguous spline basis to C layout before `np.average`; the second was caused by converting the Fortran-contiguous wide design before BLAS GEMV. Both changed last bits despite identical values. Restoring both frozen layouts made basis means, coefficients, EDF, predictions, and hashes exactly equal; no tolerance was relaxed.

`DESIGN_REUSE.json` evaluates all 48 frozen P-spline candidates: design builds fall from 48 to 3, the cache holds only the current knots design, and all prediction hashes retain map hash `9414e3becb8b8cf8b32d5b40ebaeb062eafc170ecfce23ce82508aa21d917c55`.

`CHUNK_NUMERICS.json` proves row-blocked accumulation is not bitwise equivalent. On the server 5000×20/K=8 probe, prediction max absolute difference is `3.870415099527236e-11`, max relative difference is `3.722011536523853e-09`, and coefficient max relative difference is `8.495840962657938e-09`. The option remains disabled (`None`) at every execution call site. It requires a separate numerical-tolerance decision and full-scale memory canary before activation.

Package identity: Python 3.14.4; numpy 2.4.6; scipy 1.18.0; scikit-learn 1.9.0; lightgbm 4.7.0; xgboost-cpu 3.4.0; torch 2.13.0.
