# ClusterLOB C1

ClusterLOB-style order-flow clustering for A-share Level-2 algorithm footprint detection.

This package implements the C1 plan:

- full-depth pre-arrival order features: `V`, `Tm`, `T1`, `Tprev`, `SBS`, `OBS`
- causal rolling z-score standardization
- K-means++ with base-initialization support
- cluster OFI with add/cancel/trade decomposition
- CONR/FRNB/FREB correlation naming for directional/opportunistic/market-making clusters
- Level-2.5 lifecycle artifacts and validation helpers

It intentionally does not implement PnL, Sharpe ratio, strategy selection, or backtests.

## Smoke Commands

```bash
export PYTHONPATH=src
python -m pytest -q
python -m clusterlob.cli --config configs/default.yaml audit-types --code 000001 --date 2024-01-02
python -m clusterlob.cli --config configs/default.yaml single-day --code 000001 --date 2024-01-02
python -m clusterlob.cli --config configs/mvp_smoke.yaml mvp
python -m clusterlob.cli --config configs/mvp_smoke.yaml mvp --save
python -m clusterlob.cli --config configs/phase_a_000001.yaml mvp --save
```

Add `--save` to `single-day` or `mvp` to write parquet artifacts and a markdown report under `$SIRUI_OUTPUT_ROOT/clusterlob/<run_name>/`.

For `mvp`, set `train_dates` and `test_dates` in `configs/default.yaml` or a copied config before running. The default config keeps them empty to avoid accidentally replaying many full-depth days.

`configs/phase_a_000001.yaml` is the planned Phase A single-stock run: 15 train days and 5 test days for `000001`.
