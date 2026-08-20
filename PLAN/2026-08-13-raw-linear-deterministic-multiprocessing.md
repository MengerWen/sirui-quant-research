# Raw-linear deterministic multiprocessing implementation plan

Date: 2026-08-13
Branch: `codex/ml-raw-linear`
Base: `c98324d136d0c83e21de430bbef96874bab66506`

## Scope and invariants

Add a family-specific adapter without wiring the formal CLI and without changing the common
scheduler, `TaskSpec`, progress schema, or stage orchestration.  The adapter must preserve the
frozen candidate table, H/lambda/l1-ratio axes, fold and context identities, one-SE selector input,
float64 coordinate-descent stream, cyclic selector, tolerance, iteration ceiling, and dual-gap
gate.

Inner task granularity is one complete strong-to-weak path for:

- Ridge: `(selection_context, inner_fold, H)`;
- Lasso: `(selection_context, inner_fold, H)`, including the null diagnostic checkpoint;
- Elastic Net: `(selection_context, inner_fold, H, l1_ratio)`.

Outer refits are built only from a completed selection record.  Full-development selection is a
separate context with separate failure state.  Workers open content-addressed fit arrays and
weights read-only.  Coordinate-descent weighted designs are content-addressed and shared only when
their dtype, shape, order, and bytes are exact.

## Steps

1. Add failing adapter tests for static task count, exact one-worker equivalence, failure isolation,
   diagnostic semantics, deterministic randomized reduction, retry, selection identity, refit
   dependency, and convergence-repair behavior.
2. Add `ml/raw_linear_tasks.py` for immutable candidate/context/task payloads, content-addressed
   read-only arrays, complete path execution, and exact design identities.
3. Add `ml/raw_linear_execution.py` for plan construction, common-scheduler dispatch, deterministic
   reduction, legacy-selector adaptation, and selection-dependent refit plans.
4. Run targeted tests and the complete raw-linear/ML family regression with all library threads set
   to one.  Audit candidate/fold/seed/numerical constants and run `git diff --check`.
5. Commit only this plan, the two family modules, and their tests; push `codex/ml-raw-linear` and
   record the exact feature tip.

## Integration canary plan

After the integration revision wires the adapter, run the same real raw-linear context serially and
with 1, 2, 4, 8, and 12 workers.  Compare coefficients, intercepts, predictions, selected IDs,
failures, progress inventory, wall/CPU/RSS, and artifact hashes in `RAW_LINEAR_COMPARISON.json`.
No server command is run by this feature task.

Expected integration benchmark interface and server command template (the integration task owns
this entrypoint and the formal CLI wiring):

```bash
ssh sirui-server
cd /home/wenjie/src/sirui-quant-research
INTEGRATION_REV="$(git rev-parse HEAD)"
CANARY_ROOT="/home/wenjie/hdd-store/scratch/sirui/raw-linear-canary/${INTEGRATION_REV}"
STAGE_CONTEXT="<same-real-raw-linear-stage-context.json>"

python scripts/benchmark_intraday_ml_raw_linear.py \
  --mode serial --stage-context "$STAGE_CONTEXT" \
  --output-root "$CANARY_ROOT/serial"

for WORKERS in 1 2 4 8 12; do
  python scripts/benchmark_intraday_ml_raw_linear.py \
    --mode adapter --workers "$WORKERS" --stage-context "$STAGE_CONTEXT" \
    --output-root "$CANARY_ROOT/workers-${WORKERS}"
done

python scripts/benchmark_intraday_ml_raw_linear.py \
  --mode compare --baseline "$CANARY_ROOT/serial" \
  --candidate "$CANARY_ROOT/workers-1" \
  --candidate "$CANARY_ROOT/workers-2" \
  --candidate "$CANARY_ROOT/workers-4" \
  --candidate "$CANARY_ROOT/workers-8" \
  --candidate "$CANARY_ROOT/workers-12" \
  --json-output "$CANARY_ROOT/RAW_LINEAR_COMPARISON.json"
```

The comparison must fail closed unless the 1-worker adapter is exact to serial and every worker
count has identical coefficients, intercepts, predictions, selected IDs, candidate failures,
task inventory, and completion status.  Interrupted runs must remain scratch-only and must not be
accepted as complete comparison inputs.
