# W5 conditional three-engine continuous ledger

Local WSL2 experiment, not a production execution certification. Consumes
the signed calendar ending 2026-10-30, W1/N1/T5 physical projection contract,
W2 E0 / Dev-first E2 morning and E1 close scores, and W3 K300/K500 weights.
No network or database access.

## Frozen design and interpretation

- Ten strategy structures, four fixed capacity scenarios each, 40 separate
  accounts. A deterministic attribution-only re-run is not a discovery trial.
- W2 choice is solely recorded Dev pure-arm ordering. Joint close and morning
  are paired separately; independent SZ account pair is morning only.
  No eleventh pure-SZ hit300 control after seeing results. W1 signed joint
  hit300 and W3 signed full-market returns are distinct historical controls.
- N3 anonymous SSE IDs never join to W3 real codes. W3 weights normalized
  within SZSE; unmapped weight would remain cash (all delivered weights match).
- W3 target economic quantities freeze at weekly/forced events; unfinished
  targets retry. Smart stock orders charge at least 10bp per leg plus T7.
  Dual smart and hit sleeves have separate physical/old inventory, one cash
  and margin ledger and shared per-name/per-window capacity. Active buy
  budget is limited to trading-sleeve cash. IM target is fixed 5% or 20%
  for single sleeves and residual cash for dual; integer contracts mean
  actual combined notional is not precisely 100%.
- All accounts are conditional E-clock scenarios; Shanghai depth is only
  a Shenzhen mapping. No edge overrides upstream No-Go or certifies PIT.

## Function-level reuse

| Existing function | Use in W5 |
|---|---|
| Stage1A read_day / prepare_t0 | Signed daily projection/marks, economic quantities |
| T5 prepare, read_support, set_lagged_capacity | 09:36 and 14:28–14:57, 20 preceding sessions |
| T5 Book::price/fill/round_order, side_support | Shared participation, empty/partial sides, lots, cash and direction |
| W1 Panel::load / clean_config / tails | Joint signed projections and IM, venue-specific rank |
| W1 PriceMap::bp/ceiling | Signed nine-Dev T7 impact and depth ceiling |
| W1 continuous account design | Direct matched flow, carry, discrete IM; W5 adds sleeve inventory/confirmed cash |
| N1 prepare: impact_data / im_data | Input SHA, Dev-only model, contract settlement identity |
| W1 step0::hac / PERIODS | Summary math; independent scalar readback verifies HAC/IR/TE |

W5 extends W1 account logic where inventory must split into real sleeves;
the same native T5 Book performs actual fills. verify.py does not import
the simulator or summary math.

## Reproduce

Invoke run.ps1 with Work under D:/DevCache/tmp/sirui and Out under
E:/MG/_TaskRuntime/sirui/active, both fresh, from this checkout. It freezes
the ten structures, prepares signed inputs, compiles the native engine,
runs a 30-day Dev smoke and two deterministic replays, summarizes, then
independently verifies. The first original W5 replay did not yet have the
three extra sleeve attribution fields; the common 55 fields and raw sale
audit matched the attribution replay exactly. Reproduced final code runs
the same final schema twice. Signed upstream artifacts remain read-only.

Original full replay: 8-core local lease, peak ~1.8 GiB RSS, ~51s wall
including inputs and stock-day proof output; primarily I/O-bound. Preserve
signed results and source; scratch is rebuildable. No main merge or push.
