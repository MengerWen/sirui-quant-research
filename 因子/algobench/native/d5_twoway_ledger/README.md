# D5 Dev-only two-way continuous ledger

D5 is a local WSL2 research replay, not a live fill certification. The normal
entrypoint is `d5-ledger ... --max-date 2025-09-30`. The cutoff is checked before
opening any daily projection; the calendar must be exactly 308 signed Dev dates.
Historical single-file Arrow containers are filtered at ingestion; the dated T5
minute / quote / projection files are opened only by the filtered day keys.

## Reuse and implementation boundaries

| Existing function | D5 usage / change |
|---|---|
| T5 `prepare` / `read_support` / `set_lagged_capacity` | Optional fixed Dev calendar, original 09:36 and 14:28–14:57 alignment; add start-quote presence audit (no start prices in the signed table). |
| W1 `Panel::load`, signed IM settlement / impact input | Optional hard Dev calendar; original physical panel and nine-Dev impact fit retained. Use signed W5 receipt for the fitted parameters, not a mixed-period result table. |
| T5 `Book::fill`, `side_support`, `PriceMap` | Direct reuse: lot sizes, opposite-side validity, actual realized capacity only inside the execution window, T−1 submission cap and actual cash/old shares. |
| W5 `Account::trade`, `restore`, `rebalance`, `settle_futures` | Preserve legacy path exactly. Separate fresh positive and negative residuals; reverse sale net cash is credited before new buy orders. Add chronological trade proof and exact daily waterfall. |
| W5 `rank` and `write` | Legacy parity only. New planner ranks independent score inputs by venue, without the within-window quote-eligibility mask. Both channels share common names only when consensus is active. The old daily CSV schema stays intact. |
| W1 `step0::hac` / W5 summary | Independent scalar stdlib implementation reproduces the HAC(5) Bartlett recipe and verifies every trade; it does not import engine or existing summary code. |

Before running the fixed grid, two accounts (legacy and 97/3 reverse) were
replayed for all 308 dates to verify input and cold start. Parallelism uses the
existing W5 local **8-worker** lease; accounts are independent, days within
each account are causal. The input and full transaction-proof output are I/O
dominated, so extending the lease would not necessarily accelerate completion.
No server, Doris, or post-cutoff daily source access. Windows Arrow adapters
use one BLAS/OMP thread and the existing T5 four read workers; actual simulation
is a Python-free C++ executable. The stdlib independent verifier is intentionally
separate from the C++ ledger; it consumes the chronological numeric proof.

## Inputs and execution

Read [`score-input-contract.json`](score-input-contract.json) first. `legacy`
is specifically the W5 score/selection convention, not a strict pre-entry
contract. `pre` never ranks based on post-09:35 quote support; it cannot repair
an upstream score package whose missingness already reflects post-entry data.
Shanghai native keys are N3 projection **tokens**, not real exchange stock
identities. Do not join a real D2b code to a lookalike token without an independently
signed crosswalk or matching physical projection.

1. From this checkout use `prepare.ps1 -Work D:/DevCache/tmp/sirui/<unique-task>
   -Out E:/MG/_TaskRuntime/sirui/active/<unique-task> -BaselineScores`
   to regenerate the Dev-only signed panel and build/test in WSL2. The optional
   baseline exports signed E0/SSE+ and **-E0 placeholder** reverse scores. For
   D5a the frozen risk/engineering run uses `freeze.py <work> <out>` once before
   the first full replay. For D5b supply distinct model-arm configs and a JSON
   trial design with `configs` arrays (name, capital, ...).
2. `prepare_scores.py convert <work> <buy-manifest.json> <buy.scores> --max-date
   2025-09-30` and separately the sell manifest. For new model-arm runs prefer
   `pre`; run a separate `legacy` baseline using the W5 signed input. Do not
   overwrite a signed prior arm or confuse scores for different channels.
3. WSL2: use `env -i PATH=/nonexistent d5-ledger <daily-projections> <work>
   <config> <buy.scores> <sell.scores|-> <prequotes|-> <daily.csv> 8
   --max-date 2025-09-30`. The output includes `.d5.csv`, `.sales.csv`, and
   `.cash.csv` sidecars. Set the explicit cutoff on every run. A pre-entry margin
   requires the separately signed actual receipt-time quote; it cannot be
   estimated from the historical aggregate execution quote.
