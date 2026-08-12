# §2.6 fold-array cache — server evidence

Server/shared venv: `dataserver-1`, `/home/wenjie/hdd-store/.venvs/sirui`; revision `7677ffaed0c0eab96752b24ce5fa3f3bf6c5ca22`. No study or formal research run was created.

The server regression suite returned `9 passed in 16.38s`. Dedicated assertions compare cached arrays with the prior `vstack`/`concatenate` construction using `np.array_equal`, compare downstream Ridge coefficients/intercept exactly, require read-only cached values, prove H changes reuse X/y/row_dates but not weights, and verify true access-order LRU eviction at capacity two.

The 800,000×127 server assembly probe in `PERFORMANCE.json` measured first assembly at 0.3936773808673024 s and a different-H cache hit at 0.04096637200564146 s (9.60976922274419x). X, y, and row_dates are identical objects; weights are distinct. Peak RSS did not increase on the hit (2,723,340 KiB in this synthetic probe).

Versions: Python 3.14.4; numpy 2.4.6; scipy 1.18.0; scikit-learn 1.9.0; lightgbm 4.7.0; xgboost-cpu 3.4.0; torch 2.13.0.
