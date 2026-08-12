# Formal-run performance-gate override

- Decision date: 2026-08-13
- Decision authority: explicit user instruction after review of the 12-hour `stop_failed`
- Prior evidence: `../stop_failed_12h_v2/`
- Accepted optimistic RandomForest-only lower bound: 20.6179247 hours at perfect 14-core use
- Action: create a new protocol-hash study and run the complete frozen research computation

This decision does not claim that A/B/C/D or `T_rerun <= 12h` passed. It accepts the measured
performance shortfall so that the full result can be computed. It does not reduce candidates,
half-life or lambda grids, seeds, folds, epoch ceilings, or precision. The resource plan,
environment identity, numerical contracts, automatic review, append-only failure evidence, and
Bridge/Final capability gates remain mandatory.

The 2026-08-11 study `open5m_total127_v1_20260811T144757Z_3cfa4c88` is a terminated old-revision
renderer canary with no active artifact and no formal experiment registry. It is not reused or
modified. The formal computation authorized here uses a new study because this decision changes
the protocol identity.