4. WSL2 stdlib: `python3 -I -B verify.py <daily.csv> <work> <out>
   <signed-W5-dir> --max-date 2025-09-30`. D5a requires the 8 W5 comparator
   accounts; a new model-only arm run can explicitly pass `--skip-w5-parity`
   after the baseline has been independently accepted. The verifier independently
   rebuilds cash and sold quantities and computes Dev-only HAC/waterfall.
   The daily files may be gzip-compressed with `.gz` appended to each name.
   `test_contract.py <work> <daily-projections> <out>` exercises synthetic
   rejected dates, native score keys and the independent verifier; it never
   opens a real post-cutoff file.

## Funding / attribution

Old carry repair and base rebalance have priority. W5's base rebalance never
assumes its own unsettled sales fund its buys. The reverse leg sells only old
shares; confirmed net cash released by *actual* reverse fills plus the capped
available working cash pad fund the positive leg. Independent scores are
ranked separately; a collision gives the reverse leg priority. At exit the
positive sale is attempted before reverse buyback, using real remaining free
cash (old IM margin locked). Both residual directions carry continuously.

Daily decomposition uses the W5 benchmark definition: base alpha + matched
buy-side and sell-side net direct contribution − buy carry drag − sell carry
drag − opening-cash drag + IM net = whole-account net excess. The small pad
does not imply that actual opening cash exactly equals the target pad. Cash
funding shares are bounded: min = amount beyond confirmed buffer, max = amount
up to realized reverse proceeds; cash is fungible. `old_cap_funding_limited`
is the unfinanced share of selected old-share reference notional, not an
observed exchange reject or an estimate after realized liquidity constraints.

The Dev rule trial count excludes fixed AUM and channel replication and excludes
engineering port tests; the freeze identifies the blocked margins distinctly.
The engine's signed physical-book tests are separate from the economics of
real D1b/D2b/D4b score models. Preserve the per-day and chronological compressed
audit evidence, source receipts and config. All other work files are regenerable.

## F1 repair (Dev-only, no new trials)

- T5 capacity uses the most recent 20 *preceding sessions* including signed June
  prehistory, with 10 positive finite samples by default (`--min-periods N`).
  Missing/suspended days are skipped within that fixed window, never replaced
  by observations from the decision day. June has 19 sessions, not 20. The
  adapter writes a separate `capacity-warmup.bin` only if all pinned minute,
  coverage and quote payloads can be verified; it never invents projections or
  trades before July. `prepare.ps1 -RequireWarmup` fails on missing payload.
  The D5 binary also rejects missing prehistory by default; explicitly pass
  `--allow-missing-warmup` for a *diagnostic* no-warmup replay, not a steady-state
  certification. A fully cash opening on the first simulation day is real,
  unless a separately signed opening-inventory/account handoff is provided.
  Joined Shanghai capacity is recomputed with the same effective-day rule
  from signed realized windows. June Shenzhen codes cannot identify Shanghai
  tokens; hence joint steady-state mode rejects until that independent signed
  June history is available. The diagnostic override still permits joint replay.
- Morning-channel sell exits may use actual positive bid-time and quantity
  support with a conservative blended bid and a common cap; partial morning
  sells are limited by the supported fraction of turnover and the observed
  time-weighted bid size. Whole-window no-bid and corrupt/uncovered windows
  reject. Closing-channel orders and closing windows stay conservative.
- W5 IM targets actual residual cash including holding variation, with integer
  contracts, locked margin and a retained T0 cash buffer. Smart sleeve fills
  charge the same explicit exchange fee and existing impact/quote spread only.
  T0 may consume available smart old shares in the same securities account;
  economic sleeve ownership changes only on a base trade, and outstanding
  replacement inventory remains in carry. Same-day purchases never replenish
  old shares. The independent verifier also checks sleeve sales ceilings.
- Reporting masks: `dev_308`, `dev_ex20` (first 20 valuation dates omitted),
  `dev_ex924` (2024-09-24 through 2024-10-08 inclusive omitted) and their
  intersection. These are slices of the identical continuous ledger, not new
  simulations. `ex_basis` and its HAC interval remain explicit. `fix_f1_report.py`
  compares the signed old B0 rows with the corrected ledger on identical keys.
- F1 default was designed with frozen 95/97/98% stock, Top1/2/5%, morning/close
  and 20/30/50/100M replication, not a parameter sweep or strategy choice. Only
  the Dev cutoff is allowed. The historical exact-W5 parity check remains a
  legacy receipt check; corrected ledgers require new independent cash/T+1
  evidence rather than pretending unchanged values match the old engine.
