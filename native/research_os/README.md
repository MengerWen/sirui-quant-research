# Research OS CLI — Phase 1

Independent C++20 control plane. Uses only the C++ standard library and the repository's vendored `third_party/nlohmann-json/json.hpp`. No Python interpreter, bindings, database, package downloads, or real trading data are needed to build or test it.

## Build and use

```sh
cmake -S native/research_os -B /tmp/research-os-build -DCMAKE_BUILD_TYPE=Release
cmake --build /tmp/research-os-build --parallel 4
env -i PATH=/usr/bin:/bin ctest --test-dir /tmp/research-os-build --output-on-failure
ldd /tmp/research-os-build/research_os_cli

research_os_cli validate evidence_card.json
research_os_cli ingest evidence_card.json --state-dir /path/to/state
research_os_cli stats --state-dir /path/to/state
research_os_cli render-dashboard --state-dir /path/to/state --out /path/to/DASHBOARD.md
```

On Windows the default state directory is `E:/MG/_TaskRuntime/sirui/_research_os`; WSL maps it to `/mnt/e/MG/_TaskRuntime/sirui/_research_os`. The default dashboard is `DASHBOARD.md` in the state directory. Other Linux hosts require an explicit `--state-dir`. `validate` has no state side effects. `ingest` returns a JSON receipt (`ingested: false` only for a semantically identical retry). Schema rejection, malformed JSON, conflicting identities and inconsistent state return non-zero. `stats` outputs JSON; an unavailable statistical estimate is represented by null / explicit reason, never fabricated as zero. `render-dashboard` outputs the path after publication.

## Frozen contracts

See [`evidence_card.schema.json`](evidence_card.schema.json), [`experiment_registry.schema.json`](experiment_registry.schema.json), and [`hypothesis_ledger.schema.json`](hypothesis_ledger.schema.json); these are JSON Schema 2020-12 documents. The compiled validator is authoritative for semantic constraints not expressible in those schemas:

- Every listed core field is required and typed; extra metadata is allowed only inside an `extra` object. Duplicate keys, non-finite inputs (including overflowing JSON numbers), invalid enum values, and invalid dates are rejected.
- Date ranges must be valid Gregorian dates, ordered, and enclosed in the dev-only scope, with maximum `2025-09-30`; return dates strictly increase, have matching finite returns, and cannot exceed `trading_days`. No missing returns are filled. `created_at` is a Beijing ISO-8601 timestamp with explicit `+08:00`. SHA is exactly 40 hex digits.
- All seven CI booleans must be true; `causal_truncation_max_abs_diff` must be zero. The two placebo ICs must be finite; the producer's passed flags attest the configured thresholds (no new threshold invented by the control plane).
- `trial_count` is an integer >= 1, except `0` is permitted **only** when role=`structural_diagnostic` and verdict=`diagnostic_only`. Such cards are registered and in coverage/ledger, not in the multiplicity or DSR candidate family. Negative counts are rejected. Fixture cards can simulate hypothetical counted trials for testing the statistical kernel, but must carry `extra.synthetic_fixture=true` and are never research trials.
- `death_reason` is string or null, not a guessed explanation. `rule_regime` and `valid_when` are nonempty strings. A rejected hypothesis with missing death reason remains visibly blank, not silently invented.

### State files and recovery

`experiment_registry.jsonl` is the authoritative ordered list (one full typed `experiment_registry.v1` envelope per unique card/experiment ID; the entire original semantic evidence object is embedded under `evidence_card`). The envelope copies searchable coordinates, verdict, and regime fields and is checked against the inner card on read. `hypothesis_ledger.jsonl` is its deterministic projection, one `hypothesis_ledger.v1` row per hypothesis sorted by ID. Last **ingested** evidence determines current status (`reject` -> `eliminated`, otherwise `active`); `card_ids` preserves the full experiment history. No card is silently dropped because it was rejected. Dashboard indices give exact registry line numbers. A fixture-marked state rejects non-fixture cards and vice versa.

Publication is single-writer: a directory lock protects readers and writers; validated new files are staged beside the destinations, then renamed, with an interruption marker guarding the two-file transaction. If the process dies mid-publication, the lock/marker or mismatch causes all consumers to stop. Do not delete stale markers blindly: verify no writer remains, preserve the files, reconcile the authoritative complete registry with the ledger projection, and resume only after consistency is verified. Phase 1 does not provide distributed locking, crash-durable fsync or auto-repair. Invalid input is rejected before creating the state directory. The dashboard is published using a separate temporary file and rename.

### Physical coverage

