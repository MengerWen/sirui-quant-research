# Server runtime/progress verification

Shared environment: `/home/wenjie/hdd-store/.venvs/sirui`.

Revision deployed and tested: `88ec84afe6ed3339dfbcc5166132c3af130f3f34`.

```text
$SIRUI_VENV/bin/python -m pytest -q \
  test_intraday_ml_stage_runtime.py test_intraday_ml_autoencoders.py \
  test_intraday_ml_ae_compute_reuse.py test_intraday_ml_compute_reuse.py \
  test_intraday_ml_pspline_reuse.py test_intraday_ml_orchestration.py \
  test_run_guarded.py
..............................................................           [100%]
62 passed in 34.39s
```

The predictive Development entrypoint now discovers real fit/checkpoint tasks, assigns a
deterministic logical-hash task ID, and reports family, fold, candidate, seed, PID, current
process RSS, wall time and CPU time. Final `total_units` equals the number of tasks actually
discovered and `completed_units` is monotone. Non-predictive batches retain one real unit.

During integration, the predictive entrypoint was found not to pass the newly required
`numerical_contract` and `runtime_compute` arguments. That latent runtime `TypeError` was
fixed before this verification by passing both frozen contract objects explicitly.

No study was created, no label capability was opened, and no formal research run was started.
