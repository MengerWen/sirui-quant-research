# Verification

All decision-bearing tests ran on `dataserver-1` in the shared environment
`/home/wenjie/hdd-store/.venvs/sirui` with all BLAS/OpenMP thread variables set to one.

## Targeted server regression

Command:

`python -m pytest test_intraday_ml_linear.py test_intraday_ml_development_runner.py -q`

Result after the final warm-start-checkpoint correction: `17 passed in 31.77s`.

## Complete intraday-ML server regression

Command:

`python -m pytest test_intraday_ml_*.py -q`

Result: `133 passed in 212.52s`.

Persistent server log:

`/home/wenjie/hdd-store/scratch/sirui/intraday_ml_formal_launch_20260813/RAW_LINEAR_REPAIR_SERVER_ML_TESTS.log`

SHA-256: `fe43aeaab9a04fafade0baa13af61e7edbe8fab9bdc9b0792f3626049f3a3a7d`.

## Additional checks

- `git diff --check`: pass.
- Local targeted diagnostic: `17 passed in 5.70s`.
- Local complete ML diagnostic: 128 passed; five Windows-only benchmark tests cannot import the Unix
  `resource` module. Those five are unrelated platform exclusions and are all covered by the passing
  server suite above; no local result is used as decision evidence.
- Final-label capability opened: no.