The five rows are information sources; the three columns are horizon, execution channel, and role (each axis has five frozen enum buckets). For each source and axis, display distinct buckets covered / 5, separately for Explore and Exploit. Each quadrant covers at most `5 × 3 × 5 = 75` source/axis/bucket slots; coverage is distinct covered slots / 75, not percentage of candidate combinations. Repeated cards in the same slot do not increase coverage; all verdicts and zero-trial diagnostic cards count for physical coverage. The leaderboard separately uses only positive-trial candidates.

## Statistical contract

1. Use all registered positive-trial cards, including rejected and diagnostic-only cards with positive counted trials. Align by the **intersection** of actual daily dates across candidate cards, not position or union/zero fill. Require at least four common dates and positive variance in every candidate. A missing or constant series cannot calibrate the family; return an explicit unavailable reason instead of dropping the candidate. All cards are still accounted for in the registry; `reported_trials` sums `trial_count`, and `candidate_experiments` counts represented positive-trial series.
2. Let `K` be the represented candidate count and let `C` be the Pearson correlation matrix of centered, unit-L2 daily net-return columns. A deterministic cyclic Jacobi solver diagonalizes the symmetric real matrix using orthogonal similarity rotations; a nonconvergent solve fails. Let its eigenvalues be λᵢ. Use participation effective rank:

   `N_eff = (Σ λᵢ)^2 / Σ λᵢ²`.

   Tiny negative roundoff is clipped, material negative eigenvalues rejected. Identical nonconstant series have spectrum `(K,0,…,0)` and `N_eff=1`; mutually orthogonal centered columns have spectrum `(1,…,1)` and `N_eff=K`. Two columns of correlation `0.5` have spectrum `(1.5,0.5)` and `N_eff=1.6`. This is a specified spectral proxy for number of independent trials, not a proof of statistical independence.
3. For each aligned candidate, estimate daily Sharpe `s = mean(r)/sample_std(r)` (zero benchmark return); skew `g₃ = m₃/m₂^(3/2)`, ordinary kurtosis `g₄ = m₄/m₂²`, where `mⱼ` are centered moments with divisor `T`. Let `σ_SR` be the sample standard deviation of all candidate daily Sharpes. If any card reports more than one trial but contains only one series, there are unrepresented trials: report the represented-series `N_eff`, but do **not** certify DSR. One series per counted trial is needed for family-wide selection correction.
4. [Bailey & López de Prado (2014), Eq. (2)](https://davidhbailey.com/dhbpapers/deflated-sharpe.pdf#page=8) uses the normal CDF Φ and Euler–Mascheroni constant γ = 0.5772156649015329:

   `SR₀ = σ_SR [(1−γ) Φ⁻¹(1−1/N_eff) + γ Φ⁻¹(1−1/(e N_eff))]`

   `DSR = Φ((s−SR₀) √(T−1) / √(1−g₃ s + (g₄−1)s²/4))`.

   The published expected-maximum expression is an extreme-value **approximation**, substituted here with fractional spectral `N_eff`. At `N_eff=1` the null maximum is exactly zero; for fractional values just above one, clamp the approximation's negative values to zero (an expected null maximum cannot be negative). `σ_SR=0` also gives zero. Numerical inversion uses bisection on the normal survival function; no proprietary numerical dependency. Reject invalid denominators. Daily quantities enter the DSR equation; display-only annualized Sharpe uses √252. This Phase 1 statistic does not correct further for return autocorrelation, data snooping outside the registry, or model-family differences.

## Reuse / budget / verification

Existing `scripts/audit_open5m_l3_real_results.py::_effective_rank` computes the same participation-ratio definition from NumPy eigenvalues; reused its mathematical definition, not Python code or runtime. Existing native `research_cli` and `doris_stream` target query/operational contracts, not this card schema or statistics; no shared C++ solver/card validator was found. Vendored JSON parser is directly reused. The new core is isolated and has no Doris interaction, no market data, no training/parameter search. Single-threaded validation/ledger/statistics, `O(K²T + K³)` correlation/Jacobi worst-case per fixed sweep budget and `O(K²+KT)` working memory; registry read/write linear in total card bytes. This is intended for the bounded Phase 1 registry, not a high-volume database. Linux builds are constrained to four build jobs under the shared guard; tests are small, serial and synthetic.

CTest cases: schema, mandatory gates, dates, duplicate JSON keys/nonfinite numbers, eigenvalue spectrum and return-series boundaries, DSR paper/example, date alignment and zero-trial exclusion, ledger/transaction/identity, quadrant coverage, and four-command end-to-end CLI smoke. `research_os_tests fixtures DIR` writes three deliberately synthetic statistical cards, one zero-trial structural diagnostic and one invalid card; do not ingest these in a real registry. Use a separate state directory for the example. The actual infrastructure task incurs `trial_count=0`.
