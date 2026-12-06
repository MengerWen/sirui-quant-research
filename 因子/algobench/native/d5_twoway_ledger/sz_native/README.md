# SZ-only D5 Dev reproduction (F1, no June capacity warmup)

This adapter is opt-in. The existing Windows/T5/W1/W5 joint path is unchanged.
The fixed Stage1A source files are byte-for-byte originals; `build.sh` verifies
all three imported sources and applies the existing T5 patch to a scratch copy.
`n1_prepare.py` is the original N1 reader from `bdcb8a04`; never invoke its
unbounded historical `main` for this Dev-only task.

## Sources and reuse

- Original N04 `stock_days` formulas: signed N05 roster, signed daily-price
  month shards, historical industry snapshots and IM marks. The roster's
  `csi2000` flag, **not** filtered predictions, defines membership. May/June
  daily observations supply causal lagged features/marks only; evaluation and
  every projected day are 2024-07-01–2025-09-30 (308). The N04 legacy industry
  cutoff is retained for reproduction; it is not a new PIT research design.
- Original Phase2 `project` and T5 `day_inputs` column/window definitions:
  signed minute coverage/shards and signed quotes (one read per day/shard).
  G2 embedded score columns are reconstructed from the registered 25 Dev OOF
  members per channel. The actual D5 buy scores are separately keyed signed B0.
- W1 `Panel::load`, Stage1A `read_day`, T5 `read_support` and
  `set_lagged_capacity`, W5 `Account` and D5 `verify` remain the business kernels.
  In SZ mode `w1-extra.bin` has `sh=0`; `index2000.bin` is keyed by the 308
  frozen dates, with the F1 full-market comparator supplied independently. Its
  joint coverage is not observable (NaN); no synthetic Shanghai observations.
  `index_sz` remains computed from actual Shenzhen marks in D5.
- `dev-scalars.json` contains only 126 impact, 8 delay and 308 F1 benchmark
  daily scalars. Delay is frozen/audited but not used by the D5 B0 account.

## Execution on wangly

Use a fresh independent `/tmp/wangly-<task>` and the existing repository
transport; do not switch the official checkout. Run both stages under the
repository `run_guarded.py` with 16 cores, 100G, swap 0. Limit Python native
threads to 1 and use up to 8 read/parse workers; the C++ account replay uses 8
workers with sequential trading days per account. The preparation objects are
read-only, verified by SHA, and never written to S3. The daily projections,
adapters and fills are task-local tmpfs and must not be transferred off machine.
The F1 proof stream size ~1.85GB and projected/support arrays <1GB fit the
tmpfs and guard budgets; all outputs are rebuildable from signed sources.

```bash
bash sz_native/build.sh "$task/build"
python -B sz_native/prepare_sz.py "$task/work" \
  /tmp/wangly-d4b-344/out/predictions --workers 8 --without-warmup
env -i PATH=/nonexistent "$task/build/d5-ledger" \
  "$task/work/projection" "$task/work" "$task/work/grid.cfg" \
  "$task/work/buy.scores" - - "$task/work/daily.csv" 8 \
  --max-date 2025-09-30 --sz-only --allow-missing-warmup
python -B verify.py "$task/work/daily.csv" "$task/work" "$task/work" \
  "$task/work" --max-date 2025-09-30 --skip-w5-parity
```

This is a no-warmup diagnostic, not a steady-state signoff. The normal native
entry still requires signed capacity prehistory and rejects joint arms with
`--sz-only`. `prepare-audit.json` carries only aggregate coverage and field
content fingerprints (normalized NaN payload, ordered real SZ keys), so the
local reference can audit reconstruction without any per-security output.
The two B0 files and D4b prediction directory are protected, read-only inputs.
