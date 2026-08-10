# Open3m derived-study source archive (2026-08-06)

This branch preserves the exact dirty source state found in the server worktree
used for the Open3m derived count studies. It is a historical/reproducibility
archive, not a branch that should be merged into `main` wholesale.

## Origin

- Server: `sirui-server`
- Original worktree: `/home/wenjie/open3m_directional_20260105_20260731_20260805T164201Z_6a9a06c`
- Base Git revision: `6a9a06c58bba1a814358bf2ca518fb34c2acc2f3`
- Captured changes: 3 tracked modifications and 7 untracked files
- Capture date: 2026-08-10 (Asia/Shanghai)

The ten files below were copied byte-for-byte from that server worktree and
verified with SHA-256 before this archive was committed.

## Captured file hashes

```text
f7b4fed068a30d8907f9b3160a06b3338c52ce1daace11e376a9509389bf510e  scripts/run_formal_panel.py
ddfa4a88a8267c421065413013793a852037e87d92b3f294152ab3972f4dc00e  因子/algobench/src/algobench/formal_aggregation.py
1f171096c6e0515c78090c398057869e530f9e300747c566ef27314f7fd308f6  因子/algobench/tests/test_formal_aggregation.py
06ae80f3732e4b06d5c90b04a198412dc9d74ad2fd7d94e6eea7737c40f598b4  scripts/compare_open3m_directional_count_factors.py
d11b8b2056bf3de01484fceb7e729c9dd9c951069ec170da314679f67608a471  scripts/run_open3m_directional_cutoff_comparison.sh
674554e9d6043e1168d47d4f87d157d2bf53ba1d662f160cb940049346bfb6db  scripts/run_open3m_directional_server_task.sh
ee221b2f68caee61c5a33a38ba9ef62c144e9e6f647f0567303beac7f0e8286e  因子/algobench/src/algobench/all_order_count_comparison.py
37f260b96ae31cbac6f0df1d72a7a05c9d07f8554a02286d8cc1c0a869e5eec6  因子/algobench/src/algobench/directional_count_comparison.py
1d0e5175a6f08ab7c04f4cb5e49317b3871e8029749ca1fb1ecf98c5daa8c4bf  因子/algobench/src/algobench/interday_count_comparison.py
eb53efa38c8f53108c88a42c911a58b18821a6ca46dfc1d58852dff259eb3ce9  因子/algobench/tests/test_directional_count_comparison.py
```

## Related retained results

The server's common formal-results directory retains these derived studies:

- `3m_count_denominator_3targets_20250102_20260731__complete`
- `3m_directional_variants_20260105_20260701__complete`
- `3m_interday_boundary_L1_20250102_20260731__complete`
- `3m_interday_d1_sample_extraction__partial_preserved`
- `3m_interday_runtime_scratch__preserved`
- `3m_factor_corr_PCA_20250102_20260731__earlier_preserved`
- `3m_factor_corr_PCA_20250102_20260731__final`

The directional run's manifest records the base revision above, while its
recorded source hashes match the dirty driver/module captured here. The
all-order and interday modules were also absent from the base commit, so their
results necessarily depended on uncommitted server-side source. This archive
is therefore required to preserve the historical computation lineage.

## Intended use

- Use this branch only to reproduce or audit the historical derived studies.
- Develop maintained implementations from a clean branch based on `main`.
- Do not reintroduce the server-specific launch scripts or the temporary formal
  panel bypass into `main` without a separate review.
