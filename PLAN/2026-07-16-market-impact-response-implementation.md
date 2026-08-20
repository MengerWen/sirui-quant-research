# Market Impact Response Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use the repository coding workflow to implement this plan task-by-task.

**Goal:** Add a reusable normalized market-impact artifact and formal scorers for factors 38, 41, 42–47, and 50, with strict historical-baseline blocking and offline tests.

**Architecture:** Derive `market_impact_v1` once from `event_prestate_v1`, expose it through `SharedArtifacts`, and let pair/chain scorers consume the shared stream. Extend the existing strict-prior-day historical builder with a conditional response-latency distribution for factor 50.

**Tech Stack:** Python, pandas, NumPy, pytest, YAML preregistration validation.

**Status (2026-07-16):** Tasks 1–4 implemented. Focused regression: 69 passed;
complete offline AlgoBench regression: 259 passed, 1 skipped. Real calibration,
response-latency observation shards, and market-common-shock correction remain
server work and are not claimed complete.

---

The user explicitly forbids commits and extra worktrees, so the normal plan
commit checkpoints are intentionally omitted. Changes remain in the current
submodule worktree for user review.

### Task 1: Market-impact artifact

**Files:**
- Create: `因子/algobench/src/algobench/formal_impacts.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Test: `因子/algobench/tests/test_formal_impacts.py`

1. Write synthetic failing tests for side-oriented BBO, queue, trade, spread,
   imbalance, and volatility strengths and `[0, 1]` bounds.
2. Implement the causal event-transition builder without reading raw events.
3. Add the artifact to `SharedArtifacts` and build it once from event prestate.
4. Run the artifact and engine tests.

### Task 2: Response and chain scorers

**Files:**
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Create: `因子/algobench/tests/test_formal_response_scorers.py`
- Modify: `因子/algobench/tests/test_formal_scorers.py`

1. Add registered logic context to resolved score parameters so factor 42 and
   factor 45 variants remain distinct under one base scorer registration.
2. Write the shock/none/contradiction triplet and factor-45 opposite-semantics
   tests.
3. Implement action profiles, impact lookup, response evidence, factors 42–47,
   and the formal factor-43 artifact version.
4. Reuse `chain_v1` to implement factors 38 and 41.
5. Register every scorer and run response, chain, engine, and registry tests.

### Task 3: Conditional response-latency baseline and factor 50

**Files:**
- Modify: `因子/algobench/src/algobench/historical_baselines.py`
- Modify: `scripts/build_hist_baselines.py`
- Modify: `因子/algobench/tests/test_build_hist_baselines.py`
- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Modify: `因子/algobench/tests/test_formal_response_scorers.py`

1. Write failing strict-prior-day conditional histogram tests and a missing
   baseline blocked test.
2. Add `response_latency` observations, accumulators, output frames, manifests,
   loading, validation, and CLI wiring.
3. Implement factor 50 with the condition-matched lower-tail latency rank.
4. Run historical-baseline, response-scorer, and engine tests.

### Task 4: Preregistration and evidence documentation

**Files:**
- Modify: `PLAN/factor_preregister.yaml`
- Modify: `scripts/validate_preregister.py`
- Modify: `因子/algobench/tests/test_validate_preregister.py`
- Modify: `PLAN/最初构建因子.md`
- Modify: `因子/algobench/RUN_NOTES.md`

1. Append factor 43's new record and parameter-set version; preserve the old
   simple version and link `supersedes_record_id`.
2. Register `market_impact_v1`, update dependency vocabulary/inventory, and
   validate all 12-dimensional names.
3. Run targeted tests, then the complete offline AlgoBench suite.
4. Record exact measured test counts/timings and honestly distinguish local
   implementation from pending server calibration and production artifacts.
