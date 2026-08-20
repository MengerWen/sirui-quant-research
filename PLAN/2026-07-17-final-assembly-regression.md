# Final Assembly Regression Implementation Plan

> **For Codex:** Execute this plan serially in the existing `sirui-quant-research` worktree. Do not commit, push, access live data, or update the parent submodule pointer.

**Goal:** Close the preregister/runtime inventory, add a deterministic 2-stock × 2-day synthetic formal-path regression, finish pilot smoke/progress contracts, and align production documentation with the implemented L1 and `data_time` facts.

**Architecture:** Preserve the existing stock-day engine, stage-2 processors, L2 gateway, and appended preregister records. Add only contract-level integration code and tests; derive inventory and notebook outputs from the current YAML/registries rather than historical counts.

**Tech Stack:** Python, pytest, pandas, PyYAML, parquet/json manifests, nbformat.

---

### 1. Establish and close the executable inventory

- Inspect `PLAN/factor_preregister.yaml`, formal naming/engine/stage-2 registries, and `scripts/validate_preregister.py`.
- Extend validator tests only for uncovered contracts: uniqueness, triplet order, raw/idio pairs, supersession, capability declarations, blocked reasons, and provider/path-invariant naming.
- Verify with `python scripts/validate_preregister.py --json` and focused preregister tests.

### 2. Add the formal 2-stock × 2-day synthetic assembly regression

- Build deterministic synthetic L2/L1/label fixtures without network or raw-L2 persistence.
- Exercise window split, pre-state, lifecycle/FIFO, pairing, chains, impacts, all unlocked stock-day scorers, placebo, stage-2/raw-idio, panel, formal9 labels, and notebook dry-run.
- Assert uniqueness/order/range/availability/telemetry, fail-closed blocked columns, no future leakage, 10:30 boundary, input-order determinism, seed reproducibility, stage-2 idempotence/fingerprint invalidation, schema/manifest consistency, and naive/aware time equivalence.

### 3. Finish notebook and pilot interfaces

- Dry-run notebooks over the current active executable inventory and enforce four cells, metadata, formal panel/formal9-only reads, `fl.evaluate(..., labels="formal9")`, blocked gating, path safety, and raw/idio quadrants.
- Add backward-compatible `run_pilot.py --smoke` selection, explicit override precedence, isolated output roots, notebook toggle, flushed stage/stock-day progress, and tests. Preserve full-pilot defaults and scheduler semantics.

### 4. Close L1 provenance, timezone, and operational documentation

- Verify reference cache/schema/provider/fetched-at contracts and add regression tests only where absent.
- Correct stale `rqdata` path or naive-UTC production statements while retaining clearly labelled historical facts.
- Finalize README, storage boundary, factor plan, L1 switch status, RUN_NOTES append-only correction, and RUNBOOK gates/resume/failure criteria without inventing server results.

### 5. Verify the assembled tree

- Run focused suites, validator JSON, the new integration test, full `因子/algobench/tests`, and snapshot tests only if its code/public contract changed.
- Run compileall, `git diff --check`, forbidden-path/leakage/L2-gateway scans, and final `git status`.
- Remove only this run's verified pytest temporary directory; report exact pass/fail/skip counts and all remaining untracked files.
