# P-spline row-block activation error analysis

All figures below were produced on the server in `/home/wenjie/hdd-store/.venvs/sirui`; no study or formal Development/Bridge/Final run was created.

The first 100,000-row probe used exact tiling of one 2,048-row subset. It produced a rank-deficient synthetic system and was rejected as non-representative. The replacement probe reads distinct, already-existing Development rows through the frozen preprocessing path.

On real rows, the unstabilized system used the historical absolute `1e-12 I` term. Its scale was unrelated to the Gram matrix, so it did not regularize near-collinear unpenalized spline directions. A legal change in summation order was amplified into prediction max-abs `3.471125675849618e-7`, coefficient max-abs `648.8507973658221`, and EDF abs `1.876502726780302`. Preserving Fortran layout changed none of those conclusions, proving that layout alone was not the cause.

A scale-relative diagonal floor was then profiled without widening the output tolerances:

- `1e-10 * mean(diag(system))`: prediction max-abs `9.723300331207496e-8`, coefficient max-abs `2.4186500852385606e-4`, EDF abs `2.806847817282687e-6`; insufficient.
- `1e-8 * mean(diag(system))`: prediction max-abs `3.4740478896400084e-9`, coefficient max-abs `1.973444659131296e-6`, EDF abs `3.7210952541499864e-8`; insufficient.
- `1e-6 * mean(diag(system))`: prediction max-abs `8.177827859334741e-11`, coefficient max-abs `2.2789092002373224e-9`, EDF abs `3.2855496101547033e-10`; all frozen P-spline-specific bounds pass.

The accepted change is explicitly numerical: both full and chunked P-spline solves now use the same scale-relative `1e-6` floor. It does not change candidate identity, input logical hashes, H/lambda/knots grids, data, selection rules, seeds, or other model families. Failed probes remain preserved as evidence and are not treated as accepted outputs.

At 800,000 real Development rows and 127 features (`interior_knots=8`, 1,397 design columns), the enabled 50,000-row chunk path completed with peak RSS `10,913,476 KiB` (10.41 GiB), zero swaps, fit wall time `48.47211358882487 s`, and end-to-end wall time `9:41.35`. This passes the `<16 GiB` single-task target. It only authorizes testing up to two concurrent P-spline tasks in the later canary; it does not itself freeze concurrency.
