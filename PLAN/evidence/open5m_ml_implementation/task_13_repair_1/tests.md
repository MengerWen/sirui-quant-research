# Task 13 repair-and-recheck verification

Baseline revision: 9789249742b8bf8fc16b1cefe6951eac7a7ea0e0

## Root-cause probes

- Server CANARY_RESULT.json: all eight mandatory launcher/formal-execution checks were false.
- Server TASK_15_STEP_REVIEW.json: the finding was incorrectly classified as stop_failed solely because repair requires a new code revision.
- Local source inspection: the default Development result was implementation_canary with empty candidates and OOF; PBO/freeze/final scripts accepted caller-provided paths instead of manifest-only parents.
- Local Task 13 evidence: the launcher assertion only checked guard string fragments; the 220-date fixture exercised a synthetic raw Ridge helper, not the formal stage CLI or all pipelines.

## Repair batch 1 checks

- Command: python -m pytest 因子/algobench/tests -q -k intraday_ml
- Result: 84 passed, 1231 deselected in 23.51s
- Exact stage CLI help is executed for all scripts in the 17-stage allowlist.
- Typed context tests cover required source identity and Development denial of Final-label mounts.
- Renderer tests cover bwrap, token argv, guard parameters, study/environment/source/review hashes, and pre-launch context validation.
- All intraday ML scripts and all algobench/ml Python files passed py_compile using PowerShell-expanded exact file paths.
- git diff --check: pass.

## Repair batch 2 checks (2026-08-12)

- Command: `python -m pytest 因子/algobench/tests -q -k intraday_ml`
- Result: 99 passed, 1231 deselected in 40.03s.
- Full algobench suite: 1300 passed, 28 skipped, 2 pre-existing fail-closed recovery-identity failures in `test_intraday_panel_recovery.py`.
- The two unrelated failures compare frozen blob/revision `31a46d...` / `4596ed...` with current HEAD label blob/revision `0bcb85...` / `7927a8...`; changing them would authorize cross-revision legacy-label reuse and is outside this PLAN repair.
- `git diff --check`: pass. New selector/attribution/final CLI help: pass.
- Local all-model actual fit/predict smoke: 18/20 pass; only LightGBM and XGBoost are unavailable in the local Windows runtime and report precise dependency-preflight failures.
- Miniature Bridge/Final test proves one joint 294-date fit call, 55-date label-blind prediction, sealing, hash-before-label access, Final evaluation, and access-ledger ordering.
- Implemented: formal candidate/nested OOF execution, full-Development exact-config selector, checkpoint reuse, fold-local SGL lambda-max, representation gates, attribution/permutation/SHAP/LOFO work execution, Bridge refit, sealed model and signed-factor predictions, Final Primary MBB and signed BY, prefix-safe completion validator.

## Current stop boundary

- No new formal study or Development/Bridge/Final research run has been created.
- Server 20/20 dependency-complete model smoke and exact revision deployment remain before the user-requested compute-resource configuration pause.
