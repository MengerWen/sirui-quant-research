# Nonrandom Calibration, Active Cycles, and Idiosyncratic Decomposition Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use the Code workflow to implement and verify each task in this same submodule worktree. Do not commit, push, create another worktree, or delegate.

**Goal:** Add deterministic conditional placebo calibration, the remaining conservative active-cycle scorers, and resumable raw/idiosyncratic stage-2 products without another L2 extraction.

**Architecture:** The one stock-day replay remains the only raw-event boundary. It writes a versioned, minimal placebo sufficient-statistic artifact next to the existing scale-free pair candidates; f39/f51/f52 run as stock-day scorers, while f48/f49 consume the saved derived artifacts through a stage-2 processor and f53 consumes completed daily raw-panel shards through a separate cross-sectional processor. A shared stage-2 registry and preregistration metadata make producer identity explicit without registering a fake f53 stock-day scorer.

**Tech Stack:** Python, pandas/numpy, PyArrow Parquet, YAML preregistration, pytest.

---

### Task 1: Conditional placebo artifact and engine

**Files:** create `因子/algobench/src/algobench/formal_placebo.py`; modify `formal_engine.py`, `formal_panel.py`, and `paths.py`; create `test_formal_placebo.py`.

1. Add failing tests for fixed-seed reproducibility, stock/date/channel/side/window/state isolation, all four null mechanisms, and fail-closed insufficient strata.
2. Implement explicit `PlaceboConfig`, input/output schemas, fingerprints, failure reasons, vectorized within-stratum permutations, and atomic read/write.
3. Build the minimal artifact once from shared causal artifacts and persist it from the existing DailyScheduler consumer.
4. Run the placebo and engine/panel tests.

### Task 2: Stock-day sixth-layer scorers

**Files:** modify `formal_scorers.py`; extend `test_formal_scorers.py` and `test_formal_engine.py`.

1. Add known-answer tests for conservative two-sided quote management, five-element active revision cycles, and signed cost-improving completed cycles.
2. Implement f39/f51/f52 by reusing scored pair edges, chains, market impacts, prestate, and shared aggregation/H_k.
3. Preserve NaN for missing observability, zero only for observed absent behavior, and reject post-10:30 or outcome fields.
4. Register the three stock-day scorers and rerun focused tests.

### Task 3: Formal stage-2 placebo processor for f48/f49

**Files:** create `formal_stage2.py` and `scripts/build_nonrandom_placebo.py`; modify `paths.py`; extend panel/registry tests.

1. Register f48/f49 as `panel_stage2_processor` records.
2. Compute real and null repost scores with identical link definitions, and chain percentiles from chain length, edge quality, conservation, price path, and completion jointly.
3. Write one atomic/resumable daily stage-2 shard with input/config fingerprints and failure telemetry; never requery L2.
4. Test strong links/chains, random-null calibration, resume, fingerprint invalidation, column order, and `[0,1]`/NaN bounds.

### Task 4: f53 raw/idiosyncratic decomposition

**Files:** create `idio_decomposition.py`, `scripts/build_idio_decomposition.py`, and `test_idio_decomposition.py`; modify notebook generation and notebook tests.

1. Load a completed raw daily panel plus pre-registered group/state observations only.
2. Publish paired raw/idiosyncratic count/qty/amount columns for soft repost and cancel urgency, estimating same-time liquidity-group/state baselines with explicit cross-sectional sufficiency gates.
3. Atomically write resumable daily stage-2 shards/manifests with schema/config/input fingerprints, counts, coverage, and failure reasons.
4. Test four-quadrant interpretation, insufficient cross-section fail-closed, reciprocal naming/order, and resume invalidation.

### Task 5: Preregistration, documentation, and full verification

**Files:** modify `PLAN/factor_preregister.yaml`, `scripts/validate_preregister.py`, `PLAN/最初构建因子.md`, `PLAN/RUNBOOK_服务器执行顺序.md`, and `因子/algobench/RUN_NOTES.md`; extend validator tests.

1. Add backward-compatible producer-kind metadata and artifact/processor registries; validator distinguishes stock-day, stage-2, and blocked records.
2. Update status text only to the level proven locally and remove all hard-coded stale inventory counts from operational expectations.
3. Document the one-replay rule, exact stage-2 commands/inputs/resume gates/failures, and the interrupted 27/150 pilot truth.
4. Run validator, focused tests, full AlgoBench tests, compileall, diff check, forbidden path scans, boundary diff scans, and report exact results.
