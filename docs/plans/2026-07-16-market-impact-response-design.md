# Market Impact and Response Scorers Design

## Scope and constraints

The implementation adds no data-source path. It consumes the existing
`event_prestate_v1`, `lifecycle_v1`, pairing, and `chain_v1` artifacts that are
already built from the one in-memory stock-day slice. Repository and output
locations continue to be resolved by the existing path layer and environment
variables. Local verification uses synthetic data only.

## Architecture

`market_impact_v1` is a causal transition stream derived from consecutive
unique events in `event_prestate_v1`. Each trigger event produces one row for
each possible response side (`B` and `S`). Side-oriented columns keep own-BBO
and opponent-BBO movement separate, and keep the economically opposite spread
narrowing and widening regimes separate. Queue dilution is emitted when a new
same-side price level moves ahead of resting liquidity. Trade pressure combines
visible-depth depletion and current trade size relative to the causal recent
normal trade size. Imbalance flips use the depth-normalized `[-1, 1]` book
imbalance, while volatility jumps compare a short causal RMS price-move window
with a longer causal normal window. Every shock-strength column is validated in
`[0, 1]`.

The formal engine builds this artifact once beside prestate and exposes it on
`SharedArtifacts`. Response scorers search only shocks strictly after the old
order submission and strictly before the first cancel/replacement action. A
score is `ShockStrength * hybrid K_t * ActionConsistency`; the action term
includes the soft cancel/replacement link and rewards only the direction that
is economically consistent with the shock. Factor 45 freezes narrowing as
aggressive/taker-seeking and widening as retreat/maker-seeking, so the two
versions are semantic opposites. Factors 38 and 41 reuse `chain_v1`; 38 averages
consistent state responses over chain edges, while 41 additionally multiplies
by one minus clock periodicity.

## Historical calibration and failure behavior

`hist_baseline_v1` gains a `response_latency` kind. The server entry point reads
normalized `response_latency.parquet` observations and creates strict-prior-day
training-history latency histograms conditioned on the existing market-state
buckets, response kind, response direction, and action-consistency bucket. It
never reads labels, returns, targets, or IC columns. Factor 50 uses the lower-tail
latency percentile together with shock strength and consistency. A missing
artifact, calibration, or required condition raises `HistoricalBaselineBlocked`;
the engine records a blocked skip rather than treating absence as zero.

## Verification

Synthetic tests cover artifact directionality and bounds, plus the required
triplet for each response family: consistent action after a shock scores high,
the same action without a shock scores low, and a contradictory action after a
shock scores low. Factor 45 explicitly asserts that one action cannot be
consistent with both narrowing and widening semantics. Historical tests verify
strict prior-day construction, conditional latency histograms, CLI loading, and
factor-50 fail-closed behavior. The final gate is the complete offline AlgoBench
test suite.
