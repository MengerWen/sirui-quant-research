# Formal Chain and Scorers Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Build the versioned formal order-chain and formal-aggressor cluster artifacts, implement the requested factor/control scorers, and verify every behavior offline with synthetic data.

**Architecture:** Keep Doris and raw-event access unchanged. Derive parameter-specific `chain_v1` views only from the shared scale-free pair candidates, and derive aggressive clusters only from `lifecycle_v1` formal-aggressor evidence plus `event_prestate_v1`; scorers consume these in-memory artifacts and fall evidence back to orders with the existing max assignment rule. Chain scorers return dynamic `chain_end_ts` anchors so `formal_aggregation.HorizonSpec` removes right-censored chain tails.

**Tech Stack:** Python 3.10+, pandas, NumPy, pytest, existing AlgoBench formal engine/primitives/pairing/aggregation modules.

---

### Task 1: Lock artifact schemas with synthetic tests

**Files:**
- Create: `因子/algobench/tests/test_formal_chains.py`
- Create: `因子/algobench/tests/test_formal_chain_scorers.py`

**Steps:**
1. Add a 3–5 order same-side chain fixture with deterministic scored edges.
2. Assert connected-component membership, edge mean/20% quantile, quantity conservation, price-path, completion, and tail timestamp fields.
3. Assert aggressive clustering uses only lifecycle events whose formal aggressor is the lifecycle order and never vendor side.
4. Run the new tests and confirm they fail because the artifact/scorer interfaces do not exist yet.

### Task 2: Implement `chain_v1` and aggressive-cluster artifacts

**Files:**
- Create: `因子/algobench/src/algobench/formal_chains.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`

**Steps:**
1. Define immutable artifact containers and explicit schema columns/versions.
2. Select deterministic matched high-quality edges, construct undirected connected components, and attach chain IDs to edges.
3. Compute chain node/edge counts, edge mean/geometric mean/20% quantile, quantity error and conservation, signed price-path metrics, BBO-follow residual, root-target completion, tail IDs, and `chain_end_ts`.
4. Extract formal-aggressor order nodes, connect close consecutive same-side aggressive orders, and compute timing, clip stability, depth use, state response, market-volume alignment, completion, and cluster-end statistics.
5. Run artifact tests and existing engine tests.

### Task 3: Implement and register the requested scorers

**Files:**
- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Modify: `因子/algobench/tests/test_formal_chain_scorers.py`

**Steps:**
1. Implement factors 26–28 from aggressive clusters and chain motifs.
2. Implement factors 29–37 from `chain_v1`; use incident-edge saturation for 29, mean-edge length saturation for 30, and 20% edge-quality constraint for 31.
3. Implement factor 40 from post-trade same/near-price replenishment components.
4. Implement periodic slicing, fixed clip, and volume-participation controls from aggressive-cluster timing/quantity/state statistics.
5. Register each scorer with the frozen YAML dimensions and dynamic chain/cluster horizon anchors.
6. Assert factors 29–31 exact answers, 32/35/36 directional monotonicity, periodic-sequence ranking, and chain-tail right-censoring.

### Task 4: Unblock factor 34 without changing its frozen formula identity

**Files:**
- Modify: `PLAN/factor_preregister.yaml`
- Modify: `scripts/validate_preregister.py`
- Modify: `因子/algobench/tests/test_validate_preregister.py`

**Steps:**
1. Mark `chain_v1` ready with its repository producer path.
2. Transition the existing factor-34 records from `blocked` to `preregistered` and clear the dependency reason; do not alter formal columns, formula version, periods, or dimensions.
3. Update frozen validation expectations and assert all three factor-34 aggregation records remain chain-dependent.
4. Run registry validation tests.

### Task 5: Offline regression and evidence updates

**Files:**
- Modify: `PLAN/最初构建因子.md`
- Modify: `因子/algobench/RUN_NOTES.md`

**Steps:**
1. Run focused artifact/scorer/engine/registry tests with a repository-local pytest base temp.
2. Run the full AlgoBench offline suite and record exact pass/skip/fail counts and elapsed time.
3. Update PLAN §§3.10, 4 factors 26–37/40, and 5.1–5.3 with honest “implemented and offline verified; server calibration pending” evidence paths.
4. Append RUN_NOTES with formulas, artifact schema versions, test commands, measured counts, and the local Doris/RQData limitation.
5. Review `git diff` and confirm no file outside the submodule changed. Do not commit or push.
