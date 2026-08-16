# No-RF Research Contract Implementation Plan

1. Freeze `NO_RF_BASE_SHA=b68effb0486b04f7ce26e4bd106be9edd7fbc610`
   and record local/origin/server/worktree state plus retained RF audit paths.
2. Add failing tests for no-RF inventory and identities; zero RF candidate/DAG/
   queue/dispatch/artifact counts; scheduler, resume, publication and parent
   rejection; selection/combination/attribution/PBO exclusion; Final-label
   closure; and unchanged non-RF candidate/numerical identities.
3. Add the versioned no-RF contract and overlay configs, typed loader, derived
   identities, and central fail-closed validators.
4. Wire no-RF policy through candidate rendering, Development graph/scheduler,
   resume, atomic publication, design freeze, selection, downstream analysis,
   result validation, and parent eligibility without altering legacy RF code.
5. Add a metadata-only no-RF contract canary and deterministic output builders
   for inventories, graph validation, parent rejection, resource plan, cost
   model, numerical equivalence, review, and evidence hashes.
6. Run directed tests first, then the non-RF intraday ML suite and required
   shared regressions; compile all changed Python and run `git diff --check`.
7. Commit and push `codex/ml-no-rf-contract`; fast-forward main only if
   `origin/main` still equals the recorded base; deploy the exact revision with
   fetch/switch/pull --ff-only to a clean server checkout.
8. Run the metadata-only canary under `run_guarded.py --memory-max 100G`, monitor
   it, validate zero RF counts and all evidence, and stop before Prompt 12 or any
   formal Development/Bridge/Final activity.

