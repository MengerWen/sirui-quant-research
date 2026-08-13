# ML GPU and structural family execution implementation plan

## Scope and invariants

This feature branch adds family-specific execution modules for the two predictive
autoencoder families and the three diagnosis-only structural families. It does
not register them in a shared entrypoint and does not change the public
scheduler, `TaskSpec`, progress schema, candidate table, folds, half-lives,
lambda grids, checkpoints, seeds, seed promotion, RankIC/one-SE selection,
dtype, random streams, convergence thresholds, or label capabilities.

The predictive AE execution unit is exactly one `(context, H, K, seed)` group.
It trains one X-only autoencoder, encodes the training matrix once, and fits all
`ae_ridge` and `raw_plus_ae_ridge` lambda heads from that shared latent matrix.
Prediction through the returned bundle also encodes an input matrix once for all
heads. CUDA production metadata requests one GPU token for exclusive `cuda:0`
use while retaining one CPU token, so unrelated CPU tasks can overlap in the
existing process scheduler.

ICA remains `structural_diagnosis`. IPCA and Conditional AE remain
`historical_structure_reconstruction`. Their execution API rejects restricted
label capability and recursively rejects predictive/portfolio artifact fields.

## Step 1: Contract tests

- Output: focused tests for AE cache count, shared heads/latent, selected epoch,
  CUDA repeatability, OOM atomic failure, resource metadata, deterministic
  completion order, and structural artifact/label boundaries.
- Test: the new tests fail before the execution modules exist.

## Step 2: Predictive AE execution module

- Output: `algobench.ml.gpu_execution` with immutable execution keys and head
  specs, a scoped model cache, chunked ordered float32 encoding, an all-head
  prediction bundle, exclusive GPU metadata, and explicit CUDA OOM task errors.
- Test: one fit and one train encoding serve both AE families and every lambda;
  output order follows frozen candidate order; repeated same-backend CUDA runs
  are exact when CUDA is available.

## Step 3: Structural execution module

- Output: `algobench.ml.structural_execution` wrapping the existing frozen ICA,
  IPCA, and Conditional AE algorithms in diagnosis-only result contracts.
- Test: each family has the correct role, no predictive artifact can cross the
  boundary, and any restricted-label request fails before model execution.

## Step 4: Verification and delivery

- Output: targeted and related ML test results, numerical-contract audit,
  whitespace validation, focused commits, and the pushed feature SHA.
- Test: targeted execution tests, all AE/structural/diagnosis/resource scheduler
  tests, `git diff --check`, and a final diff audit all pass.

## Integration-only follow-up

The unified integration revision must register these family executors with the
shared entrypoint and use the existing scheduler/task graph. It must also run the
server canaries that emit `AE_GPU_EQUIVALENCE.json` and
`AE_CPU_GPU_MIXED_COMPARISON.json`, sample GPU utilization/VRAM, and verify mixed
CPU/GPU concurrency. This feature branch neither deploys nor starts those runs.

After integration, from the unchanged server checkout at the exact integrated
revision, use a fresh canary root under the scratch root and no study/label
capability:

```text
SIRUI_VENV=/home/wenjie/hdd-store/.venvs/sirui
SERVER_REPO=/home/wenjie/src/sirui-quant-research
CANARY_ROOT=/home/wenjie/hdd-store/scratch/sirui/ml-gpu-structural-canary-<revision>

$SIRUI_VENV/bin/python scripts/benchmark_intraday_ml_ae_gpu.py build \
  --source-root <validated-development-feature-root> \
  --registry <frozen-factor-registry> \
  --output $CANARY_ROOT/AE_INPUT.npz --rows 100000 --half-life 60

$SIRUI_VENV/bin/python scripts/benchmark_intraday_ml_ae_gpu.py run \
  --input $CANARY_ROOT/AE_INPUT.npz \
  --output-root $CANARY_ROOT/ae-equivalence \
  --latent-dimension 20 --seed 20260804 --batch-size 8192

$SIRUI_VENV/bin/python scripts/benchmark_intraday_ml_mixed_scheduler.py \
  --task-manifest <study-free-cpu-canary-task-manifest> \
  --ae-input $CANARY_ROOT/AE_INPUT.npz \
  --output-root $CANARY_ROOT/mixed-comparison
```

The integration canary publisher must validate the raw outputs before atomically
publishing normalized summaries named `AE_GPU_EQUIVALENCE.json` and
`AE_CPU_GPU_MIXED_COMPARISON.json`. The first must contain same-CUDA-backend
state/prediction hashes, selected epoch, CPU/GPU tolerance diagnostics, GPU
utilization samples, peak utilization, PyTorch peak allocated bytes, and
`nvidia-smi` peak VRAM. The second must contain serial/mixed hashes, completion
and reduction order, overlap evidence, wall-time comparison, CPU/RSS data, GPU
utilization/VRAM, and empty restricted-label/formal-run fields. Any CUDA OOM or
missing/malformed measurement fails the entire canary and publishes neither
normalized result.
