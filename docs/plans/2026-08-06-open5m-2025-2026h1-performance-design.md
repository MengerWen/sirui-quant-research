# Open5m 2025–2026H1 Formal Evaluation and Performance Design

## Scope and research contract

The new study is a versioned successor to the existing open-three-minute study; it must not overwrite or relabel any `open3m_v1` artifact. The factor evidence window is `[09:30:00, 09:35:00)`. The return anchor is the last valid trade strictly before `09:35:00`, and the target remains trade VWAP over `[09:44:00, 09:45:00)`. The canonical identities are `open5m_v1`, `win_0930_0935`, `intraday_vwap_0944_0945_from_0935_v1`, and `intraday_open5m_vwap0944_0945_v1`. The requested historical interval is frozen to `2025-01-02` through `2026-06-30`, inclusive. Calibration dates remain `2026-03-23` through `2026-03-27` and are excluded from historical evaluation.

Open-three-minute panels, labels, historical baselines, and frozen parameter bundles are immutable comparison evidence only. The open-five-minute study receives a new spec hash, parameter-semantics binding, five-day no-label structural calibration, historical baselines, and output root. The target definition and feature window both change, so old/new results are reported as two complete research definitions rather than attributing the entire difference solely to two additional minutes of evidence.

## Performance contract and data flow

The iterative benchmark uses the complete SZSE universe on `2026-04-01` and always writes to a fresh output root. Its timed end-to-end path is: data-completeness/quote/readiness checks, runtime binding validation, one L2 extraction plan, open5m panel and label construction, factor evaluation, output validation, interval manifest/report construction, and required hashes. Five-day calibration and Notebook generation are outside the ten-minute gate; Notebook code and execution are outside this task entirely.

The hard gates are: panel plus labels at most 120 seconds, audit/readiness at most 180 seconds, evaluation plus validation/report at most 180 seconds, total timed wall at most 600 seconds, and peak memory at most 70 GiB. Each L2 table may be queried at most once for the stock-day batch, and repeated recursive scans of immutable output trees are disallowed. Every stage emits monotonic timestamps, wall/CPU time, peak RSS, I/O bytes, query counts, rows read/retained, output bytes/files, and input/output hashes.

If the first run misses a gate, optimization follows the measured dominant stage rather than a predetermined rewrite. Candidate changes include reusing already validated immutable evidence, collapsing repeated manifest scans into one inventory, batching hash/stat operations, eliminating S3FS round trips through local staging, and removing duplicated Parquet/schema reads. Every optimization must preserve row counts, panel/label hashes after canonical normalization, evaluation inventory, boundary audits, and failure behavior. The loop stops only when all gates pass or a repeated external Doris/storage lower bound is demonstrated with stage evidence.

## Failure boundaries and verification

The implementation fails closed on an old window token, a `2026-07` date, a calibration date entering evaluation, an anchor trade at exactly `09:35:00`, a target trade at exactly `09:45:00`, an open3m frozen bundle bound to open5m, missing quote/readiness evidence, duplicate stock-day rows, or a stale resume shard. Historical open3m tests remain unchanged and passing.

Local verification covers configuration parsing, frozen interval boundaries, query interval minimization, label arithmetic, output naming, old/new coexistence, parameter-window hash isolation, benchmark-stage accounting, and performance-result schema. Server verification proceeds through a small correctness canary, five-day structural calibration and freeze, then the full-universe `2026-04-01` cold benchmark. The final readiness check proves that the requested date ceiling is exactly `2026-06-30`, no July 2026 shard can be selected, all 165 study-active factor records are present, and no Notebook stage is required for completion.
