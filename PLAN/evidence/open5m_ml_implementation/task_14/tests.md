# Task 14 local verification

## Task tests

- Compile: all `algobench/ml/*.py` and nine ML scripts compiled successfully.
- `intraday_ml_*` suite: `81 passed in 18.12s` before the 220-date fixture extension.
- Final task + affected suite: `134 passed, 4 skipped in 40.36s`.
- The miniature linear pipeline contains 220 chronological dates, runs frozen Outer `180+20`, runs the nested last-60 `3x20` Inner selector, refits, and produces complete Outer OOF scores.
- Deterministic MBB/seed/final evaluation tests compare repeated hashes/results.
- `git diff --check`: pass.
- Typed STEP_REVIEW load: 15 reviews valid through Task 13 before Task 14 publication.

## Full algobench suite

- Command: `python -m pytest 因子/algobench/tests -q`
- Result: `1282 passed, 28 skipped, 2 failed in 366.01s`.
- Both failures are pre-existing identity failures in `test_intraday_panel_recovery.py` and are outside ML scope.
- Evidence: checked-in, unmodified `scripts/import_intraday_interval_panel_seed.py` requires `EXECUTION_COMPATIBILITY_BLOB=31a46d2c182af788207d0f7595e9a4d17d905756`, while the checked-in, unmodified HEAD blob for `因子/algobench/src/algobench/intraday_labels.py` is `0bcb854408d85df35ae501f26bd905f5f0da01be`. Neither file is in this task diff. Modifying that historical label/resume identity would violate the PLAN requirement not to change unrelated label/evaluation semantics.

## Repository baseline

- Initial branch: `main`
- Initial local HEAD and `origin/main`: `5c3e41ab5e2b2694fdadab01c6a1c8f09b73a135`
- Initial worktree: clean
- No worktree/reset/clean/stash was used.

## Commit, push, and exact deployment

- Implementation commit: `e01fe864b9a14bff3b88282f6f693f4e0de594ae`.
- Normal non-force push to `origin/main`: success.
- Local `git ls-remote origin refs/heads/main`: exact implementation commit.
- Server HTTPS origin lacked credentials. Existing dedicated `~/.ssh/id_ed25519_git` authenticated to GitHub when explicitly selected; the server checkout's origin/core.sshCommand was changed to that normal Git transport (no file copy, bundle, reset, or force).
- Server `fetch --prune`, `switch main`, `pull --ff-only origin main`: success.
- Server HEAD/origin-main: `e01fe864b9a14bff3b88282f6f693f4e0de594ae`; checkout clean.
