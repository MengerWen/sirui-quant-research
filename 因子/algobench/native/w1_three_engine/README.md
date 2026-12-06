# W1 physical audit + continuous architecture replay

Local-only WSL2 C++ research entry. No Doris, SSH or API. One bounded
calendar, July 2024 through October 2026. Do not point it at another date
range without a new research contract.

## Function-level reuse

| Existing implementation | W1 use |
|---|---|
| Signed Stage 1A read_day / prepare_t0, T5 prepare.py | Exact 52-field inputs and aligned directional evidence |
| T5 read_support, set_lagged_capacity, side_support, Book::price / fill / round_order | Quote fail-closed support, 09:36 / 11:01–11:30 / 14:28–14:57, historic sizing, order lots and fills |
| N7 signed N3 SSE projection assembly | Joint venue keys / positive-only mid_present / direction-state reconciliation |
| N1 signed, im_data, impact_data | SHA verification, IM settlement/cost conventions, Dev-only T7 five-depth impact and visible capacity |
| N7 existing nightly account CSV | Independent baseline and joint benchmark verification |

panel.hpp uses the T5 reader without rerunning hundreds of historical
control accounts. audit.cpp computes paired reverse returns and the
pre-specified physical overlap and capacity measurements. sim.cpp owns
new continuous inventory, cash, carry, lot matching and IM ledger logic;
all new holdings are unavailable for same-day sale. Its price mapping is
conditional on the T7 nine Dev days; Shanghai transfer and two-leg
sequencing cannot be certified with source data available locally.

## Reproduce

Run from this repository in a fresh per-task directory on D. See T5
run.ps1 for source pins and exact copy/patch steps. Do not run the whole
T5 grid for this task:

1. Copy the pinned signed Stage1A stage1a_ledger.cpp and stage1a_inputs.hpp
   into <work>/source; copy this repo's T5 execution.hpp, evaluation.hpp
   there and apply stage1a.patch with git apply --unidiff-zero.
2. Run the existing T5 prepare.py <work> <runtime> (4 Arrow workers; BLAS=1).
   For this task also ran the signed Stage1A prepare_baskets.py to verify
   coverage and Dev OOF/full-score identity; W1 does not use its industry
   classification in ranking.
3. Export 因子/algobench/native/n1_clean_arch/prepare.py at local signed
   SHA bdcb8a04c9a55bd396b5072469f02fd3ad90b85f into <work>/n1_prepare.py
   (no remote). Invoke this folder's prepare.py <work> <runtime>.
4. In WSL2 compile audit.cpp and sim.cpp with GCC12,
   -std=c++20 -O2 -pthread -I<work>/source. Set TMPDIR=<work>.
   The ELF binaries run with env -i PATH=/nonexistent; no libpython.
5. Run audit <daily-projections> <work> <work> and
   step0.py <work> <out> <runtime>. Verify the Step0 JSON, then run
   freeze.py <work> <out> once on that report for immutable candidate IDs.
6. Run sim <daily-projections> <work> <work>/w1.cfg <work>/daily.csv 8
   and summarize.py <work> <out>; validate with verify.py <out> <runtime>.
   Preserve the signed daily CSV.gz and JSON; scratch is regenerable.

The original 2024-06 signed minute manifest has 19 June sessions but the
canonical local cache does not contain them. The primary gate is 464
normal sessions after the cold first 20; 484-day normal and pressure
segments are retained. The concentrated basket cannot be chosen until
day 21, so a separate ex-40 sensitivity is also recorded.

C has no signed security/day two-finance eligibility tape. The two
relaxed-eligibility capacity references are theoretical conditional
calculations, not a certified runnable short architecture; they must not
be passed to W5 as NAV.
